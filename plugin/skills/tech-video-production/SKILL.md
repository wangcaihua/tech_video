---
name: tech-video-production
description: >-
  End-to-end production skill for broadcast-grade TTS voiceover mastering and
  GPU-accelerated Remotion explainer/course video rendering (scalable to 45+ minute
  lectures). Combines Edge TTS synthesis with GIL-releasing in-process C/NumPy DSP
  (miniaudio + libsndfile + SciPy lookahead leveler, zero-cutoff trimming, polyphone
  dictionary, 5-gate acoustic audit) and Apple Silicon Metal GPU + VideoToolbox
  shot-level parallel rendering (true concurrent audio+video producer-consumer pipeline,
  content-addressed per-shot caching, crash resume, and 0.0ms zero-drift master audio
  muxing). Use whenever generating or mastering TTS narration, fixing clipped sentence
  endings or volume swings, accelerating Remotion video renders with GPU, or producing
  short explainers and 45-minute course videos.
---

# Explainer & Course Video Production Skill (Router)

This unified skill covers both **audio-only voiceover mastering** and **GPU-accelerated Remotion video/course rendering** on top of a single shared codebase (`scripts/video_pipeline.py` directly imports `scripts/voiceover_master.py`—zero duplicated DSP, TTS, or audit logic).

## Task Routing (Load Only What You Need)

| User Intent | Read Reference First | Primary CLI Entrypoint |
| :--- | :--- | :--- |
| **Upstream Authoring & 45-Min Course Planning** (research grounding, chapter storyboarding, 80/20 template-driven visual scenes, stage format gates & independent QA) | [references/upstream-workflow.md](./references/upstream-workflow.md) | `uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/stage_gate.py" <knowledge \| storyboard \| visual>` |
| **Audio-Only / Voiceover Mastering** (TTS synthesis, fixing clipped endings or volume swings, polyphone dict, leveling existing MP3/WAV clips, acoustic audit) | [references/audio-pipeline.md](./references/audio-pipeline.md) | `uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/voiceover_master.py" <build \| level \| audit>` |
| **Video-Only GPU Rendering** (already have `timeline.json` + `shots/*.wav`; need Apple Silicon Metal + VideoToolbox, shot-level parallel render, crash resume, incremental single-shot re-render) | [references/video-pipeline.md](./references/video-pipeline.md) | `uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/video_pipeline.py" render-shots` |
| **Swarm Multi-Agent Course Production** (user explicitly invokes `/swarm` for peer-to-peer `@mention` collaboration across researcher/verifier/writer/reviewer/engineer/QA roles) | [references/swarm-playbook.md](./references/swarm-playbook.md) + [references/upstream-workflow.md](./references/upstream-workflow.md) | `/swarm` roster + `stage_gate.py` + `video_pipeline.py concurrent` |
| **Full Explainer / 45-Min Course Production** (end-to-end from raw docs/code or `storyboard.json` to final 1080p MP4 with concurrent A/V overlap) | [references/upstream-workflow.md](./references/upstream-workflow.md) + [references/audio-pipeline.md](./references/audio-pipeline.md) + [references/video-pipeline.md](./references/video-pipeline.md) | `stage_gate.py` → `video_pipeline.py concurrent` |

## Shared Contracts & Resources

- **Manifest Schema**: [references/manifest-schema.md](./references/manifest-schema.md) — shared `storyboard.json` input format for both audio and video pipelines.
- **Pronunciation Dictionary**: [references/pronunciation-dict.json](./references/pronunciation-dict.json) — default Mandarin polyphone, word-segmentation, and technical identifier spoken overrides (keeps on-screen subtitles 100% verbatim).
- **Reusable 9-Template Starter Scaffold**: [assets/remotion-starter](./assets/remotion-starter) — copy directly into any new project (via `stage_gate.py init`) for instant 1080p-safe `ShellHUD` (6 themes + 13-dimension Style Studio), `TemplateRegistry` (9 templates including `formula-derivation` native MathML + `data-chart` animated SVG charts + exact Bezier math), `ShotRenderer` (`--props`), and Apple Silicon GPU `remotion.config.ts`.
- **Stage-Gate & Studio CLI**: [scripts/stage_gate.py](./scripts/stage_gate.py) — project bootstrap (`init`), preflight check (`doctor`), deterministic gates for Stage 1 (`knowledge`), Stage 2 (`storyboard` + `templateProps` + `<=50` units + polyphone pre-scan), Stage 3 (`visual` + `tsc` + active custom-shot registry check + single-bundle 2-frame Look-Dev stills), and cross-session `state` (`pipeline_state.json`).
- **Shared Core Engine**: [scripts/voiceover_master.py](./scripts/voiceover_master.py) — single source of truth for pluggable TTS (`edge` / `openai` / `azure`, cross-platform file lock + 4x retry), `miniaudio`+`libsndfile`+`NumPy`/`SciPy` DSP, in-process BGM sidechain ducking + chapter SFX + EBU R128 `-14 LUFS` mastering (zero `ffmpeg`), 5-gate acoustic audit (`check_segment_gates`), and sample-exact `assemble_master_wav`.
- **Video & Concurrent Orchestrator**: [scripts/video_pipeline.py](./scripts/video_pipeline.py) + [scripts/render_worker.mjs](./scripts/render_worker.mjs) — imports `voiceover_master.py` directly; provides `concurrent` (true A/V overlap + persistent Chromium worker pool + real-time progress/ETA + abort-on-bundle-failure) and `render-shots` (video-only parallel render).

## Dependencies

- **`uv`** (`uv` skill): Required to run all scripts via `uv run --project "$PLUGIN_ROOT" --no-dev --frozen python ...` (single source of truth in `plugin/pyproject.toml` + `plugin/uv.lock` on Python `>=3.11,<3.14`).
- **`ffmpeg` & `ffprobe`**: Required for video muxing (`-c:v copy -c:a aac`) and post-flight frame/A-V sync gates; optional for audio-only MP3/WAV/FLAC/OGG workflows.
- **Node.js + Remotion 4.x**: Required only for video rendering (`video_pipeline.py`).

## Quick Start

```bash
export PATH="$HOME/.local/bin:$PATH"
# Override PLUGIN_ROOT or resolve it relative to your installed plugin directory
PLUGIN_ROOT="${PLUGIN_ROOT:-$HOME/.gemini/config/plugins/tech-video-studio}"
SKILL="$PLUGIN_ROOT/skills/tech-video-production"

# Bootstrap & Preflight
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/stage_gate.py" init --project-dir ./my-course --theme dark-tech --install
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/stage_gate.py" doctor --project-dir ./my-course

# Route A: Audio-only build + zero-drift master WAV + inline 5-gate audit
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/voiceover_master.py" build \
  --manifest src/data/storyboard.json --audio-dir public/audio \
  --master-wav public/audio/shots/master.wav \
  --output src/data/timeline.json --remotion-ts src/data/timeline.ts --run-audit

# Route B: Video-only shot-level parallel GPU render (uses existing timeline.json + WAVs)
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/video_pipeline.py" render-shots \
  --project-dir . --composition ShotRenderer \
  --timeline src/data/timeline.json --audio-dir public/audio \
  --output out/course.mp4 --report out/render_report.json

# Route C: Full concurrent A/V course pipeline (Bundle + TTS/DSP + Persistent GPU Pool + Ducking/LUFS)
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/video_pipeline.py" concurrent \
  --project-dir . --manifest src/data/storyboard.json \
  --chapter-sfx chime --target-lufs -14.0 \
  --audio-dir public/audio --output out/course.mp4 --report out/concurrent_report.json
```

## Mandatory Quality Gate (Applies to All Routes)

1. **Automated Acoustic & A/V Gates**: Never ship if `passed: false` (checks `rmsSpreadDb <= 0.8 dB`, `halfSwingDb <= 4.0 dB`, `tail60msDb <= -38 dB`, `peakDb <= -1.0 dBFS`, speaking-rate sanity, exact `nb_frames == totalFrames`, and `avDriftMs <= 100 ms`).
2. **Independent Ear-by-Ear Polyphone QA**: Acoustic metrics cannot detect Chinese polyphone or word-segmentation errors (`tiáo` vs `diào`, `guǎn zi` vs `tuō guǎn | zǐ`). Always spot-listen or run read-only `research` subagents with `read_file` (`AudioOptions`) on generated audio, add any flagged phrase to `--pronunciation-dict`, and re-run (only modified shots re-synthesize & re-render in ~25s).
