# 开发指南与测试规范

本指南面向希望修改、扩展或贡献 **Tech Video Studio** 插件的开发者。

---

## 1. 模块修改指引

| 改动目标 | 对应路径 | 注意事项 |
| :--- | :--- | :--- |
| 调整 Agent 角色分工或工作流 | `plugin/agents/*.md` | 保持生产与只读验收分离；注意与 `test_doc_consistency.py` 术语约束一致 |
| 修改环境一键安装脚本 | `.agents/skills/remotion-env-setup/scripts/setup_remotion_env.py` | 保持纯 Python 标准库零第三方依赖，兼容 macOS / Linux / Windows |
| 修改门禁校验或脚手架 | `plugin/skills/tech-video-production/scripts/stage_gate.py` 与 `tvs_gate/` | 同步补充 `plugin/tests/test_stage_gate.py` 单测 |
| 修改 TTS / DSP 音频母带 | `plugin/skills/tech-video-production/scripts/voiceover_master.py` | `video_pipeline.py` 直接复用该模块，切勿复制粘贴 DSP 逻辑 |
| 修改并发渲染与 Worker 池 | `plugin/skills/tech-video-production/scripts/video_pipeline.py` 与 `render_worker.mjs` | 同步验证 `test_video_pipeline.py` 与 `test_render_worker.mjs` |
| 新增或调整 Remotion 模板 | `plugin/skills/tech-video-production/assets/remotion-starter/src/` | 遵守三大视觉工程不变量，并确保 `TemplateRegistry.tsx` 与 `test_remotion_components.mjs` 同步 |
| 扩展 Style Studio 维度或预设 | `plugin/schema/style_dimensions.json`、`plugin/mcp/` | 同步校验 `test_style_studio_server.py`、`test_style_studio_ui.mjs` 与 `test_downstream_style_contract.py` |

---

## 2. 运行测试套件

项目包含完整的 Python（`pytest`）和 Node.js（`node:test`）测试，位于 `plugin/tests/`：

```bash
# 运行全部 Python 测试（门禁、音频母带、并发管线、MCP 服务、环境脚本、文档一致性）
uv run --python 3.12 --with pytest --with 'edge-tts>=7,<8' --with 'miniaudio>=1.60,<2' --with 'numpy>=2,<3' --with 'scipy>=1.14,<2' --with 'soundfile>=0.12.1,<1' --with 'mcp>=1.8.0,<2' pytest plugin/tests/

# 运行全部 Node.js / Remotion 测试（需先在 remotion-starter 安装依赖）
(cd plugin/skills/tech-video-production/assets/remotion-starter && npm install)
node --test plugin/tests/*.mjs
```

### 核心测试文件说明
- `test_doc_consistency.py`：**文档一致性守卫**，自动扫描 `plugin/agents/` 与 `plugin/skills/` 下的 Markdown，防止模板数量（9）、风格维度（13-dimension）、主题数（6 themes）或锁文件路径出现文档漂移。
- `test_remotion_env_setup.py`：测试环境诊断、损坏 `node` 检测与 `remotion-starter` 自动发现。
- `test_stage_gate.py` / `test_pipeline_common.py` / `test_pipeline_e2e.py`：测试四阶段门禁、状态持久化和端到端流水线编排。
- `test_voiceover_master.py` / `test_video_pipeline.py`：测试 TTS 合成/重试、声学 5 重门禁、BGM 闪避与并发渲染调度。
- `test_style_studio_server.py` / `test_style_studio_ui.mjs` / `test_downstream_style_contract.py`：测试 Style Studio MCP 服务、前端交互及样式契约向下游的透传。
- `test_remotion_core.mjs` / `test_remotion_components.mjs` / `test_render_worker.mjs`：测试 LaTeX-to-MathML、贝塞尔几何、图表缩放、模板渲染与常驻 Worker 协议。

---

## 3. 提交与发版检查清单

在提交 PR 或推送到 GitHub 前，建议按以下清单自查：

1. **JSON 清单合法**：确认 `plugin/plugin.json` 和 `plugin/mcp_config.json` 语法无误；发版时同步更新 `plugin/plugin.json` 中的 `version`。
2. **脚本可执行权限**：确认 `plugin/bin/style-studio-mcp` 与 `.agents/skills/remotion-env-setup/scripts/setup_remotion_env.py` 保留 `+x` 权限。
3. **测试全绿**：Python 与 Node.js 测试套件全部通过，且无新增文档一致性告警。
4. **工作区干净**：确认未将临时渲染产物（`*.mp4`、`*.wav`、`out/`）、`node_modules/` 或 `__pycache__/` 提交到版本库。
