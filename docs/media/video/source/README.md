# Portfolio video: sources and rendering

Builds `../procurement-market-briefs-portfolio.mp4`, its subtitles (`.en.srt`, `.en.vtt`), the
1920x1080 thumbnail and `../procurement-market-briefs-portfolio.render.json` (cue timings and the
narration source). The script, with the source of every figure, is
`../procurement-market-briefs-portfolio-script.md`.

## Files

| File | Role |
|---|---|
| `narration.json` | Script: scenes and cues. One cue is one subtitle. `caption` overrides the subtitle text (for example "11.5%" for "eleven and a half percent"). |
| `build_video.py` | Checks the spoken figures against the data, builds the timeline from the takes, draws every frame (Pillow) and encodes with ffmpeg. |
| `narration/scene_<id>.mp3` + `.json` | One ElevenLabs take per scene with its character timestamps (voice "Stephany's clone", `eleven_multilingual_v2`, speed 1.12). `voice.json` records the settings. |
| `assets/sa-monogram-1024.png` | SA monogram, rasterized and unmodified (same file as the FlowForge SLP and Olist copies; the vector originals of the C2 symbol are in `briefs/brand/`). |
| `.cache/` | Decoded audio, review stills and logs (ignored by git). |

Visual and data inputs, all already in the repository:

- The English PNG pages of editions `2026-11-21` (all six briefs) and `2026-10-29` (aerospace),
  and their `manifest.json`. The video is pinned to these editions (`EDITION`, `EARLIER` in
  `build_video.py`), so new monthly editions do not change it.
- `data/public/*.csv` and `sources_status.json`: the spoken aerospace and EV figures are
  recomputed from them.
- `.github/workflows/monthly-briefs.yml` (schedule, test step, commit) and `briefs/vintage.py`
  (partial-coverage line).
- One value is not in the repository: the "last scheduled run" line (16 Nov 2026, success,
  6 min), from the GitHub Actions run history (`gh run list`). It is the constant `RUN`.

Words in the takes drive the timing of on-screen elements: each highlight appears when its figure
is spoken.

## Requirements

- Python 3.11 or later with Pillow, numpy, pandas and imageio-ffmpeg (ffmpeg comes with
  imageio-ffmpeg). Playwright and the project's own requirements are not needed: the video reads
  the pages already committed.
- Fonts installed: IBM Plex Sans, IBM Plex Mono and Newsreader (the repository's `fonts/` folder
  has them).
- Windows, for the draft voice only (System.Speech). Recorded takes work anywhere.

## Narration with ElevenLabs

Set the key in your own shell (it is read from the environment and never written to disk), then
generate the missing takes and render in one step:

```powershell
$env:ELEVENLABS_API_KEY = [Environment]::GetEnvironmentVariable('ELEVENLABS_API_KEY','User')
python docs/media/video/source/build_video.py --elevenlabs-voice "Stephany's clone"
```

Each scene is read as one continuous take (endpoint `with-timestamps`, `mp3_44100_128`, with the
neighbouring scenes' text as context); the character timestamps place each subtitle. Options:
`--elevenlabs-model` (default `eleven_multilingual_v2`), `--stability` (0.55), `--similarity`
(0.7), `--speed` (1.12); style 0, speaker boost off. Existing takes are kept; delete
`narration/scene_<id>.mp3` and `.json` to regenerate a scene. If a scene's text in
`narration.json` changes, the build stops until its take is regenerated.

## Rendering

```powershell
python docs/media/video/source/build_video.py               # video, subtitles, thumbnail
python docs/media/video/source/build_video.py --stills      # review frames in .cache/stills
python docs/media/video/source/build_video.py --no-captions # also a version without burned-in captions
```

The build first runs `check_narration`: 16 checks that recompute every spoken figure (and the key
on-screen ones) from the manifests, the public data files and the workflow, and stop the build if
one no longer holds.

Timing follows the takes: each scene adds 0.4 s before its take and 0.45 s after it (plus `hold`
where set), with 0.4 s crossfades and 30 ms fades at every audio edge. Subtitles end before the
next one starts.

Audio clean-up: high-pass at 80 Hz, a light non-local-means denoiser that removes the voice
clone's microphone hiss in pauses, and loudness normalization to −16 LUFS (true peak −1.5 dB).
The denoiser is ffmpeg's `anlmdn` (s=0.0005, p=0.002, r=0.006, m=15) reimplemented in numpy
(`nlmeans`), because `anlmdn` in the bundled ffmpeg 9.0.2 crashes intermittently with heap
corruption on Windows.

The MP4 uses `+faststart` for web playback. The render writes `*.partial.mp4` and then replaces
the final file; close any player that has the MP4 open first.
