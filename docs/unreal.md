# Driving Unreal visuals from the analysis

The analyzer already measured the song. Unreal only has to play the song and read the saved curves at the current time. No live audio analysis is needed, so you do **not** need the Audio Synesthesia plugin; that is only for analyzing sound inside Unreal (an optional live version later).

Every curve runs from 0 to 1 for that song: `energy`, `fast` (hits), `slow` (the long tide), `bass`, `mids`, `highs`.

## 1. Export the curves (cmd)

```
Z:
cd \analysis
.venv\Scripts\python.exe tools\export_unreal.py out\nos_keremos_tanto_256KBPS.json
```

This writes `out\nos_keremos_tanto_256KBPS_curves.csv`. Use `--all` instead of a file name to export every song in `out\`. It keeps 15 keys per second; `--rate 30` keeps every frame.

The CSV is a Curve Table: the first row is `Name` and the times in seconds, then one row per curve.

## 2. Import into Unreal

1. In the Content Browser, click **Import** and pick the song.
   - If Unreal will not take the MP3, convert it to WAV in cmd: `ffmpeg -i song.mp3 song.wav`, and import the WAV.
   - This makes a **Sound Wave** asset.
2. Click **Import** again and pick `..._curves.csv`.
   - **Import As:** CurveTable.
   - **Interpolation:** Linear.
   - This makes a **Curve Table** asset. Double-click it to see the rows (`energy`, `bass`, and the rest).
3. Make a material for the glow:
   - Right-click, **Material**, name it `M_Glow`, and open it.
   - Add a **Scalar Parameter** named `Bass`.
   - Multiply it by a color, then by about `20`.
   - Plug the result into **Emissive Color**.
   - Save.

## 3. Build the Blueprint

1. Right-click, **Blueprint Class**, **Actor**, name it `BP_SongVisuals`, and open it.
2. In **Components**, click **Add** and add:
   - **Audio**. Set its **Sound** to your Sound Wave and untick **Auto Activate**.
   - **Point Light**.
   - **Static Mesh** (a Sphere) with material `M_Glow`.
3. In **My Blueprint**, add a variable `Song Curves` of type **Curve Table** (Object Reference). Compile, then set its default value to your Curve Table.
4. In the **Event Graph**, on **Event BeginPlay**:
   - Add **Create Dynamic Material Instance** with Target = the Static Mesh and Element Index 0.
   - Right-click its Return Value, **Promote to Variable**, and name it `Glow`.
   - Then add **Play** with Target = Audio.
5. Select the **Audio** component. In the Details panel under **Events**, click **+** next to **On Audio Playback Percent**. You get:
   - **Playback Sound Wave**: drag off it, then **Get Duration**.
   - **Playback Percent**: 0 to 1.
   - **Multiply** Percent by Duration to get the time in seconds.
6. Add **Evaluate Curve Table Row**:
   - Curve Table = `Song Curves`
   - Row Name = `energy`
   - In XY = the time
   - From its **Row Found** pin, add **Set Intensity** (Target = Point Light). Set New Intensity = Out XY × about `20`.
7. Add a second **Evaluate Curve Table Row** with Row Name = `bass` and the same time.
   - From **Row Found**, add **Set Scalar Parameter Value** (Target = `Glow`).
   - Set Parameter Name = `Bass` and Value = Out XY.
8. Compile, drag `BP_SongVisuals` into the level, and press **Play**.

Swap rows to taste: `fast` flashes on hits, `slow` suits fog or sky color, and `highs` suits sparkles. Tune the multipliers by eye.

## Changing the song

1. Analyze the new song.
2. Export it.
3. Import its Sound Wave and CSV.
4. Point the Audio component and `Song Curves` at them.

If you re-analyze the same song, export again, then right-click the Curve Table and choose **Reimport**.
