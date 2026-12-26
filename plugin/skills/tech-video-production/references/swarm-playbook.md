# Swarm Multi-Agent Collaboration Playbook (`/swarm`)

Use this playbook **only when the user explicitly starts a `/swarm` session** to produce a 10–45 minute explainer or course video with peer-to-peer agent communication on the shared board. Outside `/swarm`, use standard `invoke_subagent` with the 7 custom agents in `tech-video-studio`.

## 1. Swarm Roster & Workspace Isolation

| Swarm Worker Name | Role Mapping | `workspace` | Owns | Talks Directly To (`@mention`) |
| :--- | :--- | :--- | :--- | :--- |
| `coordinator` (you) | `video-producer` | `inherit` | Stage transitions, running `stage_gate.py` & `video_pipeline.py concurrent`, merging `share` workspaces, final delivery | All workers |
| `researcher-1..N` | `tech-researcher` | `inherit` (read-only) | Parallel module/chapter deep-dives | `@verifier` (handoff drafts & fix line numbers) |
| `verifier` | `fact-verifier` | `inherit` (read-only) | Ground-truth verification of `verified_knowledge.json` | `@researcher-k` (reject/fix), `@coordinator` (PASS) |
| `writer-1..M` | `tech-scriptwriter` | `share` (parallel edits) | Parallel chapter JSONs (`chapters/chXX.json`) + `templateProps` | `@reviewer` (review), `@coordinator` (merge) |
| `reviewer` | `script-reviewer` | `inherit` (read-only) | Script pacing, subtitle safety, polyphone trap audit | `@writer-k` (revisions), `@coordinator` (PASS) |
| `engineer-1..K` | `remotion-engineer` | `share` (parallel edits) | 9 reusable templates + sharded `custom` hero shots (20%) | `@qa-1..2` (visual fixes), `@coordinator` (merge) |
| `qa-1..2` | `media-qa-reviewer` | `inherit` (read-only) | Parallel 1080p keyframe PNG visual QA + ear-by-ear WAV/MP4 audio QA | `@engineer-k` (visual defects), `@coordinator` (audio polyphone patches) |

## 2. Peer-to-Peer Communication Flow (Minimal Coordinator Bottleneck)

```mermaid
flowchart LR
    R["@researcher-1..N"] -- "Module drafts" --> V["@verifier"]
    V -- "Line fixes" --> R
    V -- "PASS" --> C["@coordinator<br/>(stage_gate.py + video_pipeline.py)"]

    C -- "Gate 1 Pass" --> W["@writer-1..M"]
    W -- "Chapter scripts" --> SR["@reviewer"]
    SR -- "Revisions" --> W
    SR -- "PASS" --> C

    C -- "Gate 2 Pass" --> E["@engineer-1..K<br/>(workspace: share)"]
    E -- "Ready for stills" --> C
    C -- "Gate 3 stills PNG" --> QA["@qa-1..2"]
    QA -- "Visual defect shot-XX" --> E
    QA -- "Visual PASS" --> C

    C -- "video_pipeline.py concurrent" --> QA
    QA -- "Polyphone dict patch" --> C
```

## 3. Recommended Stage-by-Stage Execution in `/swarm`

1. **Wave 1 (Stage 1 Research)**: Spawn `researcher` with `tasks: ["mod-01: ...", "mod-02: ...", ...]` and single `verifier` (`workspace: "inherit"`). Once `@verifier` posts PASS, Coordinator runs `stage_gate.py knowledge`, then retires Wave 1 workers.
2. **Wave 2 (Stage 2 Storyboard + Stage 2B Head Writer Consolidation)**: Spawn `writer` with `tasks: ["ch1", "ch2", ...]` (`workspace: "share"`) and `reviewer` (`workspace: "inherit"`). Once `@reviewer` posts PASS on individual chapters, Coordinator merges chapter JSONs into `storyboard.json` and runs **Stage 2B：总编剧统稿（Head Writer Consolidation）** with `@reviewer` (auditing global `glossary`, duplicate `shot.title`, story arc & tone consistency, setting `continuityReviewed: true`), then runs `stage_gate.py storyboard --require-templates` and retires Wave 2 workers.
3. **Wave 3 (Stage 3 Visuals)**: Spawn `engineer` with `tasks: ["templates + custom shots A", "custom shots B"]` (`workspace: "share"`) and `qa` (`n: 2`, `workspace: "inherit"`). Coordinator merges engineer workspaces, runs `stage_gate.py visual --capture-stills-dir out/qa_stills`, and lets `@qa-1..2` and `@engineer-1..K` resolve any visual defect directly on the board until PASS.
4. **Wave 4 (Stage 4 Concurrent Render & Ear QA)**: Coordinator runs `video_pipeline.py concurrent` (Bundle + TTS/DSP + 6x GPU overlap + 5 acoustic gates + `ffprobe` gate), then pings `@qa-1..2` to split chapters for ear-by-ear polyphone listening. Any flagged phrase goes into `--pronunciation-dict` for a `~25 s` O(1) incremental rebuild.
