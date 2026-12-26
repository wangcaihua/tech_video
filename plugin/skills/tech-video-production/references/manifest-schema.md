# Input Manifest & Output Timeline Schema

`scripts/voiceover_master.py build` accepts a JSON manifest describing voice settings, optional chapters, and an ordered list of shots (or sections).

## 1. Input Manifest JSON (`--manifest`)

```json
{
  "title": "Tech Video Title",
  "fps": 30,
  "width": 1920,
  "height": 1080,
  "voice": "zh-CN-YunxiNeural",
  "rate": "+4%",
  "pronunciationDict": {
    "my-service": "My Service",
    "某多音词": "同音纠偏词"
  },
  "continuityReviewed": true,
  "glossary": {
    "大模型接口": "LLM Gateway",
    "Agent Runtime": ["运行时容器", "代理运行时"]
  },
  "chapters": [
    {
      "id": "ch1",
      "index": 1,
      "title": "Chapter 1 Title",
      "color": "#3B82F6"
    }
  ],
  "shots": [
    {
      "id": "shot-01",
      "index": 1,
      "chapterId": "ch1",
      "title": "Shot 01 Title",
      "narrativeRole": "hook",
      "continuityGroup": "arch-canvas-1",
      "transitionIn": "fade",
      "transitionOut": "cut",
      "camera": {
        "fromScale": 1.0,
        "toScale": 1.08,
        "fromX": 0,
        "toX": -40,
        "fromY": 0,
        "toY": 0,
        "easing": "smooth"
      },
      "sourceBadge": "module/file.go",
      "segments": [
        "第一句屏幕字幕原文（同时作为 TTS 输入，自动套用发音词典）。",
        {
          "text": "第二句屏幕显示原文：hibot-engine 调用链",
          "ttsText": "第二句可选显式覆盖给 TTS 朗读的文本",
          "visualBeat": "Beat 1: optional animation note",
          "focus": ["gateway", "worker"],
          "emphasis": "key",
          "pauseAfterSec": 0.9,
          "rate": "-4%"
        }
      ],
      "visualBeats": [
        "Beat 0: optional array fallback when segments are plain strings",
        "Beat 1: optional array fallback"
      ],
      "codeOrPromptSnippet": "// Optional extra metadata preserved verbatim in timeline output"
    }
  ]
}
```

### Supported Field Defaults & Passthrough
- `fps`: defaults to `30`
- `width` / `height`: defaults to `1920` / `1080`
- `voice`: defaults to `"zh-CN-YunxiNeural"`
- `rate`: defaults to `"+0%"`
- `chapters`: optional; if omitted, a single default chapter spanning all shots is emitted.
- `glossary` / `continuityReviewed`: optional Stage 2B Head Writer Continuity fields validated by `stage_gate.py storyboard`.
- Shot visual continuity & pacing fields (`narrativeRole`, `continuityGroup`, `transitionIn`, `transitionOut`, `camera`): optional, preserved verbatim in `timeline.json` and consumed by `ShotRenderer` (`src/utils/continuity.ts`).
- Segment expressive prosody fields (`emphasis`: `"normal" | "key" | "aside"`, `pauseAfterSec`: `[0.0, 3.0]`, `rate`: e.g. `"-6%"`): optional, backward-compatible with plain string segments.
- Segment A/V sync focus field (`focus`: `'all' | 'none' | number | string | Array<number | string>`):
  - Binds each spoken segment directly to the visual elements that should be revealed and highlighted during that beat (eliminating implicit 1:1 index drift and premature `beat + 1` spoilers).
  - `'none'`: intro/setup beat with no element highlighted yet; `'all'`: overview/recap beat displaying all elements equally; `number`: 0-based item index (`steps[i]`, `rows[i]`, `metrics[i]`, `points[i]`, `highlightRanges[i]`, `categories[i]`); `string`: node `id` in `architecture-flow`; `Array<number | string>`: highlight multiple elements simultaneously.
  - Enforced by `stage_gate.py storyboard`: when `len(segments) != len(items)` on step-by-step/interactive templates (`architecture-flow`, `timeline-sequence`, `comparison-split`, `metric-dashboard`, `summary-takeaways`, `formula-derivation`), explicit `focus` is **mandatory**; invalid indices or unknown node IDs fail the gate.
  - Preserved verbatim through `voiceover_master.py build`, `video_pipeline.py concurrent`, and `stage_gate.py visual` mock props into `timeline.json`.
- Extra fields on each shot object (such as `sourceBadge`, `codeOrPromptSnippet`, `props`, etc.) are **preserved verbatim** in `timeline.json` and `timeline.ts` so Remotion components can consume custom scene data without loss.

---

## 2. Output Timeline JSON (`--output`) & Remotion TS (`--remotion-ts`)

`build` writes the frame-accurate timeline to `--output` (and optionally exports `export const TIMELINE: MasterTimeline = ...` to `--remotion-ts`):

- `totalFrames`: exact sum of all `shot.durationInFrames`
- `totalDurationSec`: `round(totalFrames / fps, 3)`
- `audioSummary`: cross-segment min/max/spread active speech RMS (dBFS), max intra-segment half swing (dB), and peak range (dBFS)
- `chapters[]`: enriched with `startFrame`, `durationInFrames`, `endFrame`
- `shots[]`: enriched with:
  - `audioFile`: relative path inside `--audio-dir`'s parent `public/` root if applicable (or `"audio/shots/<id>.wav"` via `--audio-url-prefix`)
  - `startFrame`, `durationInFrames`, `durationSec`
  - `beatFrames`: `[seg_0.startFrame, seg_1.startFrame, ...]` (local frame offsets within the shot)
  - `segments[]`: `{ index, startSec, endSec, durationSec, startFrame, endFrame, text, ttsText, visualBeat, focus?, emphasis?, targetRmsOffsetDb, pauseAfterSec?, activeRmsDb, peakDb, halfSwingDb }`
