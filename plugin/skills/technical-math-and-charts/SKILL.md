---
name: technical-math-and-charts
description: >-
  Anti-pitfall field guide and creative visual toolkit for rendering mathematical
  formulas, data charts, and custom technical animations in Remotion explainer and
  course videos. Separates 3 minimal engineering invariants (frame determinism,
  offline assets, factual grounding) from flexible creative recipes (native MathML
  derivations, formula-to-Chinese TTS phrasing, deterministic SVG charts, camera
  pan/zoom for complex proofs, and GPU-friendly glow effects). Load when authoring
  or reviewing shots involving LaTeX equations, benchmarks, charts, or bespoke
  technical hero visuals.
---

# Technical Math & Charts — Anti-Pitfall Guide & Creative Visual Toolkit

This skill is **not** a rigid style straitjacket. Its job is to protect **stability, consistency, and render speed** with only **3 hard engineering invariants**, while giving you a high-leverage **visual toolkit** for both the 80% template shots (`formula-derivation`, `data-chart`, `architecture-flow`, `timeline-sequence`) and the 20% unconstrained `custom` hero animations.

---

## 1. The Only 3 Hard Engineering Invariants (Never Break These)

Everything else in this guide is a flexible default or recipe you may freely adapt for creative impact. Only these 3 rules are non-negotiable—breaking them causes flicker, missing glyphs, or misinformation in multi-worker parallel rendering:

1. **Frame-Level Determinism**: Every visual state and animation MUST be a pure function of `useCurrentFrame()` / `spring()` / `interpolate()`. Never use CSS `transition`, CSS `@keyframes`, `requestAnimationFrame`, or Chart.js/ECharts built-in animations (multi-worker rendering seeks frames out of order and will flicker or freeze).
2. **Offline Asset Determinism**: Never depend on runtime external CDN stylesheets or webfonts (e.g., remote KaTeX CSS/`.woff2`) inside headless Chromium—cold-start workers will race font loading and emit tofu boxes or layout shifts. Use built-in Chromium native MathML (`latexToMathML`) or bundled local assets.
3. **Factual Data Grounding**: Never invent benchmark curves, latency numbers, or theorem steps. Every chart value and equation must trace back to Stage 1 `verified_knowledge.json` (cited via `sourceBadge`).

---

## 2. Anti-Pitfall Field Notes (Real Production Gotchas)

| Domain | Pitfall | Proven Fix |
| :--- | :--- | :--- |
| **SVG Chart Clipping** | Right-most or left-most data value labels (e.g., `102 fps`) get sliced by the reveal `<clipPath>` edge. | Keep `padR >= 88` and extend `<clipPath>` rect by `>= 48px` on left and `>= 120px` total width beyond `plotW`. |
| **Chart Y-Axis Collision** | Top data labels or `annotations` callout pills collide with the top border or reference line. | Compute `yMax` over `max(allSeries, referenceLine) * 1.18` rounded to clean "nice" ticks; clamp callout `y >= 12`. |
| **TTS Reading Raw LaTeX** | Sending `\frac{QK^T}{\sqrt{d_k}}` to TTS produces gibberish or slurred symbols. | Keep visual `latex` 100% rigorous, and write natural spoken Chinese in `segments[].ttsText` (e.g., `"Q 乘以 K 的转置，再除以根号下 d k"`). |
| **Slow Chromium Rasterization** | SVG `<filter>` (`feGaussianBlur`, `feDropShadow`) or full-screen `backdrop-filter: blur()` drops render speed 5–10x. | Simulate glowing data nodes with two concentric `<circle>` elements (outer `r=9` at `25%` opacity + inner `r=5` solid)—zero GPU stall. |
| **Per-Frame Re-Parsing** | Calling `latexToMathML()` or computing scales on every frame wastes CPU across 81,000 frames. | Wrap LaTeX-to-MathML conversion and static geometry calculations in `React.useMemo`. |
| **Color Drift Across Shots** | "Baseline" is blue in Shot 04 and green in Shot 12, confusing viewers. | Lock entity-to-color mapping across the whole video (e.g., Baseline `#64748B`, Proposed `#10B981`, SLA `#F59E0B`) and verify legibility on the chosen theme (`dark-tech` / `light-paper` / `chalkboard`). |

---

## 3. Creative Visual Toolkit (Recipes for Both Templates & Custom Hero Shots)

### A. Formula Authoring (`formula-derivation` & Custom Proofs)
- **Default Sweet Spot**: 3–4 progressive steps per shot + right-side `variables` legend card (`symbol` + `meaning` + matching accent color) so viewers never have to remember what $d_k$ or $\alpha_{i,j}$ means.
- **Breaking the 4-Step Ceiling (Custom Camera Pan/Zoom)**: For long derivations (5–8 steps) or large matrix factorizations, render the full proof on a tall virtual canvas inside a `custom` shot and smoothly drive `transform: translateY(...) scale(...)` via `spring()` anchored to `beatFrames`—just like a 3Blue1Brown camera pan!
- **Formula-to-Spoken Chinese Cheat Sheet** (put in `ttsText`, keep `text` / `latex` verbatim):
  - `q_i \cdot k_j^T` → `"q i 和 k j 转置的点积"`
  - `\sqrt{d_k}` → `"根号下 d k"`
  - `\sum_{m=1}^{n}` → `"对 m 从一到 n 求和"`
  - `O(N \log N)` → `"大 O N log N"`
  - `\nabla_\theta \mathcal{L}` → `"损失函数 L 对参数西塔的梯度"`

### B. Chart Selection & Custom Data Storytelling (`data-chart` & Beyond)
- **Quick Selection Guide**:
  - Scaling / latency / convergence trends → `data-chart` (`chartType: "line"` or `"area"`) + `referenceLine` (e.g., `1x Realtime (30 fps)` or SLA cap) + `annotations` on key inflection points.
  - Before/after or multi-version comparisons → `data-chart` (`chartType: "bar"`).
  - Headline single-number impact → `metric-dashboard`.
- **High-Density Series (>24 Points)**: For static template shots, downsample long time series (e.g., LTTB or bucketed averages) to ~12–24 crisp points so labels stay legible. For `custom` shots showing raw telemetry/loss curves (100+ points), drop per-point text labels, draw a smooth `<path>`, and animate a moving scrubber dot + live numeric readout!
- **Interactive-Feeling Hero Animations (20% `custom` Budget)**:
  - **Exact Curve Motion**: Always evaluate the exact parametric Bezier `getCubicBezierPoint(p0, p1, p2, p3, t)` from `src/utils/geometry.ts` so moving packets never drift off connector lines.
  - **Spatial Metaphors**: Prefer visual intuition over walls of text—grid warping for linear transformations, filling/evicting blocks for KV Cache / ring buffers, or split-screen side-by-side race timelines for serial vs. concurrent execution.

---

## 4. Fast Visual Self-Check (Before Stage 3 Sign-Off)

When `media-qa-reviewer` or `remotion-engineer` inspects Look-Dev stills (`out/qa_stills/*.png`):
1. **No clipped labels**: Check left/right chart edges, top annotations, and MathML tall fractions inside `y: 96..904`.
2. **Readable contrast**: Verify text, gridlines, and math symbols pop cleanly against the active theme (`dark-tech` / `light-paper` / `chalkboard`).
3. **Spoken-vs-Visual sync**: Confirm every formula beat has a matching natural Chinese `ttsText` and no raw LaTeX leaks into narration.
