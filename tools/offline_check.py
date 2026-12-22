"""Check that the analyzer and the viewer run without the internet.

From the analysis folder:

    python tools\\offline_check.py "uploads\\some song.mp3"

Runs analyze.py on the song with the same Python the viewer uses for it
(into a temporary folder, so out\\ is untouched) and starts a second viewer on its own port, with every network connection
that is not to this PC refused and logged. Then it loads the viewer page and
the song list and looks for links to outside websites. It does not touch a
viewer that is already running.

Exit code 0 means nothing tried to reach the internet.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from viewer import ANALYZER_PYTHON

ROOT = Path(__file__).resolve().parents[1]

GUARD = r'''
import os, socket

_LOG = os.environ["OFFLINE_CHECK_LOG"]
_LOCAL = ("127.", "::1", "localhost", "0.0.0.0")


def _is_local(host):
    return host is None or str(host).startswith(_LOCAL) or str(host) == ""


def _block(what, host):
    with open(_LOG, "a", encoding="utf-8") as fh:
        fh.write(f"{what} {host}\n")
    raise OSError(f"offline_check: blocked {what} to {host}")


_getaddrinfo = socket.getaddrinfo


def getaddrinfo(host, *args, **kwargs):
    if not _is_local(host):
        _block("dns", host)
    return _getaddrinfo(host, *args, **kwargs)


socket.getaddrinfo = getaddrinfo

_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex


def connect(self, address):
    if isinstance(address, tuple) and not _is_local(address[0]):
        _block("connect", address[0])
    return _connect(self, address)


def connect_ex(self, address):
    if isinstance(address, tuple) and not _is_local(address[0]):
        _block("connect", address[0])
    return _connect_ex(self, address)


socket.socket.connect = connect
socket.socket.connect_ex = connect_ex
'''

OFFLINE_ENV = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "PIP_NO_INDEX": "1",
    "MPLBACKEND": "Agg",
}

EXTERNAL_URL = re.compile(r"https?://(?!127\.0\.0\.1|localhost|\[::1\])[^\s\"'<>)]+", re.I)


def guarded_env(tmp: Path) -> dict[str, str]:
    (tmp / "sitecustomize.py").write_text(GUARD, encoding="utf-8")
    env = os.environ.copy()
    env.update(OFFLINE_ENV)
    env["OFFLINE_CHECK_LOG"] = str(tmp / "blocked.log")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(tmp), env.get("PYTHONPATH", "")) if p)
    return env


def run_analyzer(song: Path, env: dict[str, str], out: Path) -> bool:
    print(f"Analyzing {song.name} with the network blocked...")
    cmd = [ANALYZER_PYTHON, str(ROOT / "analyze.py"), str(song), "--out", str(out), "--no-cache"]
    result = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    made = sorted(p.name for p in out.glob("*.json"))
    if result.returncode != 0 or not made:
        print(result.stdout[-2000:], result.stderr[-2000:], sep="\n")
        print("  FAIL: the analyzer did not finish.")
        return False
    print(f"  OK: wrote {', '.join(made)}")
    return True


def check_viewer(env: dict[str, str], port: int) -> bool:
    print(f"Starting a second viewer (port {port}) with the network blocked...")
    proc = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "tools" / "viewer.py"), "--port", str(port), "--no-browser"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        url = None
        deadline = time.time() + 30
        while time.time() < deadline and url is None:
            line = proc.stdout.readline()
            if not line and proc.poll() is not None:
                break
            match = re.search(r"Open (http://\S+)", line)
            if match:
                url = match.group(1)
        if url is None:
            print("  FAIL: the viewer did not start.")
            return False

        pages = {"/": None, "/api/info": None, "/api/songs": None}
        for path in list(pages):
            with urllib.request.urlopen(url.rstrip("/") + path, timeout=10) as resp:
                pages[path] = resp.read().decode("utf-8", "replace")
        songs = json.loads(pages["/api/songs"])
        songs = songs.get("songs", songs) if isinstance(songs, dict) else songs
        if songs:
            song_id = songs[0]["id"]
            path = "/api/songs/" + urllib.request.quote(song_id)
            with urllib.request.urlopen(url.rstrip("/") + path, timeout=30) as resp:
                pages[path] = resp.read().decode("utf-8", "replace")

        ok = True
        for path, body in pages.items():
            links = sorted(set(EXTERNAL_URL.findall(body)))
            if links:
                ok = False
                print(f"  FAIL: {path} links to outside sites: {', '.join(links[:5])}")
        if ok:
            print(f"  OK: {len(pages)} pages served with no links to outside sites.")
        return ok
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that the analyzer and viewer work offline.")
    parser.add_argument("song", type=Path, help="An MP3 or WAV to analyze")
    parser.add_argument("--port", type=int, default=8799, help="Port for the test viewer (default 8799)")
    args = parser.parse_args(argv)
    song = args.song if args.song.is_absolute() else Path.cwd() / args.song
    if not song.is_file():
        print(f"Song not found: {song}")
        return 1

    with tempfile.TemporaryDirectory(prefix="offline_check_") as name:
        tmp = Path(name)
        env = guarded_env(tmp)
        out = tmp / "out"
        out.mkdir()
        analyzer_ok = run_analyzer(song, env, out)
        viewer_ok = check_viewer(env, args.port)
        log = tmp / "blocked.log"
        blocked = log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    if blocked:
        print("Internet attempts that were blocked:")
        for line in sorted(set(blocked)):
            print(f"  {line}")
    else:
        print("No internet attempts.")
    passed = analyzer_ok and viewer_ok and not blocked
    print("PASS: works offline." if passed else "FAIL: see above.")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
