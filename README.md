# Project Concert — offline analysis (Phase 1)

One audio file goes in. One JSON file comes out, describing the song for the VR tree: how the energy moves, which world it belongs to, and which moments should fire a visual. This package is the offline pass used to tune those detectors. Live audio, OSC, and Unreal are later phases.

**This build is the first milestone.** `analyze.py` writes frame curves for energy (plus a fast and a slow follower) and for bass, mids, and highs, then saves a PNG of those curves. Tempo, key, world, flags, and sound-effect events are in the JSON as empty fields. They arrive in later milestones.

## Install

Python 3.11 or newer. From this directory:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

WAV and FLAC decode through `soundfile`. MP3 and M4A need FFmpeg on `PATH`.

Optional, not required for this milestone:

```powershell
pip install -e ".[stems]"      # Demucs source separation
pip install -e ".[structure]"  # allin1 beats and sections
```

If `allin1` will not install against the current PyTorch, try the `all-in-one-infer` fork. The analyzer runs with neither extra installed.

## Run

```powershell
python analyze.py path\to\song.mp3
python analyze.py path\to\song.mp3 --out out --answer dancing
python analyze.py path\to\folder
python tools\plot.py out\song.json --show
```

To use the curves in Unreal, export a Curve Table CSV with `python tools\export_unreal.py out\song.json` (or `--all`) and follow [docs/unreal.md](docs/unreal.md).

`--answer` is `friend`, `memory`, `dancing`, `heartbreak`, `someone_i_love`, or `no_one`. It is stored on the summary. World scoring, which uses it, is not in this build.

`--stems` and `--structure` are accepted. Stem separation and beat tracking are not wired up yet, so those flags log a warning and the run continues on the mix with empty structure lists.

Features are cached in `.cache/` by a hash of the file bytes and the feature settings. Pass `--no-cache` to recompute.

## Offline

The analyzer and viewer need no internet once installed: no models are downloaded and the viewer page loads nothing from outside sites. The viewer analyzes new songs with `.venv\Scripts\python.exe` even when it was started with another Python. To check, with the network still on:

```powershell
python tools\offline_check.py "uploads\some song.mp3"
```

It analyzes the song and starts a second viewer with every non-local connection blocked, and prints `PASS` if nothing tried to reach the internet. The optional `stems` extra (Demucs) downloads its model on first use, so run it once online before going offline if you install it.

## What to check

Open the PNG next to the JSON (or pass `--show` to `tools/plot.py`).

- **Energy** should rise when the song gets louder, busier, or brighter, and fall in a quiet section. **Fast** hugs the hits (about half a second). **Slow** is the tide of the section (about eight seconds).
- **Bass, mids, and highs** should light up in the parts of the song where those ranges actually play. Each curve is stretched to 0–1 inside that song, so the picture shows shape, not the file's absolute gain.
- The log line reports energy, brightness, bass ratio, and onsets per second. Tempo, mode, and world stay null until later milestones.
- A hand label at `labels/<song_stem>.yaml` is drawn as dashed markers, if the file exists. The score report that compares those labels to detections comes with the evaluation milestone.

```yaml
world: groovy
events:
  - {type: drop, t: 59.9}
  - {type: sfx, name: airhorn, t: 61.0}
```

Drop effect samples in `sfx_library/` (one wav per name, for example `airhorn.wav`). They are not matched yet.

## Output

`out/<song>.json` follows schema version 1. Frame arrays are resampled to 30 fps and floats are rounded to 4 decimal places. `out/<song>.png` is the plot of that file.

## Live port

The live analyzer (TouchDesigner or Python, a later phase) should reuse these pieces frame by frame, not the librosa feature code:

| Piece | Where | Status |
| --- | --- | --- |
| `EMA` | `concert/energy.py` | Ready. `update(sample)` is the frame call. |
| `HoldFlag` | `concert/energy.py` | Next, with the energy flags. |
| Energy flags | `concert/energy.py` | Next. Building, breakdown, drop. |
| World scoring | `concert/worlds.py` | Later. |
| SFX rules | `concert/sfx.py` | Later. |

`energy.py` imports only numpy so it can move into the live loop as-is. Feature extraction (`io.py`, `features.py`) stays offline.

## Layout

```
analyze.py            CLI: song in, JSON and PNG out
concert/              config, audio, features, energy, export
config/               analysis, worlds, and sfx settings
tools/plot.py         redraw a JSON file
sfx_library/          effect samples (yours)
labels/               hand labels for later evaluation
```
