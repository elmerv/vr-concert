#!/usr/bin/env python3
"""Plot one song's curves, and any flags, events, or hand labels that exist.

The figure shares one time axis:
  energy, fast, and slow
  bass, mids, and highs
  shaded spans where building, breakdown, or drop flags are present
  markers for detected events, faint downbeat ticks, section labels on top
  dashed markers for a matching file in labels/, when one exists
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import numpy as np
import yaml

log = logging.getLogger("concert.plot")

ROOT = Path(__file__).resolve().parents[1]

FLAG_STYLE = {
    "building": "#e07a3d",
    "breakdown": "#7eb6ff",
    "drop": "#e25b5b",
}
EVENT_COLORS = {
    "build_start": "#e07a3d",
    "build_end": "#c46a2a",
    "breakdown_start": "#3d6fe0",
    "breakdown_end": "#3d6fe0",
    "drop": "#d62728",
    "sfx": "#6b4c9a",
}
SECTION_COLORS = ("#f4e1c1", "#d7ead7", "#d6e2f5", "#f3d6d6", "#e6d9f2", "#f7efc2")


def plot_song(
    json_path: Path,
    *,
    audio: Path | None = None,
    show: bool = False,
    labels_path: Path | None = None,
) -> Path:
    """Draw ``json_path`` and save a PNG beside it. Returns the PNG path."""

    json_path = Path(json_path)
    data = json.loads(json_path.read_text(encoding="utf-8"))
    frames = data.get("frames") or {}
    missing = [key for key in ("t", "energy", "fast", "slow", "bass", "mids", "highs") if key not in frames]
    if missing:
        raise ValueError(f"{json_path} is missing frame curves: {', '.join(missing)}")

    t = _array(frames["t"])
    energy = _array(frames["energy"])
    fast = _array(frames["fast"])
    slow = _array(frames["slow"])
    bass = _array(frames["bass"])
    mids = _array(frames["mids"])
    highs = _array(frames["highs"])

    structure = data.get("structure") or {}
    sections = structure.get("sections") or []
    labels = _load_labels(json_path, audio, labels_path)

    plt = _pyplot(show)
    n_rows = 3 if sections else 2
    height_ratios = [0.32, 2.1, 2.1] if sections else [1.0, 1.0]
    fig = plt.figure(figsize=(12.5, 7.6 if sections else 6.8), constrained_layout=True)
    grid = fig.add_gridspec(n_rows, 1, height_ratios=height_ratios)
    row = 0
    section_axis = None
    if sections:
        section_axis = fig.add_subplot(grid[row])
        row += 1
    energy_axis = fig.add_subplot(grid[row])
    row += 1
    band_axis = fig.add_subplot(grid[row], sharex=energy_axis)
    if section_axis is not None:
        section_axis.sharex(energy_axis)

    _draw_sections(section_axis, sections)
    _draw_curves(
        energy_axis,
        t,
        (("energy", energy, "#1c1c1c", 1.8), ("fast", fast, "#e07a3d", 1.25), ("slow", slow, "#2f6fdb", 1.45)),
        ylabel="Energy",
    )
    _draw_curves(
        band_axis,
        t,
        (("bass", bass, "#6b3fa0", 1.25), ("mids", mids, "#2a9d6e", 1.25), ("highs", highs, "#c49214", 1.25)),
        ylabel="Bands",
    )
    band_axis.set_xlabel("Time (s)")

    for axis, show_legend in ((energy_axis, True), (band_axis, False)):
        _shade_flags(axis, t, frames, show_legend=show_legend)
        _downbeats(axis, structure.get("downbeats") or [])
    _mark_events(energy_axis, data.get("events") or [], detected=True)
    _legend(energy_axis)
    if labels is not None:
        _mark_events(energy_axis, labels.get("events") or [], detected=False)
        log.info("overlaid hand labels from %s", labels.get("_path"))

    duration = (data.get("source") or {}).get("duration_s")
    if isinstance(duration, (int, float)) and duration > 0:
        energy_axis.set_xlim(0.0, float(duration))

    fig.suptitle(_title(json_path, data, labels), fontsize=12)
    png_path = json_path.with_suffix(".png")
    fig.savefig(png_path, dpi=120)
    if show:
        plt.show()
    else:
        plt.close(fig)
    return png_path


def _draw_curves(axis, t: np.ndarray, series: tuple, ylabel: str) -> None:
    arrays = []
    for label, values, color, width in series:
        axis.plot(t, values, color=color, lw=width, label=label)
        arrays.append(values)
    axis.set_ylabel(ylabel)
    axis.set_ylim(*_ylim(arrays))
    axis.grid(True, axis="both", color="0.85", lw=0.6)
    _legend(axis)
    axis.tick_params(labelsize=8)


def _draw_sections(axis, sections: list) -> None:
    if axis is None:
        return
    for index, section in enumerate(sections):
        start = float(section.get("start", 0.0))
        end = float(section.get("end", start))
        color = SECTION_COLORS[index % len(SECTION_COLORS)]
        axis.axvspan(start, end, color=color, alpha=0.95)
        axis.text(
            0.5 * (start + end),
            0.5,
            str(section.get("label", "")),
            ha="center",
            va="center",
            fontsize=8,
            clip_on=True,
        )
    axis.set_ylim(0.0, 1.0)
    axis.set_yticks([])
    axis.tick_params(labelbottom=False, length=0)
    for spine in axis.spines.values():
        spine.set_visible(False)


def _shade_flags(axis, t: np.ndarray, frames: dict, *, show_legend: bool) -> None:
    for name, color in FLAG_STYLE.items():
        if name not in frames:
            continue
        spans = _true_spans(_array(frames[name]) >= 0.5, t)
        for index, (start, end) in enumerate(spans):
            label = name if show_legend and index == 0 else None
            axis.axvspan(start, end, color=color, alpha=0.16, label=label, lw=0)


def _downbeats(axis, downbeats: list) -> None:
    if not downbeats:
        return
    times = np.asarray(downbeats, dtype=np.float64)
    # Short ticks along the bottom. X is in seconds, Y is a fraction of the axes.
    axis.vlines(
        times,
        0.0,
        0.045,
        transform=axis.get_xaxis_transform(),
        colors="0.35",
        lw=0.6,
        alpha=0.45,
    )


def _mark_events(axis, events: list, *, detected: bool) -> None:
    for index, event in enumerate(events):
        if "t" not in event:
            continue
        when = float(event["t"])
        kind = str(event.get("type", "event"))
        if detected:
            color = EVENT_COLORS.get(kind, "#444444")
            text = event.get("name") or kind
            linestyle = "-"
        else:
            color = "#222222"
            text = "label: " + str(event.get("name") or kind)
            linestyle = "--"
        axis.axvline(when, color=color, lw=0.9, ls=linestyle, alpha=0.85)
        axis.text(
            when,
            0.98 - (index % 4) * 0.1,
            text,
            transform=axis.get_xaxis_transform(),
            rotation=90,
            va="top",
            ha="right",
            fontsize=7,
            color=color,
            clip_on=True,
        )


def _true_spans(flag: np.ndarray, t: np.ndarray) -> list[tuple[float, float]]:
    if flag.size == 0 or t.size == 0:
        return []
    n = min(flag.size, t.size)
    flag = np.asarray(flag[:n], dtype=bool)
    times = t[:n]
    padded = np.concatenate([[False], flag, [False]])
    changes = np.diff(padded.astype(np.int8))
    starts = np.flatnonzero(changes == 1)
    ends = np.flatnonzero(changes == -1)
    spans = []
    for start, end in zip(starts, ends):
        t1_index = min(int(end), n - 1)
        spans.append((float(times[int(start)]), float(times[t1_index])))
    return spans


def _title(json_path: Path, data: dict, labels: dict | None) -> str:
    source = (data.get("source") or {}).get("path") or json_path.stem
    summary = data.get("summary") or {}
    bits = [Path(str(source)).name]
    for key, label, digits in (
        ("energy_mean", "energy", 2),
        ("brightness_mean", "brightness", 2),
        ("bass_ratio", "bass ratio", 2),
        ("onset_density", "onsets/s", 1),
    ):
        value = summary.get(key)
        if isinstance(value, (int, float)):
            bits.append(f"{label} {value:.{digits}f}")
    if summary.get("answer"):
        bits.append(str(summary["answer"]))
    if summary.get("world"):
        bits.append(f"world {summary['world']}")
    if labels and labels.get("world"):
        bits.append(f"labeled {labels['world']}")
    return "  |  ".join(bits)


def _load_labels(json_path: Path, audio: Path | None, explicit: Path | None) -> dict | None:
    path = _find_labels(json_path, audio, explicit)
    if path is None:
        return None
    try:
        with path.open(encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except yaml.YAMLError as exc:
        log.warning("Could not read labels %s (%s)", path, exc)
        return None
    if not isinstance(data, dict):
        log.warning("Labels file %s is not a mapping", path)
        return None
    data["_path"] = str(path)
    return data


def _find_labels(json_path: Path, audio: Path | None, explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit if explicit.is_file() else None
    stems = [json_path.stem]
    if audio is not None:
        stems.append(audio.stem)
    roots = [ROOT / "labels", Path.cwd() / "labels", json_path.parent / "labels"]
    seen: set[Path] = set()
    for root in roots:
        for stem in stems:
            candidate = root / f"{stem}.yaml"
            if candidate in seen:
                continue
            seen.add(candidate)
            if candidate.is_file():
                return candidate
    return None


def _legend(axis) -> None:
    """Keep the key off the curves so a loud ending does not hide under it."""

    axis.legend(
        loc="upper left",
        bbox_to_anchor=(1.01, 1.0),
        borderaxespad=0.0,
        fontsize=8,
        frameon=False,
    )


def _ylim(arrays: list[np.ndarray]) -> tuple[float, float]:
    peak = 0.0
    for array in arrays:
        if array.size:
            peak = max(peak, float(np.max(array)))
    return 0.0, max(1.0, peak) * 1.05


def _array(values) -> np.ndarray:
    return np.asarray(values, dtype=np.float64)


def _pyplot(show: bool):
    import matplotlib

    if not show:
        matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    return plt


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Plot a Project Concert analysis JSON file.")
    parser.add_argument("json_path", type=Path, help="Analysis JSON written by analyze.py")
    parser.add_argument("--audio", type=Path, help="Matching audio file; used to find hand labels by name")
    parser.add_argument("--labels", type=Path, help="Hand-label YAML to overlay (default: labels/<song>.yaml)")
    parser.add_argument("--show", action="store_true", help="Open an interactive window after saving the PNG")
    args = parser.parse_args(argv)
    if not args.json_path.is_file():
        log.error("JSON not found: %s", args.json_path)
        return 1
    png_path = plot_song(args.json_path, audio=args.audio, show=args.show, labels_path=args.labels)
    log.info("wrote %s", png_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
