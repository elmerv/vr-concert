#!/usr/bin/env python3
"""Turn a song into a Project Concert JSON file and a plot of its curves.

This build writes the energy curve, its fast and slow followers, and the
bass, mid, and high bands. Flags, beats, worlds, and sound effects are
later milestones; their JSON fields are present and empty.
"""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

import numpy as np

from concert.config import ConfigError, ProjectConfig, load_project
from concert.energy import energy_curves
from concert.export import write_analysis
from concert.features import compute_features, features_from_cache
from concert.io import (
    feature_cache_path,
    load_audio,
    load_feature_cache,
    load_stems,
    save_feature_cache,
    sha1_file,
)
from concert.types import ANSWERS, Analysis, Features, Structure, Summary
from tools.plot import plot_song

log = logging.getLogger("concert")

AUDIO_SUFFIXES = {".wav", ".wave", ".mp3", ".flac", ".ogg", ".aif", ".aiff", ".m4a", ".aac"}

_CACHE_KEYS = (
    "rms",
    "bass",
    "mids",
    "highs",
    "onset",
    "centroid",
    "flatness",
    "chroma",
    "mel_db",
)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = _parse_args(argv)
    try:
        config = load_project()
    except ConfigError as exc:
        log.error("%s", exc)
        return 1

    songs = _collect_songs(args.path)
    if not songs:
        log.error("No audio files in %s", args.path)
        return 1

    if args.structure:
        log.warning(
            "Beat and section tracking is not in this build yet. "
            "structure.beats, downbeats, and sections will be empty."
        )

    args.out.mkdir(parents=True, exist_ok=True)
    failed = 0
    for song in songs:
        try:
            _analyze_one(song, args, config)
        except Exception:
            failed += 1
            log.exception("Failed on %s", song)
    if failed:
        log.error("%d of %d file(s) failed", failed, len(songs))
        return 1
    return 0


def _analyze_one(path: Path, args: argparse.Namespace, config: ProjectConfig) -> None:
    started = time.perf_counter()
    analysis_cfg = config.analysis
    samples, sample_rate = load_audio(path, sr=analysis_cfg.sr, mono=True)
    duration_s = float(samples.shape[0]) / float(sample_rate)

    stems = load_stems(path, sr=sample_rate) if args.stems else None
    features = _features_for(path, samples, sample_rate, config, stems, use_cache=not args.no_cache)
    curves = energy_curves(
        features.rms_n,
        features.onset_n,
        features.centroid_n,
        features.frame_rate,
        analysis_cfg.energy_weights,
        analysis_cfg.ema_seconds,
    )
    summary = _summary(features, curves.energy, duration_s, args.answer)
    analysis = Analysis(
        source_path=path.as_posix(),
        duration_s=duration_s,
        sr=sample_rate,
        used_stems=stems is not None,
        structure_backend=None,
        summary=summary,
        frame_rate_hz=features.frame_rate,
        t=features.t,
        energy=curves.energy,
        fast=curves.fast,
        slow=curves.slow,
        bass=features.bass_n,
        mids=features.mids_n,
        highs=features.highs_n,
        structure=Structure(),
    )
    json_path = args.out / f"{path.stem}.json"
    write_analysis(analysis, json_path, fps=analysis_cfg.output_fps)
    png_path = plot_song(json_path)

    parts = [
        f"{path.name} | {duration_s:.1f}s",
        f"energy {summary.energy_mean:.2f}",
        f"brightness {summary.brightness_mean:.2f}",
        f"bass ratio {summary.bass_ratio:.2f}",
        f"{summary.onset_density:.2f} onsets/s",
    ]
    if args.answer:
        parts.append(f"answer {args.answer}")
    log.info("%s", " | ".join(parts))
    log.info("wrote %s", json_path)
    log.info("wrote %s", png_path)
    log.info("finished in %.1fs", time.perf_counter() - started)


def _features_for(
    path: Path,
    samples,
    sample_rate: int,
    config: ProjectConfig,
    stems: dict | None,
    *,
    use_cache: bool,
) -> Features:
    analysis_cfg = config.analysis
    cache_path = feature_cache_path(
        config.root / ".cache",
        sha1_file(path),
        analysis_cfg.feature_hash(),
    )
    if use_cache:
        cached = load_feature_cache(cache_path)
        if cached is not None:
            features = features_from_cache(cached, analysis_cfg)
            if features is not None:
                log.info("loaded cached features for %s", path.name)
                return features
    elif cache_path.is_file():
        log.info("ignoring the feature cache for %s", path.name)

    features = compute_features(samples, sample_rate, analysis_cfg, stems=stems)
    if use_cache:
        save_feature_cache(
            cache_path,
            sr=features.sr,
            hop=features.hop,
            arrays={key: getattr(features, key) for key in _CACHE_KEYS},
        )
        log.info("cached features at %s", cache_path.name)
    return features


def _summary(features: Features, energy, duration_s: float, answer: str | None) -> Summary:
    """Song-level numbers that can be read off the curves without a world model.

    Bass ratio uses the raw band sums, not the per-song normalized curves,
    so a quiet song with a heavy low end still reads as bassy. Onset
    density is how many detected hits or notes land per second.
    """

    bass = _mean(features.bass)
    mids = _mean(features.mids)
    highs = _mean(features.highs)
    total = bass + mids + highs
    density = float(features.onset_times.size) / duration_s if duration_s > 0 else 0.0
    return Summary(
        energy_mean=_mean(energy),
        brightness_mean=_mean(features.centroid_n),
        bass_ratio=(bass / total) if total > 1e-12 else 0.0,
        onset_density=density,
        answer=answer,
    )


def _mean(values) -> float:
    array = np.asarray(values, dtype=np.float64)
    if array.size == 0:
        return 0.0
    return float(np.mean(array))


def _collect_songs(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    if not path.is_dir():
        log.error("Path not found: %s", path)
        return []
    songs = [
        item
        for item in path.iterdir()
        if item.is_file() and item.suffix.lower() in AUDIO_SUFFIXES and not item.name.startswith(".")
    ]
    return sorted(songs, key=lambda item: item.name.lower())


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze a song into a Project Concert JSON file and a plot of its curves."
    )
    parser.add_argument("path", type=Path, help="Audio file, or a folder of audio files")
    parser.add_argument("--out", type=Path, default=Path("out"), help="Directory for JSON and PNG (default: out)")
    parser.add_argument(
        "--answer",
        choices=ANSWERS,
        help="Who the song is for. Stored on the summary; world scoring uses it later.",
    )
    parser.add_argument("--stems", action="store_true", help="Separate drums, bass, other, and vocals with Demucs")
    parser.add_argument("--structure", action="store_true", help="Detect beats, downbeats, and sections")
    parser.add_argument("--no-cache", action="store_true", help="Recompute features even if a cache entry exists")
    return parser.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(main())
