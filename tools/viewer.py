#!/usr/bin/env python3
"""Local page for checking analysis curves against the song.

Serves the JSON files in ``out/`` and, when ``source.path`` still points at a
file on disk, streams that WAV or MP3. The page is ``tools/viewer.html``.

"Analyze new song" in the page runs ``analyze.py`` in a child process with
the project's ``.venv`` Python (or this same Python when there is no .venv),
writing to ``out/``. Files picked or dropped in the browser
are copied to ``uploads/`` first, because the browser does not reveal where
they live on disk.

Clicking a song (or "Use in Unreal") writes ``handoff/now_playing.json``
with absolute paths to a WAV copy of the song (made with ffmpeg in
``handoff/audio/``, because Unreal's Windows media player cannot open MP3)
and to its analysis JSON. Unreal's BP_SongPlayer reads that note at
BeginPlay, so the pick takes effect the next time Play starts.

From the analysis folder:

    .venv\\Scripts\\python.exe tools\\viewer.py
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

log = logging.getLogger("concert.viewer")

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "out"
UPLOAD_DIR = ROOT / "uploads"
ANALYZE_PY = ROOT / "analyze.py"
# The viewer itself only needs the standard library, so it is often started
# with a system Python that lacks librosa; installing it there needs the internet.
_VENV_PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
ANALYZER_PYTHON = str(_VENV_PYTHON) if _VENV_PYTHON.is_file() else sys.executable
HTML_PATH = Path(__file__).resolve().parent / "viewer.html"
HANDOFF_DIR = ROOT / "handoff"
HANDOFF_AUDIO_DIR = HANDOFF_DIR / "audio"
NOW_PLAYING = HANDOFF_DIR / "now_playing.json"
_WAV_LOCK = threading.Lock()

# Same list as analyze.AUDIO_SUFFIXES; importing analyze would pull in librosa.
ANALYZE_SUFFIXES = {".wav", ".wave", ".mp3", ".flac", ".ogg", ".aif", ".aiff", ".m4a", ".aac"}
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
_LOG_LIMIT = 400

_PATH_RE = re.compile(r'"path"\s*:\s*"((?:\\.|[^"\\])*)"')
_DURATION_RE = re.compile(r'"duration_s"\s*:\s*(-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)')

# Extensions the analyzer already accepts, plus the WAV/MP3 the page promises.
_AUDIO_TYPES = {
    ".wav": "audio/wav",
    ".wave": "audio/wav",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
}


def mmss(seconds: float | None) -> str:
    """Format a duration as m:ss or h:mm:ss."""

    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        return ""
    if seconds != seconds or seconds in (float("inf"), float("-inf")) or seconds < 0:
        return ""
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def audio_content_type(path: Path) -> str | None:
    """Return a Content-Type for an audio file, or None if we should not stream it."""

    found = _AUDIO_TYPES.get(path.suffix.lower())
    if found:
        return found
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed and guessed.startswith("audio/"):
        return guessed
    return None


def parse_byte_range(header: str, size: int) -> tuple[int, int] | None:
    """Parse a single ``Range: bytes=`` header into an inclusive span.

    Returns None when the range cannot be satisfied. A range that starts
    inside the file and runs past the end is clipped to the last byte.
    """

    if size <= 0 or not header:
        return None
    text = header.strip()
    if not text.lower().startswith("bytes="):
        return None
    spec = text[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    start_text, end_text = spec.split("-", 1)
    if start_text == "":
        if not end_text.isdigit():
            return None
        length = int(end_text)
        if length <= 0:
            return None
        start = max(0, size - length)
        end = size - 1
    else:
        if not start_text.isdigit():
            return None
        start = int(start_text)
        if end_text == "":
            end = size - 1
        elif end_text.isdigit():
            end = int(end_text)
        else:
            return None
        if start >= size or end < start:
            return None
        end = min(end, size - 1)
    if start < 0 or end < start or start >= size:
        return None
    return start, end


def list_songs() -> list[dict]:
    """Every ``out/*.json`` file, with enough metadata for the song list."""

    if not OUT_DIR.is_dir():
        return []
    songs = []
    for path in sorted(OUT_DIR.glob("*.json"), key=lambda item: item.name.lower()):
        if not path.is_file() or path.name.startswith("."):
            continue
        try:
            songs.append(catalog_entry(path))
        except OSError as exc:
            log.warning("Skipping %s (%s)", path.name, exc)
    return songs


def catalog_entry(path: Path) -> dict:
    raw_path, duration = _peek_source(path)
    audio = resolve_audio(raw_path, path)
    streamable = audio is not None and audio_content_type(audio) is not None
    return {
        "id": path.name,
        "name": path.stem,
        "duration_s": duration,
        "audio_name": Path(raw_path).name if raw_path else "",
        "audio_available": streamable,
        "source_path": raw_path or "",
        "modified": path.stat().st_mtime,
    }


def resolve_song(name: str) -> Path | None:
    """Map a URL segment to a JSON file directly inside ``out/``."""

    if not name or name != Path(name).name or name.startswith("."):
        return None
    if Path(name).suffix.lower() != ".json":
        return None
    direct = OUT_DIR / name
    if direct.is_file():
        return direct
    target = name.lower()
    for candidate in OUT_DIR.glob("*.json"):
        if candidate.name.lower() == target and candidate.is_file():
            return candidate
    return None


def resolve_audio(raw: str | None, json_path: Path) -> Path | None:
    """Find the audio file named by ``source.path``, if it is still on disk."""

    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw)
    if candidate.is_absolute():
        options = (candidate,)
    else:
        options = (
            json_path.parent / candidate,
            ROOT / candidate,
            Path.cwd() / candidate,
        )
    for option in options:
        try:
            if option.is_file():
                return option
        except OSError:
            continue
    return None


def render_page() -> bytes:
    page = HTML_PATH.read_text(encoding="utf-8")
    try:
        block = songs_markup(list_songs())
    except OSError as exc:
        log.warning("Could not list songs: %s", exc)
        block = '<p class="empty">Could not read the out folder.</p>'
    if "<!--SONGS-->" not in page:
        return page.encode("utf-8")
    return page.replace("<!--SONGS-->", block, 1).encode("utf-8")


def songs_markup(songs: list[dict]) -> str:
    if not songs:
        return (
            '<p class="empty">No songs yet. Press Analyze new song to add one.</p>'
        )
    parts = []
    for song in songs:
        badge = "" if song.get("audio_available") else '<span class="badge">No audio</span>'
        parts.append(
            '<button type="button" class="song" data-id="'
            + html.escape(str(song.get("id", "")), quote=True)
            + '"><span class="song-name">'
            + html.escape(str(song.get("name", "")))
            + '</span><span class="song-meta">'
            + badge
            + '<span class="song-time">'
            + html.escape(mmss(song.get("duration_s")))
            + "</span></span></button>"
        )
    return "\n".join(parts)


def _peek_source(path: Path) -> tuple[str | None, float | None]:
    """Read ``source.path`` and ``source.duration_s`` without parsing every frame."""

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        head = handle.read(16384)
    raw = _json_string(_PATH_RE.search(head))
    duration = _json_float(_DURATION_RE.search(head))
    if raw is not None and duration is not None:
        return raw, duration
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return raw, duration
    source = data.get("source") if isinstance(data, dict) else None
    if isinstance(source, dict):
        if raw is None and isinstance(source.get("path"), str):
            raw = source["path"]
        if duration is None and isinstance(source.get("duration_s"), (int, float)) and not isinstance(
            source.get("duration_s"), bool
        ):
            duration = float(source["duration_s"])
    return raw, duration


def _json_string(match: re.Match[str] | None) -> str | None:
    if match is None:
        return None
    try:
        value = json.loads('"' + match.group(1) + '"')
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, str) else None


def _json_float(match: re.Match[str] | None) -> float | None:
    if match is None:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


_WROTE_JSON_RE = re.compile(r"^INFO wrote (.+\.json)\s*$", re.IGNORECASE)
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class AnalysisJob:
    """One run of analyze.py on one audio file."""

    def __init__(self, audio: Path, uploaded: bool) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.audio = audio
        self.uploaded = uploaded
        self.state = "running"
        self.stage = "Starting the analyzer"
        self.error = ""
        self.song_id = ""
        self.lines: list[str] = []
        self.started = time.time()
        self.finished: float | None = None
        self.proc: subprocess.Popen | None = None
        self.cancelled = False
        self.lock = threading.Lock()

    def snapshot(self) -> dict:
        with self.lock:
            end = self.finished if self.finished is not None else time.time()
            return {
                "id": self.id,
                "state": self.state,
                "stage": self.stage,
                "error": self.error,
                "song_id": self.song_id,
                "audio_name": self.audio.name,
                "audio_path": str(self.audio),
                "uploaded": self.uploaded,
                "elapsed_s": round(end - self.started, 1),
                "log": list(self.lines[-60:]),
            }

    def add_line(self, line: str) -> None:
        with self.lock:
            self.lines.append(line)
            if len(self.lines) > _LOG_LIMIT:
                del self.lines[: len(self.lines) - _LOG_LIMIT]
            stage = _stage_for(line)
            if stage:
                self.stage = stage
            found = _WROTE_JSON_RE.match(line)
            if found:
                self.song_id = Path(found.group(1).strip()).name

    def finish(self, state: str, stage: str, error: str = "") -> None:
        with self.lock:
            self.state = state
            self.stage = stage
            self.error = error
            self.finished = time.time()


_JOBS: dict[str, AnalysisJob] = {}
_JOBS_LOCK = threading.Lock()
_LATEST: list[AnalysisJob] = []


def _stage_for(line: str) -> str:
    text = line.strip()
    if text.startswith("INFO loaded cached features"):
        return "Reusing saved features from an earlier run"
    if text.startswith("INFO cached features at"):
        return "Measured the song. Building the curves"
    if _WROTE_JSON_RE.match(text):
        return "Wrote the JSON. Drawing the PNG plot"
    if text.lower().startswith("info wrote") and text.lower().endswith(".png"):
        return "Wrote the PNG"
    if text.startswith("INFO finished"):
        return "Finishing"
    return ""


def running_job() -> AnalysisJob | None:
    with _JOBS_LOCK:
        for job in _JOBS.values():
            if job.state == "running":
                return job
    return None


def latest_job() -> AnalysisJob | None:
    with _JOBS_LOCK:
        return _LATEST[-1] if _LATEST else None


def start_job(audio: Path, uploaded: bool) -> tuple[AnalysisJob | None, str]:
    with _JOBS_LOCK:
        if any(job.state == "running" for job in _JOBS.values()):
            return None, "Another song is still being analyzed. Wait for it to finish, or press Cancel."
        job = AnalysisJob(audio, uploaded)
        _JOBS[job.id] = job
        _LATEST.append(job)
        del _LATEST[:-1]
        for old in [key for key, item in _JOBS.items() if item.state != "running" and key != job.id][:-20]:
            del _JOBS[old]
    worker = threading.Thread(target=_run_job, args=(job,), name=f"analyze-{job.id}", daemon=True)
    worker.start()
    return job, ""


def cancel_job(job: AnalysisJob) -> None:
    job.cancelled = True
    proc = job.proc
    if proc is not None and proc.poll() is None:
        proc.kill()


def cancel_all() -> None:
    with _JOBS_LOCK:
        jobs = list(_JOBS.values())
    for job in jobs:
        if job.state == "running":
            cancel_job(job)


def _run_job(job: AnalysisJob) -> None:
    command = [ANALYZER_PYTHON, "-u", str(ANALYZE_PY), str(job.audio), "--out", str(OUT_DIR)]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    log.info("Analyzing %s", job.audio)
    try:
        proc = subprocess.Popen(
            command,
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        job.finish("error", "Could not start the analyzer", f"Could not start analyze.py: {exc}")
        log.error("Could not start analyze.py: %s", exc)
        return
    job.proc = proc
    job.add_line("Loading the audio and measuring the song. This is the slow part.")
    with job.lock:
        job.stage = "Loading the audio and measuring the song"
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.rstrip("\r\n")
        if line:
            job.add_line(line)
    code = proc.wait()

    if job.cancelled:
        job.finish("cancelled", "Cancelled")
        log.info("Cancelled %s", job.audio.name)
        return
    if code != 0:
        message = _failure_message(job.lines, job.audio)
        job.finish("error", "The analyzer stopped with an error", message)
        log.error("Analysis failed for %s: %s", job.audio.name, message)
        return
    song_id = job.song_id or f"{job.audio.stem}.json"
    found = resolve_song(song_id)
    if found is None:
        job.finish("error", "No JSON was written", f"The analyzer finished, but {song_id} is not in {OUT_DIR}.")
        return
    with job.lock:
        job.song_id = found.name
    job.finish("done", "Done")
    log.info("Analyzed %s -> %s", job.audio.name, found.name)


def _failure_message(lines: list[str], audio: Path) -> str:
    text = "\n".join(lines)
    if "NoBackendError" in text:
        if shutil.which("ffmpeg") is None:
            return (
                f"Could not decode {audio.name}. This file needs FFmpeg, and FFmpeg was not found on PATH. "
                "Install it (in cmd: winget install Gyan.FFmpeg), close every cmd window, open a new one, "
                "and start the viewer again. Or convert the song to WAV."
            )
        return f"Could not decode {audio.name}, even with FFmpeg. The file may be damaged or not really audio."
    for line in reversed(lines):
        stripped = line.strip()
        if not stripped or line[:1].isspace() or stripped.startswith("Traceback"):
            continue
        if "file(s) failed" in stripped:
            continue
        return stripped[len("ERROR ") :] if stripped.startswith("ERROR ") else stripped
    return "The analyzer stopped without a message."


def clean_path_text(text: str) -> str:
    value = text.strip().strip('"').strip("'").strip()
    return os.path.expanduser(os.path.expandvars(value))


def check_audio_path(text: str) -> tuple[Path | None, str]:
    value = clean_path_text(text)
    if not value:
        return None, "Type or paste the full path of an MP3 or WAV file."
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    try:
        if path.is_dir():
            return None, "That is a folder. Pick one audio file."
        if not path.is_file():
            return None, f"No file at {path}. Check the spelling, or use Choose file instead."
    except OSError as exc:
        return None, f"Could not open {path}: {exc}"
    if path.suffix.lower() not in ANALYZE_SUFFIXES:
        return None, f"{path.name} is not a song file. Use MP3, WAV, FLAC, OGG, AIFF, or M4A."
    return path.resolve(), ""


def safe_upload_name(name: str) -> str | None:
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = re.sub(r'[<>:"|?*\x00-\x1f]', "_", base).strip().strip(".").strip()
    if not base or Path(base).suffix.lower() not in ANALYZE_SUFFIXES:
        return None
    stem = Path(base).stem
    if not stem.strip(" ._"):
        return None
    if stem.split(".")[0].upper() in _RESERVED_NAMES:
        base = "_" + base
    return base


def _same_bytes(a: Path, b: Path) -> bool:
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        with a.open("rb") as left, b.open("rb") as right:
            while True:
                x = left.read(1024 * 1024)
                y = right.read(1024 * 1024)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


def place_upload(temp: Path, name: str) -> Path:
    """Move a finished upload into ``uploads/``, reusing an identical file of the same name."""

    target = UPLOAD_DIR / name
    stem, suffix = target.stem, target.suffix
    number = 2
    while target.exists():
        if _same_bytes(temp, target):
            temp.unlink(missing_ok=True)
            return target
        target = UPLOAD_DIR / f"{stem} ({number}){suffix}"
        number += 1
    os.replace(temp, target)
    return target


class HandoffError(Exception):
    pass


def ensure_wav(source: Path) -> Path:
    """A WAV that Unreal's Windows media player can open, made with ffmpeg once and reused."""

    if source.suffix.lower() in (".wav", ".wave"):
        return source.resolve()
    target = HANDOFF_AUDIO_DIR / f"{source.stem}.wav"
    with _WAV_LOCK:
        try:
            if target.is_file() and target.stat().st_mtime >= source.stat().st_mtime:
                return target.resolve()
        except OSError:
            pass
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            raise HandoffError(
                f"FFmpeg was not found, so {source.name} cannot be turned into a WAV for Unreal. "
                "Install it (in cmd: winget install Gyan.FFmpeg) and restart the viewer."
            )
        HANDOFF_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.stem}.{uuid.uuid4().hex[:8]}.part")
        command = [ffmpeg, "-nostdin", "-y", "-v", "error", "-i", str(source), "-map", "0:a:0", "-c:a", "pcm_s16le", "-f", "wav", str(temp)]
        log.info("Making a WAV for Unreal: %s", target.name)
        try:
            done = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            temp.unlink(missing_ok=True)
            raise HandoffError(f"FFmpeg could not convert {source.name}: {exc}") from exc
        if done.returncode != 0 or not temp.is_file():
            temp.unlink(missing_ok=True)
            detail = (done.stderr or "").strip().splitlines()
            raise HandoffError(f"FFmpeg could not convert {source.name}: {detail[-1] if detail else 'no message'}")
        os.replace(temp, target)
    return target.resolve()


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.part")
    temp.write_text(text, encoding="utf-8")
    for attempt in range(10):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            # Unreal may be reading the note at this instant.
            time.sleep(0.1 * (attempt + 1))
    temp.unlink(missing_ok=True)
    raise HandoffError(f"Could not replace {path}. Is another program holding it open?")


def select_for_unreal(song_id: str) -> dict:
    """Write ``handoff/now_playing.json`` so Unreal plays this song the next time Play starts."""

    json_path = resolve_song(song_id)
    if json_path is None:
        raise HandoffError("That song has no analysis in the out folder. Analyze it first.")
    raw_path, duration = _peek_source(json_path)
    source = resolve_audio(raw_path, json_path)
    if source is None:
        raise HandoffError(
            f"The song file is no longer at {raw_path or '(no path saved)'}. Analyze the song again from where it is now."
        )
    wav = ensure_wav(source)
    note = {
        "id": uuid.uuid4().hex[:12],
        "song": json_path.stem,
        "song_id": json_path.name,
        "audio": wav.as_posix(),
        "analysis": json_path.resolve().as_posix(),
        "duration_s": duration,
        "selected_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    _write_atomic(NOW_PLAYING, json.dumps(note, ensure_ascii=False, indent=2) + "\n")
    log.info("Unreal will play %s next time Play starts", json_path.stem)
    return note


def read_now_playing() -> dict | None:
    try:
        data = json.loads(NOW_PLAYING.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for key in ("audio", "analysis"):
        value = data.get(key)
        data[f"{key}_exists"] = isinstance(value, str) and Path(value).is_file()
    return data


class ViewerHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ConcertViewer/1.0"

    def do_GET(self) -> None:
        self._handle(send_body=True)

    def do_HEAD(self) -> None:
        self._handle(send_body=False)

    def _handle(self, send_body: bool) -> None:
        path = unquote(urlparse(self.path).path)
        if path == "/favicon.ico":
            self._empty(204)
            return
        if path in ("/", "/index.html"):
            try:
                body = render_page()
            except OSError as exc:
                self._send_json({"error": f"viewer page is missing: {exc}"}, status=500, send_body=send_body)
                return
            self._send_bytes(200, "text/html; charset=utf-8", body, send_body, cache="no-store")
            return
        if path in ("/api/songs", "/api/songs/"):
            self._send_json({"songs": list_songs()}, send_body=send_body)
            return
        if path == "/api/info":
            self._send_json(
                {
                    "ffmpeg": shutil.which("ffmpeg") is not None,
                    "out_dir": str(OUT_DIR),
                    "upload_dir": str(UPLOAD_DIR),
                    "suffixes": sorted(ANALYZE_SUFFIXES),
                },
                send_body=send_body,
            )
            return
        if path == "/api/unreal/selected":
            self._send_json({"selected": read_now_playing(), "note_path": str(NOW_PLAYING)}, send_body=send_body)
            return
        if path == "/api/jobs/current":
            job = running_job() or latest_job()
            self._send_json({"job": job.snapshot() if job else None}, send_body=send_body)
            return
        if path.startswith("/api/jobs/"):
            with _JOBS_LOCK:
                job = _JOBS.get(path[len("/api/jobs/") :])
            if job is None:
                self._send_json({"error": "job not found"}, status=404, send_body=send_body)
            else:
                self._send_json({"job": job.snapshot()}, send_body=send_body)
            return
        if path.startswith("/api/songs/"):
            self._song_json(path[len("/api/songs/") :], send_body)
            return
        if path.startswith("/api/audio/"):
            self._song_audio(path[len("/api/audio/") :], send_body)
            return
        self._send_json({"error": "not found"}, status=404, send_body=send_body)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if not self._same_origin():
            self._reject(403, "This page only accepts requests from the viewer itself.")
            return
        if path == "/api/analyze/upload":
            self._analyze_upload(parse_qs(parsed.query).get("name", [""])[0])
            return
        if path == "/api/analyze/path":
            self._analyze_path()
            return
        if path == "/api/unreal/select":
            self._unreal_select()
            return
        match = re.fullmatch(r"/api/jobs/([0-9a-f]+)/cancel", path)
        if match:
            self._read_body(64 * 1024)
            with _JOBS_LOCK:
                job = _JOBS.get(match.group(1))
            if job is None:
                self._send_json({"error": "job not found"}, status=404)
                return
            cancel_job(job)
            self._send_json({"job": job.snapshot()})
            return
        self._reject(404, "not found")

    def _same_origin(self) -> bool:
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if (self.headers.get("Host") or "").lower() not in allowed:
            return False
        origin = self.headers.get("Origin")
        return not origin or origin.lower() in {f"http://{item}" for item in allowed}

    def _reject(self, status: int, message: str) -> None:
        # The body was not read, so this connection cannot carry another request.
        self.close_connection = True
        self._send_json({"error": message}, status=status)

    def _content_length(self) -> int | None:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return None
        return length if length >= 0 else None

    def _read_body(self, limit: int) -> bytes | None:
        length = self._content_length()
        if length is None or length > limit:
            return None
        return self.rfile.read(length) if length else b""

    def _analyze_path(self) -> None:
        body = self._read_body(64 * 1024)
        if body is None:
            self._reject(400, "Send the path as JSON.")
            return
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json({"error": "Send the path as JSON."}, status=400)
            return
        text = data.get("path") if isinstance(data, dict) else None
        audio, problem = check_audio_path(text if isinstance(text, str) else "")
        if audio is None:
            self._send_json({"error": problem}, status=400)
            return
        job, problem = start_job(audio, uploaded=False)
        if job is None:
            self._send_json({"error": problem}, status=409)
            return
        self._send_json({"job": job.snapshot()}, status=202)

    def _unreal_select(self) -> None:
        body = self._read_body(64 * 1024)
        if body is None:
            self._reject(400, "Send the song as JSON.")
            return
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json({"error": "Send the song as JSON."}, status=400)
            return
        song_id = data.get("song_id") if isinstance(data, dict) else None
        if not isinstance(song_id, str) or not song_id:
            self._send_json({"error": "Say which song to use."}, status=400)
            return
        try:
            note = select_for_unreal(song_id)
        except HandoffError as exc:
            self._send_json({"error": str(exc)}, status=409)
            return
        except OSError as exc:
            self._send_json({"error": f"Could not write {NOW_PLAYING}: {exc}"}, status=500)
            return
        self._send_json({"selected": read_now_playing() or note})

    def _analyze_upload(self, raw_name: str) -> None:
        name = safe_upload_name(unquote(raw_name))
        if name is None:
            self._reject(400, "That is not a song file. Use MP3, WAV, FLAC, OGG, AIFF, or M4A.")
            return
        length = self._content_length()
        if length is None or length == 0:
            self._reject(400, "The file is empty.")
            return
        if length > MAX_UPLOAD_BYTES:
            self._reject(413, "That file is over 1 GB. Use Type a path instead.")
            return
        if running_job() is not None:
            self._reject(409, "Another song is still being analyzed. Wait for it to finish, or press Cancel.")
            return
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        temp = UPLOAD_DIR / f".upload-{uuid.uuid4().hex}.part"
        remaining = length
        try:
            with temp.open("wb") as handle:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    handle.write(chunk)
                    remaining -= len(chunk)
            if remaining > 0:
                temp.unlink(missing_ok=True)
                self.close_connection = True
                return
            audio = place_upload(temp, name)
        except OSError as exc:
            temp.unlink(missing_ok=True)
            self._reject(500, f"Could not save the upload in {UPLOAD_DIR}: {exc}")
            return
        job, problem = start_job(audio, uploaded=True)
        if job is None:
            self._send_json({"error": problem}, status=409)
            return
        self._send_json({"job": job.snapshot()}, status=202)

    def _song_json(self, name: str, send_body: bool) -> None:
        path = resolve_song(name)
        if path is None:
            self._send_json({"error": "song not found"}, status=404, send_body=send_body)
            return
        self._send_file(path, "application/json; charset=utf-8", send_body, cache="no-store")

    def _song_audio(self, name: str, send_body: bool) -> None:
        path = resolve_song(name)
        if path is None:
            self._send_json({"error": "song not found"}, status=404, send_body=send_body)
            return
        raw_path, _duration = _peek_source(path)
        audio = resolve_audio(raw_path, path)
        if audio is None:
            self._send_json(
                {"error": "audio file not found", "source_path": raw_path or ""},
                status=404,
                send_body=send_body,
            )
            return
        content_type = audio_content_type(audio)
        if content_type is None:
            self._send_json(
                {"error": "audio type is not supported", "source_path": raw_path or ""},
                status=415,
                send_body=send_body,
            )
            return
        self._send_file(audio, content_type, send_body, cache="private, max-age=3600", ranges=True)

    def _send_json(self, payload: object, status: int = 200, send_body: bool = True) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body, send_body, cache="no-store")

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        send_body: bool,
        cache: str,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if send_body and body:
            self._write(body)

    def _send_file(
        self,
        path: Path,
        content_type: str,
        send_body: bool,
        cache: str,
        ranges: bool = False,
    ) -> None:
        try:
            size = path.stat().st_size
        except OSError as exc:
            self._send_json({"error": str(exc)}, status=404, send_body=send_body)
            return
        start = 0
        end = max(0, size - 1)
        status = 200
        if ranges and self.headers.get("Range"):
            if size <= 0:
                self._range_error(size)
                return
            parsed = parse_byte_range(self.headers.get("Range", ""), size)
            if parsed is None:
                self._range_error(size)
                return
            start, end = parsed
            status = 206
        length = 0 if size == 0 else end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        if ranges:
            self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if send_body and length:
            self._stream(path, start, length)

    def _range_error(self, size: int) -> None:
        self.send_response(416)
        self.send_header("Content-Range", f"bytes */{size}")
        self.send_header("Content-Length", "0")
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def _empty(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _stream(self, path: Path, start: int, length: int) -> None:
        # close_connection is already true for Connection: close. That still
        # needs the whole body. _client_closed means the socket dropped.
        self._client_closed = False
        remaining = length
        try:
            with path.open("rb") as handle:
                handle.seek(start)
                while remaining > 0:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    self._write(chunk)
                    if self._client_closed:
                        break
                    remaining -= len(chunk)
            if remaining > 0:
                self.close_connection = True
        except OSError as exc:
            self.close_connection = True
            if _client_gone(exc):
                return
            raise

    def _write(self, data: bytes) -> None:
        try:
            self.wfile.write(data)
        except OSError as exc:
            self.close_connection = True
            self._client_closed = True
            if _client_gone(exc):
                return
            raise

    def log_message(self, fmt: str, *args) -> None:
        request = args[0] if args else ""
        if isinstance(request, str) and any(
            part in request for part in ("/api/audio/", "/api/jobs/", "GET /api/songs HTTP")
        ):
            return
        log.info(fmt, *args)


def _client_gone(exc: BaseException) -> bool:
    if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
        return True
    winerror = getattr(exc, "winerror", None)
    return winerror in (10053, 10054, 10038, 10058)


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if exc is not None and isinstance(exc, OSError) and _client_gone(exc):
            return
        super().handle_error(request, client_address)


def bind_server(port: int) -> ViewerServer:
    """Listen on ``port``, or on a free port if that one is already taken."""

    try:
        return ViewerServer(("127.0.0.1", port), ViewerHandler)
    except OSError as exc:
        log.warning("Port %s is not available (%s). Using a free port.", port, exc)
        return ViewerServer(("127.0.0.1", 0), ViewerHandler)


def serve(port: int = 8765, *, open_browser: bool = True) -> int:
    if not HTML_PATH.is_file():
        log.error("Missing page: %s", HTML_PATH)
        return 1
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        httpd = bind_server(port)
    except OSError as exc:
        log.error("Could not start the viewer: %s", exc)
        return 1
    host, actual = httpd.server_address[:2]
    url = f"http://{host}:{actual}/"
    songs = list_songs()
    missing = sum(1 for song in songs if not song.get("audio_available"))
    log.info("Concert viewer")
    log.info("%d song%s in %s", len(songs), "" if len(songs) == 1 else "s", OUT_DIR)
    if missing:
        log.info(
            "%d song%s missing an audio file. Use Relink audio in the page.",
            missing,
            "" if missing == 1 else "s",
        )
    if shutil.which("ffmpeg") is None:
        log.info("FFmpeg was not found on PATH. WAV works; some MP3 and all M4A files need FFmpeg.")
    log.info("New songs are analyzed with %s", ANALYZER_PYTHON)
    log.info("Open %s", url)
    log.info("Press Ctrl+C to stop.")
    if open_browser:
        opener = threading.Timer(0.3, webbrowser.open, args=[url])
        opener.daemon = True
        opener.start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("Stopped.")
    finally:
        cancel_all()
        httpd.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(
        description="Open a local viewer for the analysis JSON files in out/."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Port to try first (default 8765). A free port is used if it is busy.",
    )
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser window.")
    args = parser.parse_args(argv)
    if args.port < 0 or args.port > 65535:
        log.error("Port must be between 0 and 65535.")
        return 1
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, OSError):
        pass
    return serve(args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
