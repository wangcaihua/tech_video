---
name: remotion-env-setup
description: >-
  One-shot cross-platform environment setup, dependency pre-warming, and preflight
  verification for Remotion + Tech Video Studio video production (macOS, Linux, Windows).
  Installs and verifies uv, Python 3.11-3.13 + audio/DSP/MCP wheels (edge-tts, miniaudio,
  numpy, scipy, soundfile, mcp), Node.js >= 18 + npm, ffmpeg/ffprobe, CJK fonts (Linux),
  Remotion 4.x npm packages, and Remotion Headless Chromium browser. Use whenever setting up
  a new machine, fixing missing Remotion/ffmpeg/uv/Node dependencies, or preparing a project
  for Remotion video rendering across Antigravity, Codex, Trae, or WorkBuddy.
---

# Remotion Video Production — One-Shot Environment Setup

Use this skill to install, pre-warm, and verify **all** dependencies required to produce videos with **Remotion 4.x** and **Tech Video Studio** in one command. It works across **macOS (Apple Silicon & Intel), Linux, and Windows**, and is host-agnostic (**Antigravity, Codex CLI, Trae, WorkBuddy, Claude Code**).

## Complete Dependency Inventory

| Layer | Dependency | Version / Spec | Purpose |
| :--- | :--- | :--- | :--- |
| **System CLI** | `uv` | latest | Zero-venv Python runner (PEP 723 inline dependencies) |
| **System CLI** | `node` + `npm` | Node `>= 18` (20/22 LTS recommended) | Remotion CLI, bundler, persistent Chromium worker, TypeScript |
| **System CLI** | `ffmpeg` + `ffprobe` | latest | Zero-drift H.264/AAC muxing, frame/A-V sync verification |
| **System Fonts** | CJK Sans/Serif | macOS built-in (`PingFang SC`); Linux `fonts-noto-cjk` | Prevents tofu boxes (`□□□`) in Chinese subtitles/slides |
| **Python Runtime** | Python (via `uv`) | `>= 3.11, < 3.14` (default `3.12`) | Runs `stage_gate.py`, `voiceover_master.py`, `video_pipeline.py`, MCP server |
| **Python Audio/DSP** | `edge-tts`, `miniaudio`, `numpy`, `scipy`, `soundfile` | `edge-tts>=7,<8`, `miniaudio>=1.60,<2`, `numpy>=2,<3`, `scipy>=1.14,<2`, `soundfile>=0.12.1,<1` | TTS synthesis, in-process C decoding, EBU R128 LUFS leveling, BGM ducking |
| **Python MCP** | `mcp` | `>= 1.8.0, < 2` | Style Studio MCP Server (optional if using browser `stage_gate.py studio`) |
| **Python UT Runner** | `pytest` (via `uv`) | latest | Runs the full Python unit & E2E test suite (`plugin/tests/*.py`) |
| **Remotion Core** | `remotion`, `@remotion/cli`, `@remotion/renderer`, `react`, `react-dom`, `typescript` | Remotion `4.0.242`, React `18.3.1`, TS `^5.7.2` | 1080p video composition, bundling, GPU/CPU rendering |
| **Agent Skills** | `remotion-dev/skills` (`npx -y skills add remotion-dev/skills -g -y`) | Official 14 Remotion skills (`remotion-best-practices`, `remotion-markup`, `remotion-render`, etc.) | Teaches coding agents idiomatic Remotion React/animation/render best practices (installed globally by default) |
| **Browser Runtime** | Chrome Headless Shell | Managed by `remotion browser ensure` | Headless Chromium engine used by Remotion renderer |
| **Optional Cloud TTS** | Env vars | Edge TTS needs no key; OpenAI/CosyVoice: `TTS_API_BASE` + `TTS_API_KEY`; Azure: `AZURE_SPEECH_KEY` + `AZURE_SPEECH_REGION` | Only required when switching off default Edge TTS |

## Workflow

1. **Locate this skill's script** relative to this `SKILL.md` (`scripts/setup_remotion_env.py`). Do **not** hardcode `~/.gemini/...` paths.
2. **Preflight Check Only (non-destructive)** — inspect what is already installed vs missing:
   ```bash
   python3 <this-skill-dir>/scripts/setup_remotion_env.py --check-only
   ```
   Or check together with an existing/target Remotion project:
   ```bash
   python3 <this-skill-dir>/scripts/setup_remotion_env.py --check-only --project-dir ./my-video
   ```
3. **One-Shot Install + Pre-Warm + Verify**:
   - **Global toolchains + Python wheels only** (no project folder yet):
     ```bash
     python3 <this-skill-dir>/scripts/setup_remotion_env.py --install
     ```
   - **Full one-shot setup including a ready-to-render Remotion project + Headless Chromium**:
     ```bash
     python3 <this-skill-dir>/scripts/setup_remotion_env.py --install --project-dir ./my-video
     ```
     This automatically:
     1. Installs missing `uv`, `node`/`npm`, `ffmpeg`/`ffprobe` (via Homebrew on macOS, `apt`/`dnf` on Linux, `winget` on Windows).
     2. Installs CJK fonts on Linux if `fc-list :lang=zh` returns empty.
     3. Pre-warms `uv`'s Python 3.12 + `edge-tts`/`miniaudio`/`numpy`/`scipy`/`soundfile`/`mcp`/`pytest` cache so both production scripts and UT runs start in < 1s.
     4. Installs official **`remotion-dev/skills`** globally (`npx -y skills add remotion-dev/skills -g -y`) into `~/.agents/skills/` by default (14 Remotion skills including `remotion-best-practices`, `remotion-markup`, `remotion-render`), keeping project git repositories clean. Pass `--local-skills` to install into workspace `.agents/skills/` instead.
     5. Copies `remotion-starter` into `--project-dir` (if `package.json` does not exist yet), runs `npm install`, and runs `remotion browser ensure` to pre-download Chrome Headless Shell.
     6. Runs final verification (`tsc --noEmit`, binary health checks, and prints a structured readiness table).

4. **Run Unit & Integration Tests (Optional Verification)** — once `uv` + `node` + `remotion-starter` are ready:
   ```bash
   # Python UT & E2E suite (runs directly via uv with pinned mcp<2)
   uv run --python 3.12 --with pytest --with 'edge-tts>=7,<8' --with 'miniaudio>=1.60,<2' --with 'numpy>=2,<3' --with 'scipy>=1.14,<2' --with 'soundfile>=0.12.1,<1' --with 'mcp>=1.8.0,<2' pytest plugin/tests/ -q

   # Node.js / Remotion UT suite
   node --test plugin/tests/*.mjs
   ```

## Common Flags

| Flag | Description |
| :--- | :--- |
| `--check-only` | Diagnose environment without installing anything (exits `0` if ready, `1` if missing items). |
| `--install` | Automatically install missing system tools, warm Python caches, install npm deps, and download Chromium. |
| `--project-dir <DIR>` | Remotion project directory to initialize (if empty) and install `node_modules` + Chromium into. |
| `--workspace-dir <DIR>` | Workspace root where `.agents/skills/` lives (defaults to current working directory). |
| `--starter-dir <DIR>` | Optional override path to `remotion-starter` template (auto-discovered inside `tech-video-studio` plugin). |
| `--skip-python-warmup` | Skip `uv` Python wheel pre-warming (useful if doing Node/Remotion-only rendering). |
| `--skip-browser` | Skip `remotion browser ensure` Chromium pre-download. |
| `--skip-mcp` | Skip pre-warming the `mcp` package (useful on CLI-only hosts like Codex). |
| `--skip-skills` | Skip installing official `remotion-dev/skills`. |
| `--global-skills` | Install `remotion-dev/skills` globally (`-g`) into `~/.agents/skills/` (**default**). |
| `--local-skills` | Install `remotion-dev/skills` into workspace `.agents/skills/` instead of `~/.agents/skills/`. |
| `--report <PATH>` | Write machine-readable JSON diagnostic report to `<PATH>`. |

## Troubleshooting

- **macOS `node` fails with `dyld: Library not loaded` or `Symbol not found` (`simdjson` / `simdutf`)**: Homebrew's latest `node` formula occasionally breaks ABI against local shared libs. The setup script detects broken `node` binaries via `node --version`, disables Homebrew interactive `[y/n]` prompts (`HOMEBREW_ASK`) and auto-update, and automatically falls back to installing and linking LTS **`node@22`**.
- **China mainland / corporate proxy slow downloads**:
  - `uv`: `export UV_DEFAULT_INDEX="https://pypi.tuna.tsinghua.edu.cn/simple"`
  - `npm`: `npm config set registry https://registry.npmmirror.com`
  - Remotion Chromium download: ensure `HTTPS_PROXY` is set if Google storage is throttled.
- **Linux headless Chromium missing shared libs**: If Chromium fails to launch on minimal Ubuntu/Debian containers, install system GUI libs:
  `sudo apt-get install -y libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2t64`
