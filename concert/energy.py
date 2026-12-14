"""Energy curve and the two followers a live frame loop can share.

Numpy only. Building, breakdown, and drop flags come next; they will read
these same curves through ``EMA.update`` one frame at a time.
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np


class EnergyCurves:
    """How hard each moment feels, plus two followers of that curve.

    ``energy`` mixes loudness, punch, and brightness.
    ``fast`` hugs about the last half-second (the hits).
    ``slow`` follows about the last eight seconds (the section's tide).
    A drop, later, is the moment ``fast`` jumps well above ``slow``.
    """

    def __init__(self, energy: np.ndarray, fast: np.ndarray, slow: np.ndarray) -> None:
        self.energy = energy
        self.fast = fast
        self.slow = slow


class EMA:
    """Exponential moving average with a memory of a few seconds.

    Musically this is a loudness follower. A short memory tracks hits and
    stabs. A long memory tracks the tide of the section. The first frame
    sets the follower to the current level, so the opening of a song is
    not marked as a rise just because the average was born at zero.

    The live analyzer can keep one instance and call ``update`` per frame.
    """

    def __init__(self, alpha: float) -> None:
        if not 0.0 <= alpha <= 1.0:
            raise ValueError(f"EMA alpha must be between 0 and 1, got {alpha}")
        self.alpha = float(alpha)
        self.value: float | None = None

    def update(self, sample: float) -> float:
        """Fold one new frame into the average and return the new level."""

        sample = float(sample)
        if self.value is None:
            self.value = sample
            return sample
        self.value = self.alpha * sample + (1.0 - self.alpha) * self.value
        return self.value

    def reset(self) -> None:
        """Forget the running level. The next update starts fresh."""

        self.value = None


def ema_alpha(frame_rate: float, seconds: float) -> float:
    """Smoothing weight for a follower whose memory is about ``seconds`` long.

    ``alpha = 1 - exp(-1 / (frame_rate * seconds))``. At the analysis rate,
    half a second is a quick follower and eight seconds is a slow one.
    """

    if frame_rate <= 0:
        raise ValueError("frame_rate must be positive")
    if seconds <= 0:
        return 1.0
    return float(1.0 - np.exp(-1.0 / (frame_rate * seconds)))


def run_ema(samples: np.ndarray, seconds: float, frame_rate: float) -> np.ndarray:
    """Run ``EMA`` across an offline buffer, one frame at a time."""

    follower = EMA(ema_alpha(frame_rate, seconds))
    out = np.empty(samples.shape[0], dtype=np.float64)
    for index, sample in enumerate(samples):
        out[index] = follower.update(float(sample))
    return out


def energy_curves(
    rms: np.ndarray,
    onset: np.ndarray,
    centroid: np.ndarray,
    frame_rate: float,
    weights: Mapping[str, float],
    ema_seconds: Mapping[str, float],
) -> EnergyCurves:
    """Build the energy curve and its fast and slow followers.

    Each input is already normalized to 0–1 inside the song.
    Energy is loudness plus punch plus brightness:

        energy = w_rms * rms + w_onset * onset + w_centroid * centroid

    ``fast`` and ``slow`` are exponential averages of that curve. Their
    windows come from ``ema_seconds`` (defaults: 0.5 s and 8 s).
    """

    rms = np.asarray(rms, dtype=np.float64)
    onset = np.asarray(onset, dtype=np.float64)
    centroid = np.asarray(centroid, dtype=np.float64)
    if rms.ndim != 1 or onset.ndim != 1 or centroid.ndim != 1:
        raise ValueError("energy inputs must be one-dimensional")
    if rms.shape != onset.shape or rms.shape != centroid.shape:
        raise ValueError(
            "rms, onset, and centroid must be the same length "
            f"(got {rms.shape[0]}, {onset.shape[0]}, {centroid.shape[0]})"
        )
    if rms.size == 0:
        empty = np.zeros(0, dtype=np.float64)
        return EnergyCurves(empty, empty.copy(), empty.copy())

    try:
        w_rms = float(weights["rms"])
        w_onset = float(weights["onset"])
        w_centroid = float(weights["centroid"])
        fast_s = float(ema_seconds["fast"])
        slow_s = float(ema_seconds["slow"])
    except KeyError as exc:
        raise KeyError(f"energy config is missing {exc}") from exc

    energy = w_rms * rms + w_onset * onset + w_centroid * centroid
    fast = run_ema(energy, fast_s, frame_rate)
    slow = run_ema(energy, slow_s, frame_rate)
    return EnergyCurves(energy=energy, fast=fast, slow=slow)
