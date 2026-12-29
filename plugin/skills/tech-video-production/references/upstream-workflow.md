# Upstream Authoring, Strict Stage Contracts & 80/20 Visual Workflow

Read this reference when producing a new explainer or 45-minute course video from raw source materials (codebases, design docs, PDFs, or outlines). Every stage enforces three non-negotiable engineering rules:

1. **Strict Machine-Checked Deliverable Contract**: Every stage emits a versioned artifact validated by [stage_gate.py](../scripts/stage_gate.py) (`exit 1` blocks downstream handoff).
2. **Maximum Parallelism**: Independent chapters, modules, custom hero scenes, keyframe stills, and QA reviews always fan out in parallel across subagents or worker pools.
3. **Independent Verification**: The agent that authors a stage NEVER self-approves it; a separate read-only reviewer/verifier audits the artifact before proceeding.
4. **3 Human-in-the-Loop (HITL) Approval Checkpoints** *(default interactive mode; bypassed only if the user explicitly asks for unattended / `/goal` execution)*:
   - **Checkpoint 1 (End of Stage 1 — Scope & Outline)**: Emit a concise 1-page Markdown outline (`01_outline_for_approval.md`) summarizing chapters, target duration, and verified claims. Pause for human approval before Stage 2.
   - **Checkpoint 2 (End of Stage 2 — Script & Visual Plan Lock)**: Emit a readable Markdown table (`02_storyboard_for_approval.md`) showing each shot's template (`9 templates` vs `custom`), full spoken narration, **per-segment A/V sync mode & `focus` target (`linked` / `overview` / `narration-only`, directly mirroring `gate_stage2.json`'s `avSyncSummary.avSyncMap`)**, and pronunciation dictionary. Pause to lock script before Stage 3/TTS.
   - **Checkpoint 3 (End of Stage 3 — Look-Dev Stills & Voice Preview)**: Present 1080p keyframe PNGs (1 per used template + all `custom` hero shots) alongside a 15-second `shot-01` TTS preview (`2.5s` to generate). Pause for visual/voice sign-off *before* launching Stage 4 full render.
   - **Final Review (End of Stage 4)**: Human spot-checks final MP4; any localized fix triggers an O(1) `~25s` single-shot incremental rebuild via `video_pipeline.py concurrent`.

---

## Stage 1: Source Grounding → `verified_knowledge.json`

- **Parallel Execution**: Spawn `N` read-only `tech-researcher` subagents (1 per codebase module / document chapter) in parallel, then synthesize into `verified_knowledge.json`.
- **Independent Verification**: Spawn an independent `fact-verifier` subagent to verify every claim's `sourcePath`, `lineRange`/`quote`, and flip `verified: true` only when confirmed against source.
- **Deliverable Format (`verified_knowledge.json`)**:
```json
{
  "schemaVersion": "1.0",
  "topic": "Course or Explainer Title",
  "targetDurationMin": 45,
  "modules": [
    {
      "id": "mod-01",
      "title": "Architecture Overview",
      "summary": "Core mechanism summary",
      "verifiedBy": "Independent Source-Code Verifier",
      "evidence": [
        {
          "claim": "Router dispatches EngineKindRouterAgent to native Go loop",
          "sourcePath": "acme-router/internal/application/messagerouting/router.go",
          "lineRange": "L202-L208",
          "verified": true
        }
      ]
    }
  ]
}
```
- **Code Gate**:
```bash
uv run --project <plugin-root> --no-dev --frozen python <skill-dir>/scripts/stage_gate.py knowledge \
  --input out/verified_knowledge.json \
  --repo-root /path/to/repo \
  --output out/gate_stage1.json
```

---

## Stage 2: Curriculum & Storyboard Authoring → `storyboard.json`

- **Parallel Execution**: For 45-minute courses (6–10 chapters, ~85 shots), spawn parallel `Scriptwriter` subagents (1 per chapter writing `chapters/chXX.json`), then merge into `src/data/storyboard.json`.
- **Audience Engagement & Pacing (导演与认知设计)**:
  - **首镜 30 秒黄金钩子**：开场首镜标记 `narrativeRole: "hook"`（可选枚举：`hook | problem | mechanism | demo | payoff | recap | transition`）。
  - **三段式模块结构**：模块遵循“痛点/反直觉 → 原理 → 代码/案例”递进。
  - **每 3–5 分钟模式中断（Pattern Interrupt）**：避免连续 `>= 3` 个非 `custom` 镜头使用相同 `template`，并定期切换高视觉变化模板（`comparison-split`、`metric-dashboard`、`data-chart`、`formula-derivation`、`summary-takeaways`、`custom`）。
- **Stage 2B：总编剧统稿（Head Writer Consolidation / Continuity Pass）**：
  - 在多章并行写稿合并为 `src/data/storyboard.json` **之后**、运行 Gate 2 **之前**，必须执行总编剧统稿：
    1. 校验全局术语表（`glossary`），消除跨章非标准别名混用；
    2. 跨章查重（消除重复 `shot.title` 与重复概念铺垫）；
    3. 统合全片叙事弧光（Story Arc）、章节衔接与讲者口吻一致性，完成后设置 `"continuityReviewed": true`。
- **Independent Verification**: Spawn an independent `Script Reviewer` subagent to audit pedagogical flow, spoken naturalness, engagement pacing, Stage 2B continuity, information density (15–30 CJK chars per segment), and domain pronunciation traps.
- **Deliverable Format (`storyboard.json` + Visual Template Binding + Visual Continuity)**:
  Extends [manifest-schema.md](./manifest-schema.md) by requiring each shot to declare `template` and `templateProps`, and optionally `narrativeRole`, `continuityGroup`, `camera` (`fromScale`/`toScale`/`fromX`/`toX`/`fromY`/`toY`/`easing`), and `transitionIn`/`transitionOut`:
```json
{
  "id": "shot-02",
  "index": 2,
  "chapterId": "ch1",
  "title": "Dual-Path Routing",
  "narrativeRole": "mechanism",
  "continuityGroup": "arch-canvas-1",
  "transitionIn": "fade",
  "transitionOut": "cut",
  "camera": { "fromScale": 1.0, "toScale": 1.06, "easing": "smooth" },
  "sourceBadge": "messagerouting/router.go:L202",
  "template": "code-walkthrough",
  "templateProps": {
    "filename": "messagerouting/router.go",
    "codeLines": ["func (r *Router) publisherForRuntimeKind(...) {", "..."],
    "highlightRanges": [[1, 3], [4, 7]]
  },
  "segments": [
    { "text": "当飞书消息进入系统，路由器会按引擎类型分流。", "visualBeat": "Highlight Router diamond" }
  ]
}
```
- **Sync-First Scriptwriting（先定联动再写台词）**：
  - 写每句 `segments[].text` 前，必须先确定该句属于 **`linked`**（显式下标/节点 ID/数组）、**`overview`**（`"all"`）还是 **`narration-only`**（`"none"`）并填入 `focus`；
  - `architecture-flow` 与 `timeline-sequence` 只要 `len(segments) >= 2`，**无论句数是否碰巧等于节点/步骤数，必须显式声明 `focus`**（否则 Gate 2 直接报 `av_sync_missing_explicit_focus` 阻断）；
  - `code-walkthrough`（有 `highlightRanges` 时）与 `data-chart`（有 `categories` 时）与其他 6 个分步模板一并纳入 A/V Sync 强校验，并在 `gate_stage2.json` 的 `avSyncSummary.avSyncMap` 输出逐镜逐句联动映射；
  - Checkpoint 2 交付的 `02_storyboard_for_approval.md` 表格必须展示每句的联动模式与目标（直接对应 `avSyncMap`）。
- **Code Gate** (checks schema, FK integrity, subtitle `<= 50` units overflow guard, `templateProps` completeness, custom-shot ratio `<= 25%`, 8-template A/V Sync `focus` & `avSyncMap` verification, Stage 2B `glossary`/`continuityReviewed`/duplicate-title checks, engagement `pacingSummary`, and Mandarin polyphone watchlist pre-scan):
```bash
uv run --project <plugin-root> --no-dev --frozen python <skill-dir>/scripts/stage_gate.py storyboard \
  --input src/data/storyboard.json \
  --require-templates \
  --output out/gate_stage2.json
```

---

## Stage 3: 80/20 Template-Driven Visual Scene Engineering → Remotion Project

Hand-coding 85 bespoke TSX files for a 45-minute course is slow, inconsistent, and error-prone. Split visual engineering into two tiers:

### Tier 1 (~75–85% of Shots): Zero-Code Reusable Template Engine (`TemplateRegistry`)
Implement 9 layout-verified, 1080p-safe React/SVG/MathML templates once and drive them purely from `shot.templateProps` + `shot.beatFrames`:

| `template` ID | Required `templateProps` | Best For |
| :--- | :--- | :--- |
| `title-hero` | `headline`, `subtitle` | Opening hook, chapter dividers |
| `architecture-flow` | `nodes`, `edges` | System topology, multi-row & feedback-loop animated Bezier data packets |
| `code-walkthrough` | `filename`, `codeLines` | Syntax-highlighted source code spotlight & auto-scrolling long snippets |
| `comparison-split` | `leftTitle`, `rightTitle`, `rows` | Before/after, Path A vs Path B, trade-off tables |
| `timeline-sequence` | `actors`, `steps` | Vertical swimlane lifelines & animated directional RPC/protocol arrows |
| `metric-dashboard` | `metrics` | Big-number KPI cards & capacity highlights |
| `summary-takeaways` | `points` | Chapter recaps, checklists, key takeaways |
| `formula-derivation` | `steps` (`+ variables`) | Step-by-step LaTeX/MathML equation derivations with symbol legend |
| `data-chart` | `chartType`, `categories`, `series` | Animated SVG `line` / `bar` / `area` charts with reference lines & inflection annotations |

### Tier 2 (~15–25% of Shots): Parallel Custom Hero Scenes (`template: "custom"`)
Reserve bespoke TSX components strictly for signature hero animations (e.g., complex multi-stage state machines). Shard them across parallel `Remotion Engineer` subagents (2–4 shots per engineer) writing into `src/scenes/custom/ShotXX.tsx` and registering in `CUSTOM_SHOT_COMPONENTS`.

### Stage 3 Code Gate & Independent Visual QA
0. **Bootstrap New Projects Instantly**: Copy `assets/remotion-starter/` into your project directory (`npm install`) to get `remotion.config.ts`, `ShellHUD.tsx`, all 9 templates in `TemplateRegistry.tsx`, exact Bezier math (`src/utils/geometry.ts`), visual continuity camera/transitions (`src/utils/continuity.ts`), and `ShotRenderer` out of the box.
1. **Zero-TTS Look-Dev Code Gate + Parallel Keyframe Capture** (no `timeline.json` or TTS needed yet):
```bash
uv run --project <plugin-root> --no-dev --frozen python <skill-dir>/scripts/stage_gate.py visual \
  --project-dir . \
  --storyboard src/data/storyboard.json \
  --capture-stills-dir out/qa_stills \
  --still-sample-step 3 \
  --output out/gate_stage3.json
```
   Verifies `remotion.config.ts` Metal/VideoToolbox config, `tsc --noEmit` (0 errors), `ShotRenderer` composition, every `"template": "custom"` shot is registered (preventing blank black screens), and captures 1080p keyframe PNGs in parallel using mock `ShotRenderer` props.
2. **Parallel Independent Visual QA**: Spawn 2–4 read-only `media-qa-reviewer` subagents splitting `out/qa_stills/*.png` via `read_file` (`ImageOptions`) to verify zero text overlap, zero subtitle clipping, and exact particle-on-curve alignment *before* committing to full video render.
3. **Cross-Session State**: Persist stage & HITL checkpoint approvals via `stage_gate.py state --file out/pipeline_state.json --step <step> --status APPROVED`.

---

## Stage 4: Concurrent A/V Production & Independent Ear QA

1. Run `video_pipeline.py concurrent` (see [video-pipeline.md](./video-pipeline.md)) — overlaps Webpack bundle + shot-by-shot TTS/DSP + 6x GPU render pool + zero-drift `master_audio.wav` mux + automated 5-gate acoustic & `ffprobe` A/V sync gates, and automatically exports `course.srt` soft subtitles, `course.chapters.txt`, and embedded `FFMETADATA1` MP4 chapters (plus optional `--chapter-gap` and `--bgm`).
2. Spawn 2–4 parallel read-only `media-qa-reviewer` subagents to spot-listen to generated chapters (`read_file` `AudioOptions`) for Chinese polyphones; add any flagged phrase to `--pronunciation-dict` and re-run `concurrent` (`O(1)` incremental rebuild of only affected shots in `~25 s`).
