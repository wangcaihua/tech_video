# 系统架构与多 Agent 协同

**Tech Video Studio** 是一个面向 **10–45 分钟技术讲解视频与系统课程** 的端到端多 Agent 生产插件，将代码/文档调研、分镜脚本编写、Remotion 1080p 视觉开发、广播级 TTS 语音母带与 GPU 并发渲染整合为一条**代码门禁强制验收（Code-Gated）**的流水线。

---

## 1. 仓库分层设计

项目分为两层：

- **`.agents/skills/remotion-env-setup/`**：项目级环境构建 Skill，提供跨平台（macOS / Linux / Windows）的一键环境检查、依赖安装与缓存预热，供开发者和 Agent 在开箱阶段快速就绪。
- **`plugin/`**：可直接挂载到 Antigravity（或兼容 Agent 宿主）的完整插件包，包含：
  - `plugin.json` / `mcp_config.json`：插件清单与 Style Studio MCP 配置
  - `agents/`：7 个固定职责的专家 Agent
  - `skills/`：核心生产流水线 Skill（`tech-video-production`）与数学图表视觉工具箱 Skill（`technical-math-and-charts`）
  - `mcp/`、`bin/`、`schema/`：13 维视觉风格工作台（Style Studio MCP Server + UI）
  - `tests/`：覆盖流水线、声学母带、门禁校验、Remotion 组件与文档一致性的自动化测试

---

## 2. 7 个固定角色 Agent（生产与验收分离）

插件严格遵循 **Never Self-Approve（绝不自审）** 原则：每个生产阶段都由独立的只读验收 Agent 交叉核验，且通过确定性代码门禁后才能推进。

| 角色 | 文件 | 权限 | 核心职责 |
| :--- | :--- | :--- | :--- |
| **Video Producer** | `plugin/agents/video-producer.md` | 读写 + 执行 | 主控编排者，驱动 4 阶段流水线、执行代码门禁、组织并行 Subagent 或 `/swarm` 协作 |
| **Tech Researcher** | `plugin/agents/tech-researcher.md` | 只读 | 并行深挖代码模块、设计文档或论文，产出带文件路径与行号引用的知识草稿 |
| **Fact Verifier** | `plugin/agents/fact-verifier.md` | 只读 | Stage 1 独立事实核查员，逐条核对结论、路径、行号与代码片段，签发 `verified_knowledge.json` |
| **Tech Scriptwriter** | `plugin/agents/tech-scriptwriter.md` | 读写 + 执行 | Stage 2 分镜编剧，将知识模块转为自然中文口播、1:1 视觉节拍与 80/20 模板绑定 |
| **Script Reviewer** | `plugin/agents/script-reviewer.md` | 只读 | Stage 2 独立审稿人，审查叙事连贯性、口播自然度、字幕长度、`templateProps` 完整性与多音字风险 |
| **Remotion Engineer** | `plugin/agents/remotion-engineer.md` | 读写 + 执行 | Stage 3 视觉工程师，维护 9 大 1080p 模板、并行实现 `custom` Hero 镜头、确保 `beatFrames` 同步与 `tsc` 零报错 |
| **Media QA Reviewer** | `plugin/agents/media-qa-reviewer.md` | 只读 | Stage 3 & 4 独立音画质检员，逐帧检查 1080p 关键帧 PNG，并逐段试听 WAV/MP4 排查多音字与吞字 |

---

## 3. 四阶段硬门禁流水线与 3 个 HITL 检查点

```mermaid
flowchart TD
    S0["Stage 0: 环境预检 & 脚手架初始化<br/>stage_gate.py init / doctor"] --> S1
    S1["Stage 1: 并行技术调研 + 独立事实核查<br/>tech-researcher -> fact-verifier"] --> G1["Gate 1: stage_gate.py knowledge"]
    G1 --> H1["HITL Checkpoint 1<br/>审批大纲 + 打开 Style Studio 选择 13 维风格"]
    H1 --> S2["Stage 2: 分章并行写分镜 + Stage 2B 总编剧统稿<br/>tech-scriptwriter -> Head Writer -> script-reviewer"]
    S2 --> G2["Gate 2: stage_gate.py storyboard --require-templates"]
    G2 --> H2["HITL Checkpoint 2<br/>审批分镜脚本、模板分配与多音字词典"]
    H2 --> S3["Stage 3: 80/20 视觉实现 + Look-Dev 抽帧<br/>remotion-engineer -> media-qa-reviewer"]
    S3 --> G3["Gate 3: stage_gate.py visual --capture-stills-dir"]
    G3 --> H3["HITL Checkpoint 3<br/>Look-Dev 静帧画廊 + 15s 试听签字"]
    H3 --> S4["Stage 4: 并发音视频渲染 + 5 重声学门禁 + 0.0ms 封装<br/>video_pipeline.py concurrent -> media-qa-reviewer"]
```

### 关键设计亮点

1. **Stage 2B 总编剧统稿（Head Writer Consolidation）**：多章并行撰稿后强制进行全局统稿，统一术语表 `glossary`、消除跨章重复、对齐叙事弧光并标记 `continuityReviewed: true`。
2. **3 个默认人工审批节点（HITL）**：在大纲定调（含可视化 Style Studio 选型）、分镜锁定、全量 GPU 渲染前设置审批点，避免返工浪费算力（仅在用户明确要求无人值守模式时跳过）。
3. **进程内广播级音频母带（`voiceover_master.py`）**：
   - 支持可插拔 TTS（默认 Edge TTS，支持 OpenAI / CosyVoice / Azure），带跨平台限流锁与 4 次重试。
   - 基于 `miniaudio` + `libsndfile` + `NumPy`/`SciPy` 在进程内完成零截断静音修剪、前瞻响度均衡、BGM 侧链闪避、章节提示音与 EBU R128 `-14 LUFS` 母带处理。
   - 强制 5 重声学质检门禁（`rmsSpreadDb <= 0.8 dB`、`halfSwingDb <= 4.0 dB`、`tail60msDb <= -38 dB`、`peakDb <= -1.0 dBFS` 及语速合理性）。
4. **真并发音视频渲染与 O(1) 增量重建（`video_pipeline.py` + `render_worker.mjs`）**：
   - Remotion 打包、TTS/DSP 合成与常驻 Chromium GPU 渲染池并行推进（支持 Apple Silicon Metal + VideoToolbox 硬件加速）。
   - 基于内容哈希的分镜头缓存与断点续传：QA 发现 1–2 个镜头有问题时，只需修改局部代码或发音词典，重新执行即可在 ~25 秒内完成单镜头增量重建并零漂移封装（`avDriftMs == 0.0ms`）。
