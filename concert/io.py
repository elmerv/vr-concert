"""Load audio, and cache feature arrays keyed by the file and the config.

Stem separation lives here too. Until that milestone, asking for stems
logs a warning and returns None so the rest of the run can use the mix.
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
from pathlib import Path

import librosa
import numpy as np

log = logging.getLogger(__name__)

_FEATURE_ARRAYS = (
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


def load_audio(path: Path | str, sr: int = 22050, mono: bool = True) -> tuple[np.ndarray, int]:
    """Read a song into a float array at the analysis sample rate.

    Mono mixes the channels down to one, which is the signal the feature
    extractors expect. The returned samples are in the -1..1 range.
    """

    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Audio file not found: {path}")
    samples, sample_rate = librosa.load(path, sr=sr, mono=mono)
    samples = np.asarray(samples, dtype=np.float64)
    if samples.size == 0:
        raise ValueError(f"{path} has no samples")
    return samples, int(sample_rate)


def load_stems(path: Path | str, sr: int = 22050) -> dict[str, np.ndarray] | None:
    """Return drums, bass, other, and vocals, resampled to ``sr``.

    Returns None when Demucs is not installed, or when stem separation
    has not been wired up yet. Callers should keep analyzing the mix.
    """

    path = Path(path)
    if sr <= 0:
        raise ValueError("sr must be positive")
    if importlib.util.find_spec("demucs") is None:
        log.warning(
            "Demucs is not installed, so %s will be analyzed from the mix. "
            'Install the stems extra (pip install -e ".[stems]") to separate it.',
            path.name,
        )
        return None
    log.warning(
        "Demucs is installed, but stem separation is not wired up yet. Using the mix for %s.",
        path.name,
    )
    return None


def sha1_file(path: Path | str, chunk: int = 1024 * 1024) -> str:
    """SHA-1 of the file bytes. Combined with the config hash to name a cache entry."""

    digest = hashlib.sha1()
    with Path(path).open("rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def cache_key(file_hash: str, config_hash: str) -> str:
    """Cache name: file identity plus the feature settings that produced the arrays."""

    return f"{file_hash}_{config_hash}"


def feature_cache_path(cache_dir: Path, file_hash: str, config_hash: str) -> Path:
    return cache_dir / "features" / f"{cache_key(file_hash, config_hash)}.npz"


def save_feature_cache(
    path: Path,
    *,
    sr: int,
    hop: int,
    arrays: dict[str, np.ndarray],
) -> None:
    """Write the raw feature arrays. Normalized copies are rebuilt on load."""

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {name: np.asarray(arrays[name]) for name in _FEATURE_ARRAYS}
    payload["sr"] = np.int64(sr)
    payload["hop"] = np.int64(hop)
    np.savez_compressed(path, **payload)


def load_feature_cache(path: Path) -> dict[str, np.ndarray] | None:
    """Read a feature cache, or return None if it is missing or unreadable."""

    if not path.is_file():
        return None
    try:
        with np.load(path) as data:
            missing = [name for name in (*_FEATURE_ARRAYS, "sr", "hop") if name not in data.files]
            if missing:
                log.warning("Feature cache %s is missing %s; recomputing.", path.name, ", ".join(missing))
                return None
            return {name: np.array(data[name]) for name in data.files}
    except (OSError, ValueError) as exc:
        log.warning("Could not read feature cache %s (%s); recomputing.", path.name, exc)
        return None
