# Tech Video Studio

End-to-end multi-agent plugin for producing 10–45 minute technical explainer and course videos with **Remotion 4.x**, in-process Edge/Cloud TTS voiceover mastering, GPU-accelerated concurrent rendering, 13-dimension Style Studio MCP, and strict code-enforced stage gates.

## Introduction

<video src="./assets/tech-video-studio-intro.mp4" controls width="100%">
  Your browser does not support inline video playback. You can <a href="./assets/tech-video-studio-intro.mp4">watch or download the intro video here</a>.
</video>

> If your Markdown viewer does not render inline HTML `<video>`, open [assets/tech-video-studio-intro.mp4](assets/tech-video-studio-intro.mp4) directly.

## Documentation

- [系统架构与多 Agent 协同](docs/architecture.md) — 7 个角色分工、4 阶段硬门禁流水线与 3 个 HITL 审批检查点
- [环境搭建与快速上手](docs/getting-started.md) — 依赖清单、一键初始化、插件挂载与 CLI 路由速查
- [视觉系统：模板、Style Studio 与公式图表规范](docs/style-and-templates.md) — 9 大 1080p 模板、13 维风格工作台与三大工程不变量
- [开发指南与测试规范](docs/development.md) — 模块改动指引、Python/Node 测试套件与发版检查清单

## Repository Structure

```text
.
├── .agents/
│   └── skills/
│       └── remotion-env-setup/         # Auto-discovered skill for one-shot environment setup
├── assets/
│   └── tech-video-studio-intro.mp4     # Project intro demo video
├── docs/                               # Project documentation
└── plugin/
    ├── plugin.json                     # Antigravity plugin manifest
    ├── mcp_config.json                 # Style Studio MCP server configuration
    ├── agents/                         # 7 fixed-role agents (producer, researcher, verifier, scriptwriter, reviewer, remotion engineer, media QA)
    ├── bin/
    │   └── style-studio-mcp            # Executable wrapper for Style Studio MCP server
    ├── mcp/                            # Interactive 13-dimension Style Studio MCP server & UI
    ├── schema/
    │   └── style_dimensions.json       # Style dimensions schema
    ├── skills/
    │   ├── tech-video-production/      # Core 4-stage pipeline, TTS mastering, GPU rendering & Remotion starter
    │   └── technical-math-and-charts/  # MathML formulas, deterministic SVG charts & visual toolkit
    └── tests/                          # Python (pytest) and Node.js (node:test) test suites
```

## Quick Start

### 1. Environment Setup (Automated via Skill)

This repository includes the project-level [`remotion-env-setup`](.agents/skills/remotion-env-setup/SKILL.md) skill under `.agents/skills/remotion-env-setup/` — **no manual terminal commands required**.

Open this repository in **Antigravity** (or any compatible agent host such as Codex, Claude Code, Trae, or WorkBuddy) and simply ask your agent:

> "帮我检查并自动配置 Remotion 视频开发环境" *(or: "Set up the Remotion video environment for this project")*

The agent will automatically invoke `remotion-env-setup` to inspect your machine, install missing toolchains (`uv`, `node`/`npm`, `ffmpeg`/`ffprobe`, CJK fonts), pre-warm Python audio/DSP/MCP caches, download Chrome Headless Shell, and verify readiness.

### 2. Local Plugin Development (Antigravity)

To test changes live in Antigravity, symlink `plugin/` into `~/.gemini/config/plugins/tech-video-studio` (back up any existing copy first):

```bash
ln -s "$(pwd)/plugin" ~/.gemini/config/plugins/tech-video-studio
```

Or copy `plugin/` into `~/.gemini/config/plugins/tech-video-studio`.

### 3. Running Tests

```bash
# Python tests
uv run --with pytest pytest plugin/tests/

# Node.js / Remotion tests
node --test plugin/tests/*.mjs
```
