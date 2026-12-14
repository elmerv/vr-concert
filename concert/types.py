"""Dataclasses shared across the analyzer.

These are the in-memory form of the JSON contract. Later milestones fill
in beats, flags, worlds, and sound-effect events; the fields are already
here so the file format does not have to change shape.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

SCHEMA_VERSION = 1

ANSWERS = (
    "friend",
    "memory",
    "dancing",
    "heartbreak",
    "someone_i_love",
    "no_one",
)


@dataclass
class Features:
    """Per-frame measurements for one song.

    Raw arrays keep their native units: RMS amplitude, summed STFT
    magnitude, onset strength, Hz for the spectral centroid, 0–1 spectral
    flatness, 12-bin chroma, and a log-mel spectrogram in dB.

    The ``*_n`` arrays are those curves stretched to 0–1 inside this song.
    A quiet verse and a loud chorus then share the same vertical scale, so
    the plot shows the shape of the song rather than its absolute gain.
    """

    rms: np.ndarray
    bass: np.ndarray
    mids: np.ndarray
    highs: np.ndarray
    onset: np.ndarray
    centroid: np.ndarray
    flatness: np.ndarray
    chroma: np.ndarray
    mel_db: np.ndarray
    rms_n: np.ndarray
    bass_n: np.ndarray
    mids_n: np.ndarray
    highs_n: np.ndarray
    onset_n: np.ndarray
    centroid_n: np.ndarray
    flatness_n: np.ndarray
    onset_times: np.ndarray
    frame_rate: float
    t: np.ndarray
    sr: int
    hop: int

    def __post_init__(self) -> None:
        n = int(self.t.shape[0])
        for name in (
            "rms",
            "bass",
            "mids",
            "highs",
            "onset",
            "centroid",
            "flatness",
            "rms_n",
            "bass_n",
            "mids_n",
            "highs_n",
            "onset_n",
            "centroid_n",
            "flatness_n",
        ):
            length = int(getattr(self, name).shape[0])
            if length != n:
                raise ValueError(f"{name} has {length} frames, but t has {n}")


@dataclass
class Section:
    """A named span of the song, such as an intro or a chorus."""

    start: float
    end: float
    label: str


@dataclass
class Structure:
    """Pulse and form of the song.

    ``tempo`` is beats per minute. ``beats`` and ``downbeats`` are times in
    seconds. ``sections`` is empty until a structure backend is running.
    """

    tempo: float | None = None
    beats: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float64))
    downbeats: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float64))
    sections: list[Section] = field(default_factory=list)


@dataclass
class Event:
    """Something that happens at a moment: a build, a drop, or a sound effect.

    ``strength`` is 0–1, how sure or how large the detection is.
    Sound effects also carry ``name``, ``duration``, and the ``visual``
    the installation should fire.
    """

    type: str
    t: float
    strength: float = 1.0
    name: str | None = None
    duration: float | None = None
    visual: str | None = None


@dataclass
class Summary:
    """One set of numbers that describes the whole song.

    Fields that this milestone does not compute yet stay ``None``.
    ``energy_mean`` is how much of the song sits toward its own peaks.
    ``brightness_mean`` is the same idea for spectral centroid.
    ``bass_ratio`` is the share of spectral energy that lives in the bass
    band, from the raw bands, so a quiet bass song still counts as bassy.
    ``onset_density`` is detected note or hit onsets per second.
    """

    tempo: float | None = None
    mode: str | None = None
    mode_confidence: float | None = None
    energy_mean: float | None = None
    brightness_mean: float | None = None
    beat_strength: float | None = None
    bass_ratio: float | None = None
    onset_density: float | None = None
    answer: str | None = None
    world_scores: dict[str, float] | None = None
    world: str | None = None
    secret: str | None = None


@dataclass
class Analysis:
    """Everything written to the JSON file for one song."""

    source_path: str
    duration_s: float
    sr: int
    used_stems: bool
    structure_backend: str | None
    summary: Summary
    frame_rate_hz: float
    t: np.ndarray
    energy: np.ndarray
    fast: np.ndarray
    slow: np.ndarray
    bass: np.ndarray
    mids: np.ndarray
    highs: np.ndarray
    structure: Structure = field(default_factory=Structure)
    events: list[Event] = field(default_factory=list)
    building: np.ndarray | None = None
    breakdown: np.ndarray | None = None
    drop: np.ndarray | None = None
    schema_version: int = SCHEMA_VERSION
