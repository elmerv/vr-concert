#!/usr/bin/env python3
"""Write out/<song>_curves.csv for Unreal: import it as a Curve Table.

Layout (Epic's Curve Table CSV): the first row is ``Name`` then the key
times in seconds; each other row is a curve name then its values.

From the analysis folder:

    .venv\\Scripts\\python.exe tools\\export_unreal.py out\\song.json
    .venv\\Scripts\\python.exe tools\\export_unreal.py --all
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parents[1] / "out"
CURVES = ("energy", "fast", "slow", "bass", "mids", "highs")


def export(json_path: Path, keys_per_s: float) -> Path:
    frames = json.loads(json_path.read_text(encoding="utf-8"))["frames"]
    times = frames["t"]
    step = max(1, round(float(frames.get("fps") or 30) / keys_per_s))
    picks = list(range(0, len(times), step))
    if picks[-1] != len(times) - 1:
        picks.append(len(times) - 1)
    csv_path = json_path.with_name(f"{json_path.stem}_curves.csv")
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Name", *(times[i] for i in picks)])
        for name in CURVES:
            writer.writerow([name, *(frames[name][i] for i in picks)])
    print(f"wrote {csv_path} ({len(picks)} keys per curve)")
    return csv_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export analysis curves as an Unreal Curve Table CSV.")
    parser.add_argument("json", nargs="*", type=Path, help="out\\<song>.json file(s)")
    parser.add_argument("--all", action="store_true", help="Export every song in out\\")
    parser.add_argument("--rate", type=float, default=15, help="Keys per second (default 15; the JSON has 30)")
    args = parser.parse_args(argv)
    files = sorted(OUT_DIR.glob("*.json")) if args.all else args.json
    if not files or args.rate <= 0:
        parser.error("give a JSON file or --all, and a --rate above 0")
    failed = 0
    for path in files:
        try:
            export(path, args.rate)
        except (OSError, KeyError, IndexError, ValueError) as exc:
            failed += 1
            print(f"could not export {path}: {exc}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
