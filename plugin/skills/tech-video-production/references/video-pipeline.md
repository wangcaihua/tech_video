# Video GPU Rendering & 45-Minute Course Pipeline Reference

Read this reference when accelerating Remotion renders on Apple Silicon GPU, decoupling scenes for shot-level parallel rendering, or running the true concurrent audio+video course pipeline via [video_pipeline.py](../scripts/video_pipeline.py).

## Why Single-Process Rendering Fails at 45-Minute Scale (81,000 Frames)

1. **CPU Rasterization Default (`0.8 fps` -> ~6 hours for 10 min)**: Without `--gl=angle`, headless Chromium falls back to CPU SwiftShader for CSS blur/glow/SVG filters.
2. **Single-Process Saturation Ceiling (`~33 fps`, only ~27% of M3 Pro)**: Even with `--concurrency=12`, one Remotion process shares 1 Chromium GPU process + 1 CDP screenshot pipe + 1 FFmpeg stdin pipe.
3. **No Crash Resume & OOM Risk**: Keeping Chromium open for 80,000+ frames risks memory leaks; crashing at minute 38 loses all progress, and fixing 1 typo forces a full re-render.
4. **Cumulative AAC Drift on Naive Concat**: Concatenating 90 separate AAC-encoded MP4s accumulates `~21.3 ms × 90 ≈ 1.9 s` of A/V lip-sync drift by Minute 45.

## Recommended `remotion.config.ts` (Apple Silicon Metal + VideoToolbox)

Place this in the Remotion project root so every single-shot and full render uses hardware acceleration by default:

```ts
import os from 'node:os';
import {Config} from '@remotion/cli/config';

const isAppleSilicon = process.platform === 'darwin' && process.arch === 'arm64';

if (process.platform === 'darwin') {
  Config.setChromiumOpenGlRenderer('angle'); // macOS Metal GPU rasterization
}
Config.setCodec('h264');
Config.setHardwareAcceleration(isAppleSilicon ? 'required' : 'if-possible'); // VideoToolbox
Config.setVideoBitrate('6M');
Config.setVideoImageFormat('jpeg'); // Avoid CPU PNG frame serialization bottleneck
Config.setJpegQuality(92);
Config.setConcurrency(Math.min(10, Math.max(2, os.cpus().length - 2)));
Config.setOverwriteOutput(true);
```

## Two Video Production Modes (`scripts/video_pipeline.py`)

Both modes automatically size the worker pool (`6x c=2` on 12-core Apple Silicon -> **`~98–103 fps`**, 3.3x real-time), render `--muted` video-only per-shot MP4s into a content-addressed cache with atomic writes + auto-retries, concatenate lossless per-shot WAVs into one sample-exact `master_audio.wav`, mux in ONE pass (`-c:v copy -c:a aac -b:a 192k -movflags +faststart`), and enforce `ffprobe` frame-count + `A/V drift <= 100 ms` gates (`0.0 ms` measured).

### Mode 1: `concurrent` — True Concurrent Audio + Video Pipeline (Fastest & Best for 45-Min Courses)
- At `t = 0.0 s`, launches **Webpack Bundle** and **Shot-by-Shot Audio Producer** (`voiceover_master.py`) simultaneously.
- The millisecond Shot 01's audio finishes (`t ≈ 2.4 s`), **6 GPU Consumer Workers** begin rendering Shot 01 while TTS produces Shots 02..N in the background—hiding 100% of TTS latency (`~52 s` saved on 10 min; `~3.3 min` saved on 45 min).
- Requires a single-shot Remotion composition (default `ShotRenderer`) that accepts `inputProps` (`{ shot, chapter, streamContext, width, height }`) with `calculateMetadata` returning `durationInFrames: props.shot.durationInFrames`.
- **Cache Independence Bonus**: Because `ShotRenderer` displays per-shot time / chapter progress (rather than global `totalFrames`), editing Shot 70 in a 45-min course **never invalidates Shots 01–69** (`~25–30 s` incremental rebuild).

```bash
uv run --project <plugin-root> --no-dev --frozen python <skill-dir>/scripts/video_pipeline.py concurrent \
  --project-dir . \
  --manifest src/data/storyboard.json \
  --pronunciation-dict project-dict.json \
  --audio-dir public/audio \
  --cache-dir out/.stream_cache \
  --output out/course.mp4 \
  --timeline-out src/data/timeline.json \
  --report out/concurrent_report.json
```

### Mode 2: `render-shots` — Video-Only Shot-Level Parallel Render (Works on Any Existing Remotion Composition)
- Requires zero changes to existing Remotion React code: renders `--frames=<start>-<end> --muted` for each shot in `timeline.json`.
- Supports `--force-shots shot-10` (or `all`) and `--skip-bundle` for fast incremental shot fixes.

```bash
uv run --project <plugin-root> --no-dev --frozen python <skill-dir>/scripts/video_pipeline.py render-shots \
  --project-dir . \
  --composition CourseExplainer \
  --timeline src/data/timeline.json \
  --audio-dir public/audio \
  --master-wav public/audio/shots/master.wav \
  --cache-dir out/.render_cache \
  --output out/course.mp4 \
  --report out/render_report.json
```

## Measured M3 Pro (12C CPU / 18C GPU / 36 GB RAM) Benchmarks

| Pipeline | 10-Min Video (17,492 frames) | 45-Min Course (81,000 frames, projected) | A/V Drift |
| :--- | ---: | ---: | :---: |
| Default Remotion (CPU SwiftShader) | `~6 hours` (`0.8 fps`) | `~28 hours` | — |
| Single-process GPU (`remotion.config.ts`) | `8m 50s` (`33.0 fps`) | `~39 min` | — |
| `render-shots` (Serial Audio + 6x GPU) | `3m 57s` (`73.8 fps`) | `~16.8 min` | `0.0 ms` |
| **`concurrent` (A/V Overlap + 6x GPU)** | **`2m 58s` (`98.1 fps`)** | **`~13.5 min`** | **`0.0 ms`** |
| Single-shot edit incremental rebuild | **`23 s`** | **`~30 s`** | **`0.0 ms`** |
