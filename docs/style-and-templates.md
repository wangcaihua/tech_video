# 视觉系统：9 大模板、13 维 Style Studio 与公式图表规范

为了兼顾**45 分钟长视频的工程稳定性**与**关键镜头的视觉表现力**，Tech Video Studio 采用 **80/20 视觉策略**：约 80% 的信息型镜头复用经过 1080p 安全区验证的标准化模板，将工程精力集中在约 20% 的定制 `custom` Hero 动画上。

---

## 1. 内置 9 大 1080p 可复用模板

模板注册表位于 `plugin/skills/tech-video-production/assets/remotion-starter/src/templates/TemplateRegistry.tsx`，全部通过 `storyboard.json` 中的 `template` 与 `templateProps` 数据驱动：

| 模板 ID | 适用场景 | 核心视觉元素 |
| :--- | :--- | :--- |
| `title-hero` | 开场片头、章节过渡页 | 主副标题、核心标签与开场动效 |
| `architecture-flow` | 系统架构图、数据流/调用链 | 节点拓扑、精确三次贝塞尔连线与数据包流动 |
| `code-walkthrough` | 源码精讲、配置拆解 | 语法高亮代码块、逐段聚焦高亮与注释解说 |
| `comparison-split` | 方案对比、改造前后对照 | 左右分栏对比视图与差异标注 |
| `timeline-sequence` | 演进历程、请求时序、阶段步骤 | 线性时间轴/步进节点与节拍高亮 |
| `metric-dashboard` | 性能指标大屏、核心收益展示 | 醒目大数字卡片、增幅徽章与对比项 |
| `summary-takeaways` | 章节小结、课程核心要点复盘 | 结构化要点清单与重点归纳 |
| `formula-derivation` | 数学公式推导、算法原理 | 离线原生 MathML 渲染、分步推导与右侧变量图例 |
| `data-chart` | 基准测试曲线、延迟/吞吐柱状图 | 确定性 SVG 折线/面积/柱状图、参考基准线与拐点标注 |

对于需要高度定制空间隐喻的镜头（如 KV Cache 填充淘汰、并行与串行竞速时间线、超长证明的镜头平移缩放），可将 `template` 设为 `custom`，在 `src/scenes/custom/` 中自由实现。

---

## 2. 13 维 Style Studio（可视化风格工作台）

插件内置独立的 **Style Studio MCP App**（`plugin/mcp/style_studio_server.py` + `style_studio_app.html`），在 Stage 1 审批阶段自动在侧边栏打开，支持零命令行可视化选型与自定义保存。

### 13 个可控视觉与音频维度（`plugin/schema/style_dimensions.json`）

| 维度 | 可选值 |
| :--- | :--- |
| `canvas`（画布底色） | `obsidian`, `slate-dark`, `warm-paper`, `pure-white`, `terminal-dark`, `blueprint-navy` |
| `accent`（强调色） | `electric-blue`, `chalk-cyan`, `editorial-red`, `warm-amber`, `terminal-green`, `monochrome` |
| `backdrop`（背景纹理） | `solid`, `dots`, `grid`, `spotlight` |
| `typography`（字体风格） | `geometric`, `editorial`, `mono-tech` |
| `surface`（卡片材质） | `borderless`, `glass`, `brutalist` |
| `hud`（外框信息层） | `clean`, `minimal`, `full` |
| `subtitle`（字幕样式） | `cinema`, `pill`, `broadcast`, `none` |
| `density`（信息密度） | `airy`, `balanced`, `compact` |
| `diagramLine`（连线风格） | `bezier-glow`, `ortho-solid`, `minimal-thin` |
| `chartStyle`（图表形态） | `curved-area`, `sharp-bar`, `tufte-minimal` |
| `chartPalette`（图表色板） | `categorical`, `sequential`, `diverging` |
| `motion`（动效节奏） | `snappy`, `cinematic`, `restrained` |
| `audioMood`（音频氛围） | `pure-voice`, `bgm-duck`, `bgm-duck-sfx` |

### 12 套开箱即用预设
`3b1b-theater`、`linear-dark`、`economist-paper`、`apple-keynote`、`swiss-magazine`、`cyber-kernel`、`anthropic-warm`、`fireship-fast`、`stripe-docs`、`blueprint-cad`、`minimal-mono`、`bloomberg-data`。

---

## 3. 数学公式与图表：三大工程不变量

详见 `plugin/skills/technical-math-and-charts/SKILL.md`。无论使用内置模板还是自定义 `custom` 镜头，以下 3 条底线不可突破：

1. **帧级确定性（Frame-Level Determinism）**：所有动画状态必须是 `useCurrentFrame()` / `spring()` / `interpolate()` 的纯函数；禁止使用 CSS `transition`、`@keyframes`、`requestAnimationFrame` 或第三方图表库的内置过渡动画（多进程随机跳帧渲染会导致闪烁或画面定格）。
2. **离线资产确定性（Offline Asset Determinism）**：禁止依赖运行时外网 CDN 字体或样式表（如在线 KaTeX CSS/woff2）；数学公式统一通过 Chromium 原生 MathML（`latexToMathML`）离线渲染。
3. **事实数据溯源（Factual Data Grounding）**：禁止编造基准测试曲线或延迟数值，所有图表数据和公式推导必须回溯至 Stage 1 的 `verified_knowledge.json`。

### 字幕与口播分离原则
- 屏幕上的数学公式与代码标识保持 100% 学术/源码原样；
- 面向 TTS 的 `segments[].ttsText` 必须转换为自然中文口语（例如 `\sqrt{d_k}` 写作 `"根号下 d k"`），多音字与专有名词通过 `pronunciation-dict.json` 覆写读音，不影响字幕原文显示。
