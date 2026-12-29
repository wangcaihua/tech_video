# 环境搭建与快速上手

本指南介绍如何完成本地环境初始化、将插件接入 Antigravity，以及运行常见的音频/视频生产流水线。

---

## 1. 完整依赖清单

| 层级 | 依赖项 | 版本要求 | 用途 |
| :--- | :--- | :--- | :--- |
| 系统 CLI | `uv` | latest | 通过 `plugin/pyproject.toml` + `plugin/uv.lock` 统一管理 Python 环境 |
| 系统 CLI | `node` + `npm` | Node `>= 18`（推荐 20/22 LTS） | Remotion CLI、打包器、常驻渲染 Worker、TypeScript |
| 系统 CLI | `ffmpeg` + `ffprobe` | latest | 零漂移 H.264/AAC 封装与帧数/音画同步校验 |
| 系统字体 | CJK 无衬线/衬线字体 | macOS 内置 `PingFang SC`；Linux 需 `fonts-noto-cjk` | 避免中文字幕/幻灯片出现豆腐块（`□□□`） |
| Python 运行时 | Python（由 `uv` 管理） | `>= 3.11, < 3.14`（默认 `3.12`） | 运行门禁、TTS 母带、并发管线与 MCP 服务 |
| Python 依赖 | `edge-tts`, `miniaudio`, `numpy`, `scipy`, `soundfile`, `mcp` | 由 `plugin/pyproject.toml` + `plugin/uv.lock` 统一锁定 | TTS 合成、DSP 母带、Style Studio MCP |
| Remotion 核心 | `remotion`, `@remotion/cli`, `@remotion/renderer`, `react`, `typescript` | Remotion `4.0.242` | 1080p 视频合成与渲染 |
| 浏览器内核 | Chrome Headless Shell | 由 `remotion browser ensure` 管理 | Remotion 无头渲染引擎 |

---

## 2. 一键环境检查与安装

项目根目录自带 `.agents/skills/remotion-env-setup`，提供纯标准库实现的一键诊断与安装脚本：

```bash
# 1. 仅诊断当前机器依赖状态（无副作用）
python3 .agents/skills/remotion-env-setup/scripts/setup_remotion_env.py --check-only

# 2. 自动安装缺失系统工具（uv / node / ffmpeg / CJK 字体）并预热 Python 依赖缓存
python3 .agents/skills/remotion-env-setup/scripts/setup_remotion_env.py --install

# 3. 一步到位：同时初始化一个可立即渲染的 Remotion 项目并下载 Headless Chromium
python3 .agents/skills/remotion-env-setup/scripts/setup_remotion_env.py --install --project-dir ./my-video
```

### 网络加速（中国大陆 / 代理环境）

如果拉取 Python wheel 或 npm 包较慢，可先配置镜像源：

```bash
export UV_DEFAULT_INDEX="https://pypi.tuna.tsinghua.edu.cn/simple"
npm config set registry https://registry.npmmirror.com
```

---

## 3. 本地接入 Antigravity 插件

在开发或试用本仓库时，推荐将 `plugin/` 目录软链到 Antigravity 的插件目录（先备份原有目录，如有）：

```bash
ln -s "$(pwd)/plugin" ~/.gemini/config/plugins/tech-video-studio
```

挂载成功后，你可以在 Antigravity 中直接对话触发：
- `"基于当前代码库，用 4 阶段流水线制作一个 10 分钟的技术原理讲解视频"`
- `"使用 /swarm 并行角色协作制作一门 45 分钟课程视频"`
- `"对已有 Edge TTS 配音进行广播级响度均衡与零截断修复"`

---

## 4. CLI 生产路径速查

以下三条路径共享同一套核心脚本（位于 `plugin/skills/tech-video-production/scripts/`）：

```bash
PLUGIN_ROOT="$(pwd)/plugin"
SKILL="$PLUGIN_ROOT/skills/tech-video-production"

# 初始化新视频项目 & 环境自检
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/stage_gate.py" init --project-dir ./my-course --theme dark-tech --install
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/stage_gate.py" doctor --project-dir ./my-course
```

### Route A：纯音频配音合成与母带质检
```bash
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/voiceover_master.py" build \
  --manifest src/data/storyboard.json \
  --audio-dir public/audio \
  --master-wav public/audio/shots/master.wav \
  --output src/data/timeline.json \
  --remotion-ts src/data/timeline.ts \
  --run-audit
```

### Route B：纯视频分镜头 GPU 并行渲染（已有 `timeline.json` 与 `WAV`）
```bash
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/video_pipeline.py" render-shots \
  --project-dir . \
  --composition ShotRenderer \
  --timeline src/data/timeline.json \
  --audio-dir public/audio \
  --output out/course.mp4 \
  --report out/render_report.json
```

### Route C：端到端并发音视频全流程（推荐）
```bash
uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$SKILL/scripts/video_pipeline.py" concurrent \
  --project-dir . \
  --manifest src/data/storyboard.json \
  --chapter-sfx chime \
  --target-lufs -14.0 \
  --audio-dir public/audio \
  --output out/course.mp4 \
  --report out/concurrent_report.json
```

### 可选云端 TTS 配置
默认使用免密钥的 **Edge TTS**；如需切换商业 TTS，只需设置对应环境变量：
- OpenAI / CosyVoice 兼容接口：`TTS_API_BASE`、`TTS_API_KEY`
- Azure Speech：`AZURE_SPEECH_KEY`、`AZURE_SPEECH_REGION`
