"""Load the YAML configs into dataclasses and check that they make sense."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# Bump when the feature equations change so old cached arrays are not reused.
FEATURE_CACHE_VERSION = 1

STEM_SOURCES = ("mix", "drums", "bass", "other", "vocals")
_FLAG_KEYS = (
    "build_slope",
    "build_min_s",
    "breakdown_level",
    "breakdown_min_s",
    "drop_jump",
    "drop_lookback_s",
    "drop_hold_s",
    "bass_jump",
    "snap_window_s",
)


class ConfigError(ValueError):
    """The YAML config is missing a value or has the wrong shape."""


def project_root() -> Path:
    """Directory that contains ``config/``, ``concert/``, and ``analyze.py``."""

    return Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class FlagConfig:
    """Thresholds for building, breakdown, and drop. Used by a later milestone."""

    build_slope: float
    build_min_s: float
    breakdown_level: float
    breakdown_min_s: float
    drop_jump: float
    drop_lookback_s: float
    drop_hold_s: float
    bass_jump: float
    snap_window_s: float


@dataclass(frozen=True)
class AnalysisConfig:
    """Frame rate, frequency bands, and energy-follower settings."""

    sr: int
    n_fft: int
    hop: int
    output_fps: float
    bands_hz: dict[str, tuple[float, float]]
    normalize_pct: tuple[float, float]
    energy_weights: dict[str, float]
    ema_seconds: dict[str, float]
    flags: FlagConfig
    n_mels: int = 64

    @property
    def frame_rate(self) -> float:
        """Analysis frames per second. The JSON is resampled to ``output_fps``."""

        return self.sr / self.hop

    def feature_hash(self) -> str:
        """Short id of every setting that changes the cached feature arrays."""

        payload = {
            "version": FEATURE_CACHE_VERSION,
            "sr": self.sr,
            "n_fft": self.n_fft,
            "hop": self.hop,
            "bands_hz": {name: list(edges) for name, edges in self.bands_hz.items()},
            "normalize_pct": list(self.normalize_pct),
            "n_mels": self.n_mels,
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha1(raw).hexdigest()[:16]


@dataclass(frozen=True)
class WorldProfile:
    """One environment's target mood, and how much each feature matters."""

    target: dict[str, float]
    weights: dict[str, float]
    answers: dict[str, float]


@dataclass(frozen=True)
class SecretConfig:
    """Rare override that can name a hidden world without winning the score."""

    enabled: bool
    chance: float
    combos: list[dict[str, object]] = field(default_factory=list)


@dataclass(frozen=True)
class WorldsConfig:
    temperature: float
    features: list[str]
    worlds: dict[str, WorldProfile]
    secret: SecretConfig


@dataclass(frozen=True)
class SfxTemplate:
    """A sample the listener should recognize, matched against the song."""

    file: str
    source: str
    threshold: float
    visual: str


@dataclass(frozen=True)
class SfxRule:
    """A generic effect (riser, impact, sweep, chant) and the visual it fires."""

    enabled: bool
    visual: str
    settings: dict[str, object]


@dataclass(frozen=True)
class SfxConfig:
    templates: dict[str, SfxTemplate]
    rules: dict[str, SfxRule]


@dataclass(frozen=True)
class ProjectConfig:
    analysis: AnalysisConfig
    worlds: WorldsConfig
    sfx: SfxConfig
    root: Path


def load_project(root: Path | None = None) -> ProjectConfig:
    root = (root or project_root()).resolve()
    config_dir = root / "config"
    return ProjectConfig(
        analysis=load_analysis(config_dir / "analysis.yaml"),
        worlds=load_worlds(config_dir / "worlds.yaml"),
        sfx=load_sfx(config_dir / "sfx_map.yaml"),
        root=root,
    )


def load_analysis(path: Path) -> AnalysisConfig:
    data = _load_yaml(path)
    bands_raw = _mapping(data, "bands_hz", path)
    bands: dict[str, tuple[float, float]] = {}
    for name in ("bass", "mids", "highs"):
        edges = bands_raw.get(name)
        if not isinstance(edges, (list, tuple)) or len(edges) != 2:
            raise ConfigError(f"{path.name} bands_hz.{name} must be [low_hz, high_hz]")
        lo, hi = float(edges[0]), float(edges[1])
        if hi <= lo:
            raise ConfigError(f"{path.name} bands_hz.{name} must rise from low to high")
        bands[name] = (lo, hi)

    pct = data.get("normalize_pct")
    if not isinstance(pct, (list, tuple)) or len(pct) != 2:
        raise ConfigError(f"{path.name} normalize_pct must be [low, high]")
    lo_pct, hi_pct = float(pct[0]), float(pct[1])
    if not 0 <= lo_pct < hi_pct <= 100:
        raise ConfigError(f"{path.name} normalize_pct must sit inside 0..100 and rise")

    weights = _floats(_mapping(data, "energy_weights", path), path, "energy_weights")
    for key in ("rms", "onset", "centroid"):
        if key not in weights:
            raise ConfigError(f"{path.name} energy_weights is missing '{key}'")

    ema = _floats(_mapping(data, "ema_seconds", path), path, "ema_seconds")
    for key in ("fast", "slow", "slope"):
        if key not in ema:
            raise ConfigError(f"{path.name} ema_seconds is missing '{key}'")
        if ema[key] <= 0:
            raise ConfigError(f"{path.name} ema_seconds.{key} must be positive")

    flags_raw = _floats(_mapping(data, "flags", path), path, "flags")
    missing = [key for key in _FLAG_KEYS if key not in flags_raw]
    if missing:
        raise ConfigError(f"{path.name} flags is missing {', '.join(missing)}")

    sr = _positive_int(data.get("sr"), path, "sr")
    n_fft = _positive_int(data.get("n_fft"), path, "n_fft")
    hop = _positive_int(data.get("hop"), path, "hop")
    if hop > n_fft:
        raise ConfigError(f"{path.name} hop must be less than or equal to n_fft")
    output_fps = data.get("output_fps")
    if not isinstance(output_fps, (int, float)) or output_fps <= 0:
        raise ConfigError(f"{path.name} output_fps must be a positive number")

    return AnalysisConfig(
        sr=sr,
        n_fft=n_fft,
        hop=hop,
        output_fps=float(output_fps),
        bands_hz=bands,
        normalize_pct=(lo_pct, hi_pct),
        energy_weights=weights,
        ema_seconds=ema,
        flags=FlagConfig(**{key: flags_raw[key] for key in _FLAG_KEYS}),
        n_mels=_positive_int(data.get("n_mels", 64), path, "n_mels"),
    )


def load_worlds(path: Path) -> WorldsConfig:
    data = _load_yaml(path)
    temperature = data.get("temperature")
    if not isinstance(temperature, (int, float)) or temperature <= 0:
        raise ConfigError(f"{path.name} temperature must be a positive number")
    features = data.get("features")
    if not isinstance(features, list) or not all(isinstance(item, str) for item in features):
        raise ConfigError(f"{path.name} features must be a list of names")

    worlds_raw = _mapping(data, "worlds", path)
    worlds: dict[str, WorldProfile] = {}
    for name, body in worlds_raw.items():
        if not isinstance(body, dict):
            raise ConfigError(f"{path.name} worlds.{name} must be a mapping")
        worlds[name] = WorldProfile(
            target=_floats(body.get("target") or {}, path, f"worlds.{name}.target"),
            weights=_floats(body.get("weights") or {}, path, f"worlds.{name}.weights"),
            answers=_floats(body.get("answers") or {}, path, f"worlds.{name}.answers"),
        )

    secret_raw = data.get("secret") or {}
    if not isinstance(secret_raw, dict):
        raise ConfigError(f"{path.name} secret must be a mapping")
    chance = float(secret_raw.get("chance", 0.0))
    if not 0.0 <= chance <= 1.0:
        raise ConfigError(f"{path.name} secret.chance must be between 0 and 1")
    combos = secret_raw.get("combos") or []
    if not isinstance(combos, list):
        raise ConfigError(f"{path.name} secret.combos must be a list")

    return WorldsConfig(
        temperature=float(temperature),
        features=list(features),
        worlds=worlds,
        secret=SecretConfig(
            enabled=bool(secret_raw.get("enabled", False)),
            chance=chance,
            combos=[dict(item) for item in combos if isinstance(item, dict)],
        ),
    )


def load_sfx(path: Path) -> SfxConfig:
    data = _load_yaml(path)
    templates: dict[str, SfxTemplate] = {}
    for name, body in _mapping(data, "templates", path).items():
        if not isinstance(body, dict):
            raise ConfigError(f"{path.name} templates.{name} must be a mapping")
        source = str(body.get("source", "other"))
        if source not in STEM_SOURCES:
            raise ConfigError(
                f"{path.name} templates.{name}.source must be one of {', '.join(STEM_SOURCES)}"
            )
        threshold = body.get("threshold", 0.6)
        if not isinstance(threshold, (int, float)):
            raise ConfigError(f"{path.name} templates.{name}.threshold must be a number")
        file_name = body.get("file")
        visual = body.get("visual")
        if not isinstance(file_name, str) or not isinstance(visual, str):
            raise ConfigError(f"{path.name} templates.{name} needs file and visual")
        templates[name] = SfxTemplate(
            file=file_name,
            source=source,
            threshold=float(threshold),
            visual=visual,
        )

    rules: dict[str, SfxRule] = {}
    reserved = {"enabled", "visual"}
    for name, body in _mapping(data, "rules", path).items():
        if not isinstance(body, dict):
            raise ConfigError(f"{path.name} rules.{name} must be a mapping")
        visual = body.get("visual")
        if not isinstance(visual, str):
            raise ConfigError(f"{path.name} rules.{name} needs a visual")
        rules[name] = SfxRule(
            enabled=bool(body.get("enabled", False)),
            visual=visual,
            settings={key: value for key, value in body.items() if key not in reserved},
        )
    return SfxConfig(templates=templates, rules=rules)


def _load_yaml(path: Path) -> dict:
    if not path.is_file():
        raise ConfigError(f"Missing config file: {path}")
    try:
        with path.open(encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Could not parse {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} should contain a mapping at the top level")
    return data


def _mapping(data: dict, key: str, path: Path) -> dict:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ConfigError(f"{path.name} is missing the '{key}' section")
    return value


def _floats(value: object, path: Path, label: str) -> dict[str, float]:
    if not isinstance(value, dict):
        raise ConfigError(f"{path.name} {label} must be a mapping")
    out: dict[str, float] = {}
    for key, item in value.items():
        if not isinstance(item, (int, float)):
            raise ConfigError(f"{path.name} {label}.{key} must be a number")
        out[str(key)] = float(item)
    return out


def _positive_int(value: object, path: Path, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) <= 0:
        raise ConfigError(f"{path.name} {label} must be a positive integer")
    if int(value) != float(value):
        raise ConfigError(f"{path.name} {label} must be a whole number")
    return int(value)
