"""Assemble an analysis into the versioned JSON contract and write it."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from concert.types import SCHEMA_VERSION, Analysis, Event, Section, Summary

_TOP_KEYS = ("schema_version", "source", "summary", "frames", "structure", "events")
_SOURCE_KEYS = ("path", "duration_s", "sr", "analyzed_with")
_SUMMARY_KEYS = (
    "tempo",
    "mode",
    "mode_confidence",
    "energy_mean",
    "brightness_mean",
    "beat_strength",
    "bass_ratio",
    "onset_density",
    "answer",
    "world_scores",
    "world",
    "secret",
)
_FRAME_KEYS = ("fps", "t", "energy", "fast", "slow", "bass", "mids", "highs")
_FLAG_KEYS = ("building", "breakdown", "drop")


def write_analysis(analysis: Analysis, path: Path, fps: float) -> dict:
    """Resample frames to ``fps``, validate the contract, and write JSON.

    Continuous curves are linearly interpolated onto the output grid.
    Flag tracks, when present, use nearest-frame sampling so a 0/1 flag
    does not become a fraction.
    """

    payload = to_jsonable(assemble(analysis, fps))
    validate_payload(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return payload


def assemble(analysis: Analysis, fps: float) -> dict:
    """Build the JSON object. Floats are still full precision; rounding happens later."""

    if fps <= 0:
        raise ValueError("output fps must be positive")
    t_out = _output_times(analysis.duration_s, fps)
    series = {
        "energy": analysis.energy,
        "fast": analysis.fast,
        "slow": analysis.slow,
        "bass": analysis.bass,
        "mids": analysis.mids,
        "highs": analysis.highs,
    }
    frames: dict[str, object] = {
        "fps": int(fps) if float(fps).is_integer() else float(fps),
        "t": t_out,
    }
    for name, values in series.items():
        frames[name] = _resample_linear(analysis.t, values, t_out)
    for name in _FLAG_KEYS:
        flags = getattr(analysis, name)
        if flags is not None:
            frames[name] = _resample_nearest(analysis.t, flags, t_out).astype(np.int64)

    summary = _summary_dict(analysis.summary)
    return {
        "schema_version": analysis.schema_version,
        "source": {
            "path": analysis.source_path,
            "duration_s": analysis.duration_s,
            "sr": analysis.sr,
            "analyzed_with": {
                "stems": bool(analysis.used_stems),
                "structure": analysis.structure_backend,
            },
        },
        "summary": summary,
        "frames": frames,
        "structure": {
            "beats": np.asarray(analysis.structure.beats, dtype=np.float64),
            "downbeats": np.asarray(analysis.structure.downbeats, dtype=np.float64),
            "sections": [_section_dict(section) for section in analysis.structure.sections],
        },
        "events": [_event_dict(event) for event in sorted(analysis.events, key=lambda item: item.t)],
    }


def validate_payload(payload: dict) -> None:
    """Raise ``ValueError`` if a required key is missing or a frame track is ragged."""

    for key in _TOP_KEYS:
        if key not in payload:
            raise ValueError(f"JSON is missing '{key}'")
    if payload["schema_version"] != SCHEMA_VERSION:
        raise ValueError(f"schema_version must be {SCHEMA_VERSION}")
    source = payload["source"]
    summary = payload["summary"]
    frames = payload["frames"]
    if not isinstance(source, dict) or not isinstance(summary, dict) or not isinstance(frames, dict):
        raise ValueError("source, summary, and frames must be objects")
    for key in _SOURCE_KEYS:
        if key not in source:
            raise ValueError(f"JSON source is missing '{key}'")
    for key in _SUMMARY_KEYS:
        if key not in summary:
            raise ValueError(f"JSON summary is missing '{key}'")
    for key in _FRAME_KEYS:
        if key not in frames:
            raise ValueError(f"JSON frames are missing '{key}'")
    n = len(frames["t"])
    if n == 0:
        raise ValueError("JSON frames.t is empty")
    for key in _FRAME_KEYS:
        if key == "fps":
            continue
        if len(frames[key]) != n:
            raise ValueError(f"frames.{key} has length {len(frames[key])}, expected {n}")
    for key in _FLAG_KEYS:
        if key in frames and len(frames[key]) != n:
            raise ValueError(f"frames.{key} has length {len(frames[key])}, expected {n}")
    times = frames["t"]
    if any(times[i] > times[i + 1] for i in range(n - 1)):
        raise ValueError("frames.t must be sorted")


def to_jsonable(value: object) -> object:
    """Convert numpy values to plain JSON, rounding floats to 4 decimal places."""

    if isinstance(value, dict):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, np.ndarray):
        return to_jsonable(value.tolist())
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            return None
        return round(number, 4)
    return value


def _summary_dict(summary: Summary) -> dict:
    return {
        "tempo": summary.tempo,
        "mode": summary.mode,
        "mode_confidence": summary.mode_confidence,
        "energy_mean": summary.energy_mean,
        "brightness_mean": summary.brightness_mean,
        "beat_strength": summary.beat_strength,
        "bass_ratio": summary.bass_ratio,
        "onset_density": summary.onset_density,
        "answer": summary.answer,
        "world_scores": summary.world_scores,
        "world": summary.world,
        "secret": summary.secret,
    }


def _section_dict(section: Section) -> dict:
    return {"start": section.start, "end": section.end, "label": section.label}


def _event_dict(event: Event) -> dict:
    payload: dict[str, object] = {"type": event.type, "t": event.t, "strength": event.strength}
    if event.name is not None:
        payload["name"] = event.name
    if event.duration is not None:
        payload["duration"] = event.duration
    if event.visual is not None:
        payload["visual"] = event.visual
    return payload


def _output_times(duration_s: float, fps: float) -> np.ndarray:
    """One frame per ``1/fps`` second, starting at 0, covering the song."""

    if duration_s <= 0 or fps <= 0:
        return np.zeros(1, dtype=np.float64)
    count = max(1, int(np.round(duration_s * fps)))
    return np.arange(count, dtype=np.float64) / fps


def _resample_linear(t: np.ndarray, values: np.ndarray, t_out: np.ndarray) -> np.ndarray:
    source_t = np.asarray(t, dtype=np.float64)
    source = np.nan_to_num(np.asarray(values, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    if source_t.size == 0 or source.size == 0:
        return np.zeros(t_out.shape, dtype=np.float64)
    if source_t.size == 1 or source.size == 1:
        return np.full(t_out.shape, float(source.reshape(-1)[0]), dtype=np.float64)
    n = min(source_t.size, source.size)
    return np.interp(t_out, source_t[:n], source[:n]).astype(np.float64)


def _resample_nearest(t: np.ndarray, values: np.ndarray, t_out: np.ndarray) -> np.ndarray:
    source_t = np.asarray(t, dtype=np.float64)
    source = np.asarray(values)
    if source_t.size == 0 or source.size == 0:
        return np.zeros(t_out.shape, dtype=np.float64)
    n = min(source_t.size, source.size)
    source_t = source_t[:n]
    source = source[:n]
    index = np.searchsorted(source_t, t_out, side="left")
    index = np.clip(index, 0, n - 1)
    previous = np.clip(index - 1, 0, n - 1)
    take_previous = np.abs(t_out - source_t[previous]) <= np.abs(source_t[index] - t_out)
    choose = np.where(take_previous, previous, index)
    return np.asarray(source[choose])
