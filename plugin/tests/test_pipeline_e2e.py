"""Module-level End-to-End (E2E) pipeline integration tests.

Exercises the real multi-module flow without mocking internal DSP, file I/O, or
FFmpeg muxing:
  storyboard.json
    -> stage_gate.py storyboard (gate validation)
    -> voiceover_master.py build (mock TTSProvider producing real WAV/MP3 + real NumPy/SciPy DSP + 5-gate audit)
    -> video_pipeline.py emit_srt_and_chapters + mux_and_verify (real ffmpeg/ffprobe)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "skills" / "tech-video-production" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pipeline_common  # noqa: E402
import stage_gate  # noqa: E402
import video_pipeline  # noqa: E402
import voiceover_master  # noqa: E402


class _SyntheticWavTTSProvider(voiceover_master.TTSProvider):
    """Deterministic offline TTS stub writing real speech-like sine-burst WAVs."""

    name = "synthetic-e2e"

    async def synthesize_to_file(self, text: str, voice: str, rate: str, out_path: Path) -> None:
        sr = voiceover_master.SR
        units = max(4.0, pipeline_common.count_spoken_units(text, minimum=4.0))
        dur_sec = max(1.2, min(4.0, units / 4.2))
        n = int(sr * dur_sec)
        t = np.arange(n, dtype=np.float32) / sr
        # Modulated speech-like envelope with brief leading/trailing silence
        env = np.maximum(0.0, np.sin(np.pi * np.linspace(0.0, 1.0, n, dtype=np.float32))) ** 0.4
        pad_head = int(0.05 * sr)
        pad_tail = int(0.12 * sr)
        env[:pad_head] = 0.0
        env[-pad_tail:] = 0.0
        sig = (0.18 * env * (np.sin(2 * np.pi * 220 * t) + 0.5 * np.sin(2 * np.pi * 440 * t))).astype(np.float32)
        sf.write(str(out_path), sig, sr, format="WAV", subtype="PCM_16")


def test_full_pipeline_e2e_storyboard_to_muxed_mp4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end test across stage_gate -> voiceover_master -> video_pipeline with real ffmpeg/ffprobe."""
    ffmpeg_bin = shutil.which("ffmpeg") or (
        "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").is_file() else None
    )
    ffprobe_bin = shutil.which("ffprobe") or (
        "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").is_file() else None
    )
    if not ffmpeg_bin or not ffprobe_bin:
        pytest.skip("ffmpeg/ffprobe not installed")

    proj = tmp_path / "demo-course"
    (proj / "src" / "data").mkdir(parents=True)
    sb_path = proj / "src" / "data" / "storyboard.json"

    storyboard = {
        "title": "E2E Pipeline Demo",
        "fps": 30,
        "voice": "zh-CN-YunxiNeural",
        "rate": "+0%",
        "theme": "dark-tech",
        "styleProfile": "3b1b-theater",
        "styleDimensions": {
            "canvas": "obsidian",
            "accent": "electric-blue",
            "backdrop": "dots",
            "typography": "geometric",
            "surface": "glass",
            "hud": "clean",
            "subtitle": "cinema",
            "density": "balanced",
            "diagramLine": "bezier-glow",
            "chartStyle": "curved-area",
            "chartPalette": "categorical",
            "motion": "snappy",
            "audioMood": "pure-voice",
        },
        "chapters": [
            {"id": "ch1", "title": "第一章 核心原理", "color": "#38bdf8"},
            {"id": "ch2", "title": "第二章 工程落地", "color": "#34d399"},
        ],
        "shots": [
            {
                "id": "s01",
                "chapterId": "ch1",
                "title": "开场导览",
                "template": "title-hero",
                "templateProps": {"headline": "端到端流水线", "subtitle": "真实音频与视频合成"},
                "segments": [
                    {"text": "欢迎来到端到端测试课程，我们先看整体架构。"},
                    {"text": "所有音频都会经过响度均衡与零截断处理。"},
                ],
            },
            {
                "id": "s02",
                "chapterId": "ch2",
                "title": "总结回顾",
                "template": "summary-takeaways",
                "templateProps": {"points": ["原子写", "零漂移"]},
                "segments": [
                    {"text": "最后我们通过硬件或软件封装输出成片。", "focus": "all"},
                ],
            },
        ],
    }
    sb_path.write_text(json.dumps(storyboard, ensure_ascii=False, indent=2), "utf-8")

    # Stage 1: stage_gate storyboard check
    gate_report_path = tmp_path / "gate_storyboard.json"
    stage_gate.cmd_storyboard(
        argparse.Namespace(
            input=str(sb_path),
            pronunciation_dict=None,
            require_templates=True,
            max_seg_units=48.0,
            max_custom_ratio=0.3,
            output=str(gate_report_path),
        )
    )
    gate_report = json.loads(gate_report_path.read_text("utf-8"))
    assert gate_report["passed"] is True

    # Stage 2: voiceover_master build (real DSP + real WAV + timeline.json + audit)
    monkeypatch.setattr(voiceover_master, "create_tts_provider", lambda _name="edge": _SyntheticWavTTSProvider())
    monkeypatch.setattr(
        voiceover_master,
        "default_rate_limit_lock_path",
        lambda provider="edge": tmp_path / f"rl_{provider}.lock",
    )

    audio_out = proj / "public" / "audio"
    timeline_path = proj / "src" / "data" / "timeline.json"
    master_wav = audio_out / "master_voiceover.wav"
    audit_path = tmp_path / "audio_audit.json"
    build_args = voiceover_master.build_parser().parse_args(
        [
            "build",
            "--manifest",
            str(sb_path),
            "--audio-dir",
            str(audio_out),
            "--output",
            str(timeline_path),
            "--master-wav",
            str(master_wav),
            "--chapter-gap",
            "0.4",
            "--min-interval",
            "0.0",
            "--concurrency",
            "2",
            "--run-audit",
            "--audit-output",
            str(audit_path),
            "--max-rms-spread",
            "1.5",
            "--max-half-swing",
            "4.0",
        ]
    )
    asyncio.run(voiceover_master.cmd_build(build_args))
    assert audit_path.is_file()
    assert json.loads(audit_path.read_text("utf-8"))["passed"] is True
    assert timeline_path.is_file()
    assert master_wav.is_file()
    timeline = json.loads(timeline_path.read_text("utf-8"))
    assert timeline["styleProfile"] == "3b1b-theater"
    assert timeline["styleDimensions"]["canvas"] == "obsidian"
    assert len(timeline["shots"]) == 2
    assert len(timeline["chapters"]) == 2

    # Stage 3: video_pipeline emit_srt_and_chapters + real ffmpeg mux_and_verify
    out_mp4 = tmp_path / "final_e2e.mp4"
    ffmeta_p = tmp_path / "chapters.ffmeta"
    emitted = video_pipeline.emit_srt_and_chapters(
        shots=timeline["shots"],
        chapters=timeline["chapters"],
        fps=30,
        out_mp4=out_mp4,
        ffmeta_path=ffmeta_p,
    )
    srt_p = Path(emitted["srt"])
    ch_p = Path(emitted["chaptersTxt"])
    assert srt_p.is_file() and "欢迎来到端到端测试课程" in srt_p.read_text("utf-8")
    assert ch_p.is_file() and "第一章 核心原理" in ch_p.read_text("utf-8")
    assert ffmeta_p.is_file() and ";FFMETADATA1" in ffmeta_p.read_text("utf-8")

    # Generate real video-only shot MP4s matching each shot's exact durationInFrames using ffmpeg color source
    shot_mp4s: list[str] = []
    for shot in timeline["shots"]:
        mp4_p = tmp_path / f"{shot['id']}.mp4"
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=0x0f172a:s=320x180:r=30",
                "-frames:v",
                str(shot["durationInFrames"]),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-an",
                str(mp4_p),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        shot_mp4s.append(str(mp4_p))

    mux_result = video_pipeline.mux_and_verify(
        ffmpeg_bin=ffmpeg_bin,
        ffprobe_bin=ffprobe_bin,
        shot_mp4s=shot_mp4s,
        master_wav=master_wav,
        concat_txt=tmp_path / "concat_video.txt",
        out_mp4=out_mp4,
        audio_bitrate="128k",
        expected_frames=timeline["totalFrames"],
        expected_width=320,
        expected_height=180,
        ffmeta_path=ffmeta_p,
    )
    assert out_mp4.is_file() and out_mp4.stat().st_size > 1000
    assert mux_result["violations"] == []
    assert mux_result["avDriftMs"] <= 50.0
    assert mux_result["videoDurationSec"] > 2.0
    assert mux_result["audioDurationSec"] > 2.0


def test_concurrent_pipeline_e2e_with_bgm_and_sfx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end test of cmd_concurrent with real DSP, BGM sidechain ducking, chapter SFX, and real FFmpeg mux."""
    ffmpeg_bin = shutil.which("ffmpeg") or (
        "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").is_file() else None
    )
    ffprobe_bin = shutil.which("ffprobe") or (
        "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").is_file() else None
    )
    if not ffmpeg_bin or not ffprobe_bin:
        pytest.skip("ffmpeg/ffprobe not installed")

    proj = tmp_path / "concurrent-course"
    (proj / "src" / "data").mkdir(parents=True)
    sb_path = proj / "src" / "data" / "storyboard.json"

    storyboard = {
        "title": "Concurrent E2E Course",
        "fps": 30,
        "width": 320,
        "height": 180,
        "voice": "zh-CN-YunxiNeural",
        "rate": "+0%",
        "theme": "dark-tech",
        "styleProfile": "blueprint-cad",
        "styleDimensions": {
            "canvas": "blueprint-navy",
            "accent": "chalk-cyan",
            "backdrop": "grid",
            "typography": "mono-tech",
            "surface": "glass",
            "hud": "minimal",
            "subtitle": "cinema",
            "density": "balanced",
            "diagramLine": "ortho-solid",
            "chartStyle": "tufte-minimal",
            "chartPalette": "diverging",
            "motion": "cinematic",
            "audioMood": "bgm-duck-sfx",
        },
        "chapters": [
            {"id": "ch1", "title": "第一章 并发管线", "color": "#38bdf8"},
            {"id": "ch2", "title": "第二章 混音校验", "color": "#34d399"},
        ],
        "shots": [
            {
                "id": "s01",
                "chapterId": "ch1",
                "title": "并发开场",
                "segments": [
                    {"text": "欢迎来到并发渲染管线测试，我们先合成第一段语音。"},
                    {"text": "与此同时背景音乐会自动闪避，保证人声清晰可懂。", "emphasis": "key", "pauseAfterSec": 0.25},
                ],
            },
            {
                "id": "s02",
                "chapterId": "ch2",
                "title": "章节转场与封装",
                "segments": [
                    {"text": "章节切换时会自动叠加提示音，并输出零漂移成片。", "focus": "all"},
                ],
            },
        ],
    }
    sb_path.write_text(json.dumps(storyboard, ensure_ascii=False, indent=2), "utf-8")

    # Synthesize a real stereo BGM WAV file for real sidechain ducking
    bgm_path = tmp_path / "bgm_loop.wav"
    sr = voiceover_master.SR
    t_bgm = np.arange(sr * 3, dtype=np.float32) / sr
    bgm_mono = (0.12 * np.sin(2 * np.pi * 110 * t_bgm) + 0.06 * np.sin(2 * np.pi * 165 * t_bgm)).astype(np.float32)
    sf.write(str(bgm_path), np.stack([bgm_mono, bgm_mono], axis=1), sr, format="WAV", subtype="PCM_16")

    monkeypatch.setattr(voiceover_master, "create_tts_provider", lambda _name="edge": _SyntheticWavTTSProvider())
    monkeypatch.setattr(
        voiceover_master,
        "default_rate_limit_lock_path",
        lambda provider="edge": tmp_path / f"rl_{provider}.lock",
    )
    monkeypatch.setattr(video_pipeline, "find_remotion_cmd", lambda *a, **k: ["fake-remotion"])
    monkeypatch.setattr(
        video_pipeline,
        "find_bin",
        lambda name, *a, **k: ffmpeg_bin if name == "ffmpeg" else ffprobe_bin,
    )

    real_subprocess_run = subprocess.run

    def stub_remotion_real_ffmpeg(cmd: list[str], **kwargs):
        if cmd and cmd[0] == "fake-remotion":
            if "bundle" in cmd:
                out_dir = Path(cmd[cmd.index("--out-dir") + 1])
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / "index.js").write_text("// stub bundle", "utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "render" in cmd:
                out_mp4 = Path(cmd[4])
                props_arg = next(a for a in cmd if a.startswith("--props="))
                props = json.loads(Path(props_arg.split("=", 1)[1]).read_text("utf-8"))
                dur_frames = int(props["shot"]["durationInFrames"])
                fps_val = int(props["streamContext"]["fps"])
                return real_subprocess_run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=c=0x0a192f:s=320x180:r={fps_val}",
                        "-frames:v",
                        str(dur_frames),
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        "-an",
                        str(out_mp4),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
        return real_subprocess_run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", stub_remotion_real_ffmpeg)

    out_mp4 = proj / "out" / "concurrent_final.mp4"
    timeline_out = proj / "src" / "data" / "timeline.json"
    report_out = proj / "out" / "concurrent_report.json"

    args = video_pipeline.build_parser().parse_args(
        [
            "concurrent",
            "--project-dir",
            str(proj),
            "--manifest",
            str(sb_path),
            "--audio-dir",
            str(proj / "public" / "audio"),
            "--cache-dir",
            str(proj / "out" / ".stream_cache"),
            "--output",
            str(out_mp4),
            "--timeline-out",
            str(timeline_out),
            "--report",
            str(report_out),
            "--workers",
            "2",
            "--concurrency-per-worker",
            "1",
            "--tts-concurrency",
            "2",
            "--min-interval",
            "0.0",
            "--max-rms-spread",
            "1.5",
            "--max-half-swing",
            "4.0",
            "--bgm",
            str(bgm_path),
            "--audio-bitrate",
            "128k",
            "--no-persistent-browser",
        ]
    )
    video_pipeline.cmd_concurrent(args)

    assert out_mp4.is_file() and out_mp4.stat().st_size > 1000
    report = json.loads(report_out.read_text("utf-8"))
    assert report["passed"] is True
    assert report["violations"] == []
    assert report["avDriftMs"] <= 50.0
    assert Path(report["deliverables"]["srt"]).is_file()
    assert Path(report["deliverables"]["chaptersTxt"]).is_file()

    tl = json.loads(timeline_out.read_text("utf-8"))
    assert len(tl["chapters"]) == 2
    ch1, ch2 = tl["chapters"]
    s1, s2 = tl["shots"]
    assert ch1["startFrame"] == 0
    assert ch1["durationInFrames"] == s1["durationInFrames"]
    assert ch1["endFrame"] == s1["durationInFrames"]
    assert ch1["shotCount"] == 1
    assert ch2["startFrame"] == s2["startFrame"]
    assert ch2["durationInFrames"] == s2["durationInFrames"]
    assert ch2["endFrame"] == s2["startFrame"] + s2["durationInFrames"]
    assert ch2["shotCount"] == 1


def test_stage_gate_chained_e2e_init_knowledge_storyboard_visual_and_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-31: Chained E2E test across cmd_init -> cmd_knowledge -> cmd_storyboard -> cmd_visual + cmd_state."""
    proj = tmp_path / "chained-course"
    state_file = tmp_path / "pipeline_state.json"

    # 1. cmd_init: scaffold real project from assets/remotion-starter
    stage_gate.cmd_init(
        argparse.Namespace(
            project_dir=str(proj),
            title="Chained Stage Gate E2E",
            style_profile=None,
            theme="dark-tech",
            hud=None,
            subtitle=None,
            surface=None,
            typography=None,
            motion=None,
            background=None,
            accent=None,
            density=None,
            transition=None,
            chart_style=None,
            install=False,
        )
    )
    sb_path = proj / "src" / "data" / "storyboard.json"
    assert (proj / "remotion.config.ts").is_file()
    assert (proj / "src" / "Root.tsx").is_file()
    assert sb_path.is_file()

    stage_gate.cmd_state(
        argparse.Namespace(
            file=str(state_file),
            project="chained-course",
            mode="hitl",
            step=None,
            status="PENDING",
            note="",
        )
    )
    assert state_file.with_suffix(".lock").exists()

    # 2. cmd_knowledge: validate Stage 1 verified_knowledge.json referencing real project file
    kb_path = tmp_path / "verified_knowledge.json"
    kb_report_path = tmp_path / "gate_knowledge.json"
    kb_path.write_text(
        json.dumps(
            {
                "schemaVersion": "1.0",
                "topic": "Chained Stage Gate E2E",
                "modules": [
                    {
                        "id": "m1",
                        "title": "Remotion Entrypoint",
                        "summary": "Root registers ShotRenderer composition.",
                        "verifiedBy": "fact-verifier",
                        "evidence": [
                            {
                                "claim": "Root.tsx exists in starter project",
                                "sourcePath": "src/Root.tsx",
                                "lineRange": "1-10",
                                "verified": True,
                            }
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        "utf-8",
    )
    stage_gate.cmd_knowledge(
        argparse.Namespace(
            input=str(kb_path),
            repo_root=str(proj),
            output=str(kb_report_path),
        )
    )
    kb_report = json.loads(kb_report_path.read_text("utf-8"))
    assert kb_report["passed"] is True
    assert kb_report["verifiedClaims"] == 1

    stage_gate.cmd_state(
        argparse.Namespace(
            file=str(state_file),
            project=None,
            mode="hitl",
            step="stage1_knowledge",
            status="APPROVED",
            note="knowledge verified",
        )
    )

    # 3. cmd_storyboard: validate Stage 2 storyboard.json created by cmd_init
    sb_report_path = tmp_path / "gate_storyboard.json"
    stage_gate.cmd_storyboard(
        argparse.Namespace(
            input=str(sb_path),
            pronunciation_dict=None,
            require_templates=True,
            max_seg_units=50.0,
            max_custom_ratio=0.25,
            output=str(sb_report_path),
        )
    )
    sb_report = json.loads(sb_report_path.read_text("utf-8"))
    assert sb_report["passed"] is True
    assert sb_report["shotCount"] >= 1

    stage_gate.cmd_state(
        argparse.Namespace(
            file=str(state_file),
            project=None,
            mode="hitl",
            step="stage2_storyboard",
            status="APPROVED",
            note="storyboard locked",
        )
    )

    # 4. cmd_visual: stub local tsc when node_modules is not installed
    bin_dir = proj / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    tsc_name = "tsc.cmd" if sys.platform == "win32" else "tsc"
    tsc_stub = bin_dir / tsc_name
    tsc_stub.write_text("#!/bin/sh\nexit 0\n", "utf-8")
    tsc_stub.chmod(0o755)

    real_run = subprocess.run

    def _stub_tsc_run(cmd: list[str], **kwargs):
        if cmd and ("--noEmit" in cmd):
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", _stub_tsc_run)

    vis_report_path = tmp_path / "gate_visual.json"
    stage_gate.cmd_visual(
        argparse.Namespace(
            project_dir=str(proj),
            storyboard=str(sb_path),
            composition="ShotRenderer",
            timeline="src/data/timeline.json",
            use_shot_renderer=False,
            capture_stills_dir=None,
            still_sample_step=1,
            output=str(vis_report_path),
        )
    )
    vis_report = json.loads(vis_report_path.read_text("utf-8"))
    assert vis_report["passed"] is True
    assert vis_report["errorCount"] == 0

    stage_gate.cmd_state(
        argparse.Namespace(
            file=str(state_file),
            project=None,
            mode="hitl",
            step="stage3_visual",
            status="APPROVED",
            note="visual gate passed",
        )
    )

    # 5. Verify pipeline_state.json persistence across all chained stages
    final_state = json.loads(state_file.read_text("utf-8"))
    assert final_state["project"] == "chained-course"
    assert final_state["steps"]["stage1_knowledge"]["status"] == "APPROVED"
    assert final_state["steps"]["stage1_knowledge"]["note"] == "knowledge verified"
    assert final_state["steps"]["stage2_storyboard"]["status"] == "APPROVED"
    assert final_state["steps"]["stage2_storyboard"]["note"] == "storyboard locked"
    assert final_state["steps"]["stage3_visual"]["status"] == "APPROVED"
    assert final_state["steps"]["stage3_visual"]["note"] == "visual gate passed"
    assert final_state["steps"]["stage4_render"]["status"] == "PENDING"
