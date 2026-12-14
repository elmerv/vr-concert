"""Per-frame features. Librosa is allowed in this module and nowhere downstream.

The analysis grid is ``sr`` and ``hop`` from config (22050 Hz, hop 512),
about 43 frames per second. Curves that the rest of the pipeline treats as
0–1 are percentile-normalized per song, so one loud hit does not flatten
the rest of the picture.
"""

from __future__ import annotations

import logging

import librosa
import numpy as np

from concert.config import AnalysisConfig
from concert.types import Features

log = logging.getLogger(__name__)


def norm(x: np.ndarray, lo_pct: float = 5, hi_pct: float = 95) -> np.ndarray:
    """Stretch a curve to 0–1 using this song's own low and high percentiles.

    The 5th percentile becomes 0 and the 95th becomes 1. The outer tails
    are clipped, so a single silence or a single clap does not squash the
    rest of the song into a flat line.
    """

    x = np.asarray(x, dtype=np.float64)
    if x.size == 0:
        return x.copy()
    lo, hi = np.percentile(x, lo_pct), np.percentile(x, hi_pct)
    return np.clip((x - lo) / (hi - lo + 1e-9), 0.0, 1.0)


def compute_log_mel(
    y: np.ndarray,
    sr: int,
    n_fft: int,
    hop: int,
    n_mels: int = 64,
) -> np.ndarray:
    """Log-mel spectrogram, shape ``(n_mels, frames)``, in dB relative to the peak.

    The peak of this signal is 0 dB and quieter moments are negative.
    Template matching, later, compares these bands after each one is
    standardized, so the absolute offset is removed.
    """

    mel = librosa.feature.melspectrogram(
        y=y,
        sr=sr,
        n_fft=n_fft,
        hop_length=hop,
        n_mels=n_mels,
        power=2.0,
    )
    peak = float(np.max(mel)) if mel.size else 0.0
    ref = peak if peak > 0.0 else 1.0
    return np.asarray(librosa.power_to_db(mel, ref=ref), dtype=np.float64)


def compute_features(
    y: np.ndarray,
    sr: int,
    config: AnalysisConfig,
    stems: dict[str, np.ndarray] | None = None,
) -> Features:
    """Measure one song on the analysis grid.

    Bands are summed STFT magnitude between the config edges (by default
    bass 20–150 Hz, mids 150–2000 Hz, highs 2000 Hz up to Nyquist).
    Onset strength prefers the drums stem when one is present, because
    hits read more clearly there. Chroma prefers the "other" stem, so a
    vocal melody does not dominate the key estimate. Both fall back to
    the mix.
    """

    y = np.asarray(y, dtype=np.float64)
    if y.ndim != 1:
        raise ValueError("compute_features expects a mono array")
    if sr != config.sr:
        log.warning("Audio sample rate is %s; config asked for %s. Using the audio rate.", sr, config.sr)

    n_fft = config.n_fft
    hop = config.hop
    onset_y = _stem_or_mix(stems, "drums", y)
    chroma_y = _stem_or_mix(stems, "other", y)

    magnitude = np.abs(librosa.stft(y, n_fft=n_fft, hop_length=hop)).astype(np.float64)
    freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
    reference = int(magnitude.shape[1])

    rms = librosa.feature.rms(y=y, frame_length=n_fft, hop_length=hop)[0]
    centroid = librosa.feature.spectral_centroid(y=y, sr=sr, n_fft=n_fft, hop_length=hop)[0]
    flatness = librosa.feature.spectral_flatness(y=y, n_fft=n_fft, hop_length=hop)[0]
    onset = librosa.onset.onset_strength(y=onset_y, sr=sr, hop_length=hop, n_fft=n_fft)
    chroma = librosa.feature.chroma_cqt(y=chroma_y, sr=sr, hop_length=hop, n_chroma=12)
    mel_db = compute_log_mel(y, sr, n_fft, hop, config.n_mels)

    bass = _band_energy(magnitude, freqs, *config.bands_hz["bass"])
    mids = _band_energy(magnitude, freqs, *config.bands_hz["mids"])
    highs = _band_energy(magnitude, freqs, *config.bands_hz["highs"], include_hi=True)

    curves = {
        "rms": rms,
        "bass": bass,
        "mids": mids,
        "highs": highs,
        "onset": onset,
        "centroid": centroid,
        "flatness": flatness,
        "chroma": chroma,
        "mel_db": mel_db,
    }
    _warn_if_misaligned(curves, reference)
    aligned = {name: _fit_time(reference, values) for name, values in curves.items()}
    return _assemble(aligned, sr=sr, hop=hop, config=config)


def features_from_cache(arrays: dict[str, np.ndarray], config: AnalysisConfig) -> Features | None:
    """Rebuild a ``Features`` object from cached raw arrays.

    Returns None when the cache was written for a different sample rate
    or hop, so the caller recomputes instead of mixing two grids.
    """

    sr = int(np.asarray(arrays["sr"]).reshape(-1)[0])
    hop = int(np.asarray(arrays["hop"]).reshape(-1)[0])
    if sr != config.sr or hop != config.hop:
        log.warning("Feature cache grid (%s, hop %s) does not match config; recomputing.", sr, hop)
        return None
    aligned = {name: np.asarray(arrays[name]) for name in (
        "rms", "bass", "mids", "highs", "onset", "centroid", "flatness", "chroma", "mel_db"
    )}
    return _assemble(aligned, sr=sr, hop=hop, config=config)


def _assemble(
    aligned: dict[str, np.ndarray],
    *,
    sr: int,
    hop: int,
    config: AnalysisConfig,
) -> Features:
    cleaned = {name: _clean(values) for name, values in aligned.items()}
    n = int(cleaned["rms"].shape[0])
    t = librosa.frames_to_time(np.arange(n), sr=sr, hop_length=hop).astype(np.float64)
    frame_rate = float(sr) / float(hop)
    lo, hi = config.normalize_pct
    onset_times = librosa.onset.onset_detect(
        onset_envelope=cleaned["onset"],
        sr=sr,
        hop_length=hop,
        units="time",
    )
    features = Features(
        rms=cleaned["rms"],
        bass=cleaned["bass"],
        mids=cleaned["mids"],
        highs=cleaned["highs"],
        onset=cleaned["onset"],
        centroid=cleaned["centroid"],
        flatness=cleaned["flatness"],
        chroma=cleaned["chroma"],
        mel_db=cleaned["mel_db"],
        rms_n=norm(cleaned["rms"], lo, hi),
        bass_n=norm(cleaned["bass"], lo, hi),
        mids_n=norm(cleaned["mids"], lo, hi),
        highs_n=norm(cleaned["highs"], lo, hi),
        onset_n=norm(cleaned["onset"], lo, hi),
        centroid_n=norm(cleaned["centroid"], lo, hi),
        flatness_n=norm(cleaned["flatness"], lo, hi),
        onset_times=np.asarray(onset_times, dtype=np.float64),
        frame_rate=frame_rate,
        t=t,
        sr=sr,
        hop=hop,
    )
    log.info("%d feature frames at %.2f Hz", n, frame_rate)
    return features


def _stem_or_mix(
    stems: dict[str, np.ndarray] | None,
    name: str,
    mix: np.ndarray,
) -> np.ndarray:
    if not stems or name not in stems or stems[name] is None:
        return mix
    stem = np.asarray(stems[name], dtype=np.float64)
    if stem.ndim != 1 or stem.size == 0:
        log.warning("Stem '%s' is empty; using the mix.", name)
        return mix
    return stem


def _band_energy(
    magnitude: np.ndarray,
    freqs: np.ndarray,
    lo: float,
    hi: float,
    include_hi: bool = False,
) -> np.ndarray:
    """Sum STFT magnitude inside a frequency band, one value per frame.

    The top band includes its upper edge so Nyquist is not dropped.
    """

    if include_hi:
        mask = (freqs >= lo) & (freqs <= hi)
    else:
        mask = (freqs >= lo) & (freqs < hi)
    if not np.any(mask):
        return np.zeros(magnitude.shape[1], dtype=np.float64)
    return magnitude[mask].sum(axis=0).astype(np.float64)


def _fit_time(reference: int, values: np.ndarray) -> np.ndarray:
    """Crop or pad so the last axis matches the STFT frame count."""

    values = np.asarray(values, dtype=np.float64)
    length = int(values.shape[-1] if values.ndim > 1 else values.shape[0])
    if length == reference:
        return values
    if length == 0:
        shape = (reference,) if values.ndim == 1 else (*values.shape[:-1], reference)
        return np.zeros(shape, dtype=np.float64)
    if length > reference:
        return values[..., :reference] if values.ndim > 1 else values[:reference]
    pad = reference - length
    if values.ndim == 1:
        return np.concatenate([values, np.full(pad, values[-1], dtype=np.float64)])
    tail = np.repeat(values[..., -1:], pad, axis=-1)
    return np.concatenate([values, tail], axis=-1)


def _warn_if_misaligned(curves: dict[str, np.ndarray], reference: int) -> None:
    for name, values in curves.items():
        length = int(values.shape[-1] if values.ndim > 1 else values.shape[0])
        if abs(length - reference) > 2:
            log.warning(
                "%s has %d frames against %d STFT frames; the ends were aligned.",
                name,
                length,
                reference,
            )


def _clean(values: np.ndarray) -> np.ndarray:
    return np.nan_to_num(np.asarray(values, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
