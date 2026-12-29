"""Unit tests for video_pipeline.py and render_worker.mjs (TDD hardening suite)."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "skills" / "tech-video-production" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import render_worker_client as rwc  # noqa: E402
import video_pipeline as vp  # noqa: E402
import voiceover_master as vm  # noqa: E402


def _resolve_node_bin() -> str | None:
    ref = os.environ.get("REMOTION_NODE_REF")
    if ref:
        candidate = Path(ref) / "bin" / "node"
        if candidate.is_file():
            return str(candidate)
    return shutil.which("node")


def _write_fake_worker(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "render_worker.mjs"
    script.write_text(body, encoding="utf-8")
    return script


# ---------------------------------------------------------------------------
# P1-1 & P1-3: PersistentRenderWorker stderr deadlock, timeout, close/FD leak
# ---------------------------------------------------------------------------


def test_persistent_worker_heavy_stderr_no_deadlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writing >128KB to stderr must not deadlock the worker; stderr is ring-buffered."""
    fake_script = _write_fake_worker(
        tmp_path,
        (
            "import json, sys\n"
            "for i in range(400):\n"
            "    sys.stderr.write(f'boot-noise-{i:04d}-' + ('X' * 512) + '\\n')\n"
            "sys.stderr.flush()\n"
            "sys.stdout.write(json.dumps({'ready': True}) + '\\n')\n"
            "sys.stdout.flush()\n"
            "for line in sys.stdin:\n"
            "    msg = json.loads(line)\n"
            "    if msg.get('type') == 'quit':\n"
            "        break\n"
            "    for i in range(400):\n"
            "        sys.stderr.write(f'job-noise-{i:04d}-' + ('Y' * 512) + '\\n')\n"
            "    sys.stderr.flush()\n"
            "    sys.stdout.write(json.dumps({'ok': True, 'id': msg.get('id')}) + '\\n')\n"
            "    sys.stdout.flush()\n"
        ),
    )
    monkeypatch.setattr(rwc, "SCRIPTS_DIR", tmp_path)

    with vp.PersistentRenderWorker(
        sys.executable, tmp_path, tmp_path, os.environ.copy(), recycle_every=5
    ) as worker:
        resp = worker.run_job({"type": "render", "id": "shot-01"}, timeout_sec=5.0)
        assert resp == {"ok": True, "id": "shot-01"}
        assert hasattr(worker, "_stderr_lines")
        assert len(worker._stderr_lines) <= 200
        assert len(worker._stderr_lines) > 0

    assert worker.proc.poll() is not None
    assert worker.proc.stdin is not None and worker.proc.stdin.closed
    assert worker.proc.stdout is not None and worker.proc.stdout.closed
    assert worker.proc.stderr is not None and worker.proc.stderr.closed


def test_persistent_worker_read_timeout_raises_and_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hung worker job must raise TimeoutError within timeout_sec and close the worker."""
    _write_fake_worker(
        tmp_path,
        (
            "import json, sys, time\n"
            "sys.stdout.write(json.dumps({'ready': True}) + '\\n')\n"
            "sys.stdout.flush()\n"
            "for line in sys.stdin:\n"
            "    msg = json.loads(line)\n"
            "    if msg.get('type') == 'quit':\n"
            "        break\n"
            "    time.sleep(30)\n"
        ),
    )
    monkeypatch.setattr(rwc, "SCRIPTS_DIR", tmp_path)

    worker = vp.PersistentRenderWorker(
        sys.executable, tmp_path, tmp_path, os.environ.copy(), recycle_every=5
    )
    t0 = time.perf_counter()
    with pytest.raises(TimeoutError):
        worker.run_job({"type": "render", "id": "hang-shot"}, timeout_sec=0.35)
    elapsed = time.perf_counter() - t0
    assert elapsed < 3.0
    assert worker.proc.poll() is not None
    assert worker.proc.stdin is not None and worker.proc.stdin.closed
    assert worker.proc.stdout is not None and worker.proc.stdout.closed
    assert worker.proc.stderr is not None and worker.proc.stderr.closed


def test_persistent_worker_close_kills_and_reaps_stubborn_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """close() must kill, wait/reap, and close all stdio FDs even if child ignores quit."""
    _write_fake_worker(
        tmp_path,
        (
            "import json, sys, time\n"
            "sys.stdout.write(json.dumps({'ready': True}) + '\\n')\n"
            "sys.stdout.flush()\n"
            "time.sleep(60)\n"
        ),
    )
    monkeypatch.setattr(rwc, "SCRIPTS_DIR", tmp_path)

    worker = vp.PersistentRenderWorker(
        sys.executable, tmp_path, tmp_path, os.environ.copy()
    )
    # Speed up wait timeout during close test
    orig_wait = worker.proc.wait

    def fast_wait(timeout: float | None = None) -> int:
        if timeout == 5:
            raise subprocess.TimeoutExpired(cmd="fake", timeout=5)
        return orig_wait(timeout=timeout)

    monkeypatch.setattr(worker.proc, "wait", fast_wait)
    worker.close()

    assert worker.proc.poll() is not None
    assert worker.proc.stdin is not None and worker.proc.stdin.closed
    assert worker.proc.stdout is not None and worker.proc.stdout.closed
    assert worker.proc.stderr is not None and worker.proc.stderr.closed


# ---------------------------------------------------------------------------
# P1-2, P1-7, P2-10, P2-12: Subprocess timeouts, concat escaping, dead code
# ---------------------------------------------------------------------------


def test_ffprobe_json_passes_explicit_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: dict[str, Any] = {}

    def fake_check_output(cmd: list[str], **kwargs: Any) -> str:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return json.dumps({"streams": []})

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    res = vp.ffprobe_json("/usr/bin/ffprobe", tmp_path / "a.mp4")
    assert res == {"streams": []}
    assert captured["kwargs"].get("timeout") == 30


def test_mux_and_verify_timeout_and_single_quote_escaping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    shot_path = tmp_path / "it's_shot_01.mp4"
    shot_path.write_bytes(b"fake")
    master_wav = tmp_path / "master.wav"
    master_wav.write_bytes(b"fake")
    concat_txt = tmp_path / "concat_video.txt"
    out_mp4 = tmp_path / "final.mp4"

    run_calls: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        run_calls.append({"cmd": cmd, "kwargs": kwargs})
        # Create tmp_final so tmp_final.replace(out_mp4) succeeds
        Path(cmd[-1]).write_bytes(b"\x00" * 4096)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_probe(_bin: str, _path: Path) -> dict[str, Any]:
        return {
            "streams": [
                {"codec_type": "video", "nb_frames": "90", "duration": "3.000", "width": 1920, "height": 1080},
                {"codec_type": "audio", "duration": "3.000"},
            ]
        }

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(vp, "ffprobe_json", fake_probe)

    res = vp.mux_and_verify(
        "/usr/bin/ffmpeg",
        "/usr/bin/ffprobe",
        [str(shot_path)],
        master_wav,
        concat_txt,
        out_mp4,
        "192k",
        expected_frames=90,
        expected_width=1920,
        expected_height=1080,
    )
    assert res["violations"] == []
    assert run_calls[0]["kwargs"].get("timeout") == 300
    concat_content = concat_txt.read_text("utf-8")
    expected_escaped = str(shot_path).replace("'", "'\\''")
    assert f"file '{expected_escaped}'" in concat_content


# ---------------------------------------------------------------------------
# Utilities: emit_srt_and_chapters, hash_bundle_dir, resolve_chapter_sfx, verify_shot_mp4
# ---------------------------------------------------------------------------


def test_emit_srt_and_chapters_outputs_and_escaping(tmp_path: Path) -> None:
    shots = [
        {
            "id": "shot-01",
            "chapterId": "ch1",
            "startFrame": 0,
            "durationInFrames": 90,
            "segments": [{"startSec": 0.25, "endSec": 2.5, "text": "第一句字幕"}],
        },
        {
            "id": "shot-02",
            "chapterId": "ch2",
            "startFrame": 90,
            "durationInFrames": 60,
            "segments": [{"startSec": 0.25, "endSec": 1.5, "text": "第二句字幕"}],
        },
    ]
    chapters = [
        {"id": "ch1", "index": 1, "title": "Intro = A;B#C\\D"},
        {"id": "ch2", "index": 2, "title": "Deep Dive"},
    ]
    out_mp4 = tmp_path / "video.mp4"
    ffmeta = tmp_path / "chapters.ffmeta"

    res = vp.emit_srt_and_chapters(shots, chapters, 30, out_mp4, ffmeta)
    srt_text = Path(res["srt"]).read_text("utf-8")
    ch_text = Path(res["chaptersTxt"]).read_text("utf-8")
    ff_text = Path(res["ffmeta"]).read_text("utf-8")

    assert "00:00:00,250 --> 00:00:02,500" in srt_text
    assert "第一句字幕" in srt_text
    assert "00:00:03,250 --> 00:00:04,500" in srt_text
    assert "00:00 CH.1 Intro = A;B#C\\D" in ch_text
    assert "00:03 CH.2 Deep Dive" in ch_text
    assert r"title=CH.1 Intro \= A\;B\#C\\D" in ff_text


def test_hash_bundle_dir_ignores_audio_and_hashes_large_files(tmp_path: Path) -> None:
    (tmp_path / "index.js").write_text("console.log(1);", "utf-8")
    audio_dir = tmp_path / "public" / "audio"
    audio_dir.mkdir(parents=True)
    wav = audio_dir / "voice.wav"
    wav.write_bytes(b"A" * 1024)
    big = tmp_path / "big.bin"
    big.write_bytes(b"0" * (2 * 1024 * 1024 + 100))

    h1 = vp.hash_bundle_dir(tmp_path)
    wav.write_bytes(b"B" * 2048)
    h2 = vp.hash_bundle_dir(tmp_path)
    assert h1 == h2

    # Mutate tail of large file
    with big.open("r+b") as fh:
        fh.seek(-10, os.SEEK_END)
        fh.write(b"ZZZZZZZZZZ")
    h3 = vp.hash_bundle_dir(tmp_path)
    assert h3 != h1


def test_resolve_chapter_sfx() -> None:
    assert vp.resolve_chapter_sfx("custom.wav", {"audioMood": "bgm-duck-sfx"}) == "custom.wav"
    assert vp.resolve_chapter_sfx(None, {"audioMood": "bgm-duck-sfx"}) == "chime"
    assert vp.resolve_chapter_sfx(None, {"audioMood": "clean"}) is None
    assert vp.resolve_chapter_sfx(None, None) is None


def test_verify_shot_mp4_logs_warn_on_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    mp4 = tmp_path / "shot-01.mp4"
    mp4.write_bytes(b"\x00" * 2048)

    def boom(_bin: str, _path: Path) -> dict[str, Any]:
        raise RuntimeError("corrupt moov atom")

    monkeypatch.setattr(vp, "ffprobe_json", boom)
    ok = vp.verify_shot_mp4("/usr/bin/ffprobe", mp4, expected_frames=30)
    assert ok is False
    err = capsys.readouterr().err
    assert "[WARN]" in err
    assert "corrupt moov atom" in err


# ---------------------------------------------------------------------------
# P1-5 & P2-10: Path traversal, duplicate shot IDs, non-positive fps
# ---------------------------------------------------------------------------


def _make_render_shots_args(tmp_path: Path, timeline_path: Path, **overrides: Any) -> argparse.Namespace:
    defaults = dict(
        project_dir=str(tmp_path),
        entry="src/index.ts",
        composition="MainComp",
        timeline=str(timeline_path),
        audio_dir=str(tmp_path / "audio"),
        master_wav=None,
        output=str(tmp_path / "out" / "final.mp4"),
        cache_dir=str(tmp_path / "cache"),
        workers=2,
        concurrency_per_worker=1,
        video_bitrate="6M",
        audio_bitrate="192k",
        target_lufs=-14.0,
        bgm=None,
        bgm_db=-28.0,
        bgm_idle_db=-18.0,
        chapter_sfx=None,
        retries=0,
        force_shots="",
        skip_bundle=False,
        recycle_browser_every=12,
        no_persistent_browser=True,
        report=str(tmp_path / "out" / "report.json"),
    )
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


@pytest.mark.parametrize(
    "bad_timeline",
    [
        {"fps": 0, "totalFrames": 30, "totalDurationSec": 1.0, "shots": [{"id": "shot-01", "startFrame": 0, "durationInFrames": 30}]},
        {"fps": 30, "totalFrames": 30, "totalDurationSec": 1.0, "shots": [{"id": "../escape", "startFrame": 0, "durationInFrames": 30}]},
        {
            "fps": 30,
            "totalFrames": 60,
            "totalDurationSec": 2.0,
            "shots": [
                {"id": "shot-01", "startFrame": 0, "durationInFrames": 30},
                {"id": "shot-01", "startFrame": 30, "durationInFrames": 30},
            ],
        },
    ],
)
def test_cmd_render_shots_validation_rejects_bad_inputs(tmp_path: Path, bad_timeline: dict[str, Any]) -> None:
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(bad_timeline), "utf-8")
    args = _make_render_shots_args(tmp_path, tl_path)
    with pytest.raises(ValueError):
        vp.cmd_render_shots(args)


def _make_concurrent_args(tmp_path: Path, manifest_path: Path, **overrides: Any) -> argparse.Namespace:
    defaults = dict(
        project_dir=str(tmp_path),
        entry="src/index.ts",
        shot_composition="ShotRenderer",
        manifest=str(manifest_path),
        pronunciation_dict=None,
        audio_dir=str(tmp_path / "audio"),
        cache_dir=str(tmp_path / "cache"),
        output=str(tmp_path / "out" / "final.mp4"),
        timeline_out=str(tmp_path / "out" / "timeline.json"),
        report=str(tmp_path / "out" / "report.json"),
        workers=2,
        concurrency_per_worker=1,
        tts_provider="edge",
        tts_concurrency=2,
        min_interval=0.0,
        target_rms=-18.5,
        target_lufs=-14.0,
        peak_ceiling=-2.0,
        max_rms_spread=2.0,
        max_half_swing=4.0,
        lead_in=0.1,
        inter_gap=0.1,
        tail_pad=0.1,
        chapter_gap=0.2,
        bgm=None,
        bgm_db=-28.0,
        bgm_idle_db=-18.0,
        chapter_sfx=None,
        video_bitrate="6M",
        audio_bitrate="192k",
        retries=0,
        force_shots="",
        skip_bundle=True,
        recycle_browser_every=12,
        no_persistent_browser=True,
    )
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


@pytest.mark.parametrize(
    "bad_manifest",
    [
        {"fps": 0, "shots": [{"id": "shot-01", "segments": ["hi"]}]},
        {"fps": 30, "shots": [{"id": "../../evil", "segments": ["hi"]}]},
        {"fps": 30, "shots": [{"id": "shot-01", "segments": ["a"]}, {"id": "shot-01", "segments": ["b"]}]},
    ],
)
def test_cmd_concurrent_validation_rejects_bad_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_manifest: dict[str, Any]
) -> None:
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(bad_manifest), "utf-8")
    monkeypatch.setattr(vp, "find_remotion_cmd", lambda *a, **k: ["remotion"])
    monkeypatch.setattr(vp, "find_bin", lambda name, *a, **k: f"/usr/bin/{name}")
    args = _make_concurrent_args(tmp_path, manifest_path)
    with pytest.raises(ValueError):
        vp.cmd_concurrent(args)


# ---------------------------------------------------------------------------
# P2-5 & P1-2: cmd_render_shots dynamic queue work-stealing & cache reuse
# ---------------------------------------------------------------------------


def test_cmd_render_shots_dynamic_queue_and_cache_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With 2 workers and a slow shot-01, worker 2 must steal shot-03 before shot-01 finishes."""
    tl = {
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "totalFrames": 120,
        "totalDurationSec": 4.0,
        "chapters": [{"id": "ch1", "index": 1, "title": "Ch1"}],
        "shots": [
            {"id": "shot-01", "chapterId": "ch1", "startFrame": 0, "durationInFrames": 30, "segments": []},
            {"id": "shot-02", "chapterId": "ch1", "startFrame": 30, "durationInFrames": 30, "segments": []},
            {"id": "shot-03", "chapterId": "ch1", "startFrame": 60, "durationInFrames": 30, "segments": []},
            {"id": "shot-04", "chapterId": "ch1", "startFrame": 90, "durationInFrames": 30, "segments": []},
        ],
    }
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(tl), "utf-8")

    finish_order: list[str] = []
    finish_lock = threading.Lock()
    timeouts_seen: list[tuple[str, Any]] = []
    shot03_done = threading.Event()

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "bundle" in cmd:
            timeouts_seen.append(("bundle", kwargs.get("timeout")))
            out_dir = Path(cmd[cmd.index("--out-dir") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "bundle.js").write_text("ok", "utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "render" in cmd:
            timeouts_seen.append(("render", kwargs.get("timeout")))
            out_mp4 = Path(cmd[4])
            sid = out_mp4.name.split(".", 1)[0]
            if sid == "shot-01":
                assert shot03_done.wait(timeout=5.0), "Timed out waiting for shot-03 work-stealing"
            out_mp4.write_bytes(b"\x00" * 4096)
            with finish_lock:
                finish_order.append(sid)
            if sid == "shot-03":
                shot03_done.set()
            return subprocess.CompletedProcess(cmd, 0, "", "")
        # ffmpeg mux
        timeouts_seen.append(("ffmpeg", kwargs.get("timeout")))
        Path(cmd[-1]).write_bytes(b"\x00" * 8192)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_probe(_bin: str, path: Path) -> dict[str, Any]:
        frames = 120 if path.name == "final.mp4" else 30
        return {
            "streams": [
                {"codec_type": "video", "nb_frames": str(frames), "r_frame_rate": "30/1", "duration": str(frames / 30.0), "width": 1920, "height": 1080},
                {"codec_type": "audio", "duration": str(frames / 30.0)},
            ]
        }

    def fake_assemble(_shots: Any, _adir: Any, out_wav: Path, *_a: Any, **_k: Any) -> dict[str, Any]:
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        out_wav.write_bytes(b"RIFF")
        return {"masterWav": str(out_wav), "elapsedMs": 1.0}

    monkeypatch.setattr(vp, "find_remotion_cmd", lambda *a, **k: ["remotion"])
    monkeypatch.setattr(vp, "find_bin", lambda name, *a, **k: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(vp, "ffprobe_json", fake_probe)
    monkeypatch.setattr(vm, "assemble_master_wav", fake_assemble)

    args = _make_render_shots_args(tmp_path, tl_path, workers=2)
    vp.cmd_render_shots(args)

    # Dynamic queue: shot-03 (index 2, which static idx%2 would assign to worker 0 behind shot-01)
    # must complete BEFORE slow shot-01 finishes.
    assert finish_order.index("shot-03") < finish_order.index("shot-01"), (
        f"Expected dynamic work-stealing (shot-03 before shot-01), got order: {finish_order}"
    )
    assert all(t == 300 for _, t in timeouts_seen), f"Expected explicit timeout=300, got {timeouts_seen}"

    report1 = json.loads(Path(args.report).read_text("utf-8"))
    assert report1["passed"] is True
    assert report1["shotSummary"]["renderedShots"] == 4
    assert report1["shotSummary"]["cachedShots"] == 0

    # Second run: cache reuse
    finish_order.clear()
    args2 = _make_render_shots_args(tmp_path, tl_path, workers=2, skip_bundle=True)
    vp.cmd_render_shots(args2)
    report2 = json.loads(Path(args2.report).read_text("utf-8"))
    assert report2["shotSummary"]["cachedShots"] == 4
    assert report2["shotSummary"]["renderedShots"] == 0
    assert finish_order == []


# ---------------------------------------------------------------------------
# P1-3, P1-11, P2-1, P2-10: cmd_concurrent contract, abort, cleanup
# ---------------------------------------------------------------------------


def _patch_concurrent_mocks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    rms_values: list[float] | None = None,
    fail_render_shot: str | None = None,
    fail_producer_shot: str | None = None,
) -> dict[str, Any]:
    state: dict[str, Any] = {"synth_shots": [], "workers_closed": 0, "workers_created": 0}
    rms_iter = iter(rms_values or [-18.5, -18.3, -18.4])

    bundle_dir = tmp_path / "cache" / "bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "bundle.js").write_text("ok", "utf-8")

    monkeypatch.setattr(vp, "find_remotion_cmd", lambda *a, **k: ["remotion"])
    monkeypatch.setattr(vp, "find_bin", lambda name, *a, **k: f"/usr/bin/{name}")
    monkeypatch.setattr(vm, "create_tts_provider", lambda name: object())

    async def fake_ensure_raw_tts_with_pcm(*, out_raw: Path, **kwargs: Any) -> tuple[bool, np.ndarray | None]:
        sid = out_raw.name.split("_seg")[0]
        state["synth_shots"].append(sid)
        if fail_producer_shot and sid == fail_producer_shot:
            raise RuntimeError("TTS upstream exploded")
        out_raw.parent.mkdir(parents=True, exist_ok=True)
        out_raw.write_bytes(b"mp3")
        return True, np.zeros(vm.SR // 2, dtype=np.float32)

    monkeypatch.setattr(vm, "ensure_raw_tts_with_pcm", fake_ensure_raw_tts_with_pcm)
    monkeypatch.setattr(vm, "decode_mono_f32", lambda _p: np.zeros(vm.SR // 2, dtype=np.float32))
    monkeypatch.setattr(vm, "level_and_trim_samples", lambda s, *_a: s)
    monkeypatch.setattr(vm, "write_pcm16_wav", lambda p, _s: Path(p).write_bytes(b"RIFF"))
    monkeypatch.setattr(
        vm,
        "compute_clip_metrics",
        lambda _s: {"activeRmsDb": next(rms_iter, -18.5), "halfSwingDb": 1.0, "peakDb": -3.0},
    )
    monkeypatch.setattr(vm, "check_segment_gates", lambda **_k: (True, []))

    def fake_assemble(_shots: Any, _adir: Any, out_wav: Path, *_a: Any, **_k: Any) -> dict[str, Any]:
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        out_wav.write_bytes(b"RIFF")
        return {"masterWav": str(out_wav), "elapsedMs": 1.0}

    monkeypatch.setattr(vm, "assemble_master_wav", fake_assemble)

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "render" in cmd:
            out_mp4 = Path(cmd[4])
            sid = out_mp4.name.split(".", 1)[0]
            if fail_render_shot and sid == fail_render_shot:
                return subprocess.CompletedProcess(cmd, 1, "", "gpu crash")
            out_mp4.write_bytes(b"\x00" * 4096)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        Path(cmd[-1]).write_bytes(b"\x00" * 8192)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_probe(_bin: str, path: Path) -> dict[str, Any]:
        # Match whatever expected frames by reading props or returning exact frames
        if path.name == "final.mp4":
            # Read totalFrames from shot mp4 count (each shot ~ 24 frames)
            frames = state["total_frames"]
        else:
            sid = path.name.split(".", 1)[0]
            props = json.loads((tmp_path / "cache" / "props" / f"{sid}_props.json").read_text("utf-8"))
            frames = int(props["shot"]["durationInFrames"])
            state["total_frames"] = state.get("total_frames", 0) + (0 if sid in state.setdefault("counted", set()) else frames)
            state["counted"].add(sid)
        return {
            "streams": [
                {"codec_type": "video", "nb_frames": str(frames), "r_frame_rate": "30/1", "duration": str(frames / 30.0), "width": 1920, "height": 1080},
                {"codec_type": "audio", "duration": str(frames / 30.0)},
            ]
        }

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(vp, "ffprobe_json", fake_probe)
    return state


def test_cmd_concurrent_timeline_includes_chapters_and_filters_rms_spread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "title": "Demo Course",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "chapters": [
            {"id": "ch1", "index": 1, "title": "Chapter One", "color": "#3B82F6"},
            {"id": "ch2", "index": 2, "title": "Chapter Two", "color": "#10B981"},
        ],
        "shots": [
            {"id": "shot-01", "chapterId": "ch1", "segments": ["第一段", "静音段"]},
            {"id": "shot-02", "chapterId": "ch2", "segments": ["第二段"]},
        ],
    }
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(manifest), "utf-8")

    # Include a -99.0 silent segment that must be filtered out of rmsSpreadDb (> -90.0)
    _patch_concurrent_mocks(monkeypatch, tmp_path, rms_values=[-18.5, -99.0, -18.3])
    args = _make_concurrent_args(tmp_path, manifest_path)
    vp.cmd_concurrent(args)

    tl_out = json.loads(Path(args.timeline_out).read_text("utf-8"))
    assert "chapters" in tl_out
    assert len(tl_out["chapters"]) == 2
    assert tl_out["chapters"][0]["id"] == "ch1"
    assert tl_out["chapters"][0]["shotCount"] == 1
    assert tl_out["audioSummary"]["rmsSpreadDb"] == pytest.approx(0.2, abs=0.01)


def test_cmd_concurrent_producer_exception_aborts_and_closes_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "fps": 30,
        "shots": [
            {"id": "shot-01", "segments": ["a"]},
            {"id": "shot-02", "segments": ["b"]},
        ],
    }
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(manifest), "utf-8")

    worker_started = threading.Event()
    state = _patch_concurrent_mocks(monkeypatch, tmp_path, fail_producer_shot="shot-02")
    orig_ensure_pcm = vm.ensure_raw_tts_with_pcm

    async def gated_ensure(*, out_raw: Path, **kwargs: Any) -> tuple[bool, np.ndarray | None]:
        sid = out_raw.name.split("_seg")[0]
        if sid == "shot-02":
            worker_started.wait(timeout=2.0)
        return await orig_ensure_pcm(out_raw=out_raw, **kwargs)

    monkeypatch.setattr(vm, "ensure_raw_tts_with_pcm", gated_ensure)

    class FakeWorker:
        def __init__(self, *a: Any, **k: Any) -> None:
            state["workers_created"] += 1
            worker_started.set()

        def run_job(self, payload: dict[str, Any], timeout_sec: float = 300.0) -> dict[str, Any]:
            Path(payload["output"]).write_bytes(b"\x00" * 4096)
            return {"ok": True}

        def close(self) -> None:
            state["workers_closed"] += 1

    monkeypatch.setattr(vp, "can_use_persistent_worker", lambda *a, **k: "/usr/bin/node")
    monkeypatch.setattr(vp, "PersistentRenderWorker", FakeWorker)

    args = _make_concurrent_args(tmp_path, manifest_path, no_persistent_browser=False)
    with pytest.raises(RuntimeError, match="TTS upstream exploded"):
        vp.cmd_concurrent(args)

    assert state["workers_created"] > 0
    assert state["workers_closed"] == state["workers_created"]


def test_cmd_concurrent_consumer_failure_sets_abort_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "fps": 30,
        "shots": [
            {"id": "shot-01", "segments": ["a"]},
            {"id": "shot-02", "segments": ["b"]},
            {"id": "shot-03", "segments": ["c"]},
            {"id": "shot-04", "segments": ["d"]},
        ],
    }
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(manifest), "utf-8")

    state = _patch_concurrent_mocks(monkeypatch, tmp_path, fail_render_shot="shot-01")
    shot01_failed = threading.Event()
    orig_run = subprocess.run

    def signaled_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        res = orig_run(cmd, **kwargs)
        if "render" in cmd and Path(cmd[4]).name.startswith("shot-01"):
            shot01_failed.set()
        return res

    monkeypatch.setattr(subprocess, "run", signaled_run)
    orig_ensure_pcm = vm.ensure_raw_tts_with_pcm

    async def gated_ensure_pcm(*, out_raw: Path, **kwargs: Any) -> tuple[bool, np.ndarray | None]:
        sid = out_raw.name.split("_seg")[0]
        if sid == "shot-02":
            import asyncio
            await asyncio.to_thread(shot01_failed.wait, 5.0)
        return await orig_ensure_pcm(out_raw=out_raw, **kwargs)

    monkeypatch.setattr(vm, "ensure_raw_tts_with_pcm", gated_ensure_pcm)

    args = _make_concurrent_args(tmp_path, manifest_path, workers=1, retries=0)
    with pytest.raises(RuntimeError):
        vp.cmd_concurrent(args)

    # Because shot-01 failed in consumer and set abort_event, producer must have aborted before finishing all 4 shots
    assert len(state["synth_shots"]) < 4, f"Expected early abort, but synthesized: {state['synth_shots']}"


# ---------------------------------------------------------------------------
# P1-3: render_worker.mjs syntax & signal handling
# ---------------------------------------------------------------------------


def test_render_worker_mjs_syntax_and_signal_handlers() -> None:
    worker_mjs = SCRIPTS_DIR / "render_worker.mjs"
    src = worker_mjs.read_text("utf-8")
    assert "SIGINT" in src and "SIGTERM" in src
    assert "browser.close" in src

    node_bin = _resolve_node_bin()
    if not node_bin:
        pytest.skip("node executable not available in PATH or REMOTION_NODE_REF")
    proc = subprocess.run([node_bin, "--check", str(worker_mjs)], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"node --check failed: {proc.stderr}"


# ---------------------------------------------------------------------------
# P2-18: plugin/pyproject.toml runtime dependencies have upper bounds
# ---------------------------------------------------------------------------


def test_plugin_pyproject_dependencies_have_upper_bounds() -> None:
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    src = pyproject.read_text("utf-8")
    m = re.search(r"dependencies = \[(.*?)\n\]", src, re.S)
    assert m is not None, "dependencies block not found in plugin/pyproject.toml"
    deps = re.findall(r'"([^"]+)"', m.group(1))
    assert len(deps) >= 6
    for dep in deps:
        assert "<" in dep, f"Dependency missing upper bound: {dep}"


# ---------------------------------------------------------------------------
# Frame-Locked A/V Alignment: verify_shot_mp4 fps check & mux_and_verify 50ms gate
# ---------------------------------------------------------------------------


def test_verify_shot_mp4_checks_expected_fps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mp4 = tmp_path / "shot-01.mp4"
    mp4.write_bytes(b"\x00" * 2048)

    monkeypatch.setattr(
        vp,
        "ffprobe_json",
        lambda _bin, _p: {
            "streams": [{"codec_type": "video", "nb_frames": "90", "r_frame_rate": "30/1"}]
        },
    )
    assert vp.verify_shot_mp4("/usr/bin/ffprobe", mp4, expected_frames=90, expected_fps=30) is True
    assert vp.verify_shot_mp4("/usr/bin/ffprobe", mp4, expected_frames=90, expected_fps=24) is False

    # Wrong fractional frame rate should also fail
    monkeypatch.setattr(
        vp,
        "ffprobe_json",
        lambda _bin, _p: {
            "streams": [{"codec_type": "video", "nb_frames": "90", "r_frame_rate": "25/1"}]
        },
    )
    assert vp.verify_shot_mp4("/usr/bin/ffprobe", mp4, expected_frames=90, expected_fps=30) is False


def test_mux_and_verify_tightened_50ms_default_av_drift_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    shot_path = tmp_path / "shot-01.mp4"
    shot_path.write_bytes(b"fake")
    master_wav = tmp_path / "master.wav"
    master_wav.write_bytes(b"fake")
    concat_txt = tmp_path / "concat.txt"
    out_mp4 = tmp_path / "final.mp4"

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        Path(cmd[-1]).write_bytes(b"\x00" * 4096)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # 75ms drift must FAIL the tightened 50ms default gate
    monkeypatch.setattr(
        vp,
        "ffprobe_json",
        lambda _bin, _p: {
            "streams": [
                {"codec_type": "video", "nb_frames": "90", "duration": "3.000", "width": 1920, "height": 1080},
                {"codec_type": "audio", "duration": "3.075"},
            ]
        },
    )
    res_fail = vp.mux_and_verify(
        "/usr/bin/ffmpeg",
        "/usr/bin/ffprobe",
        [str(shot_path)],
        master_wav,
        concat_txt,
        out_mp4,
        "192k",
        expected_frames=90,
        expected_width=1920,
        expected_height=1080,
    )
    assert res_fail["maxAvDriftMs"] == 50.0
    assert any(v["issue"] == "av_drift_exceeded" for v in res_fail["violations"])

    # 35ms drift must PASS the 50ms default gate (compatible with AAC priming delay)
    monkeypatch.setattr(
        vp,
        "ffprobe_json",
        lambda _bin, _p: {
            "streams": [
                {"codec_type": "video", "nb_frames": "90", "duration": "3.000", "width": 1920, "height": 1080},
                {"codec_type": "audio", "duration": "3.035"},
            ]
        },
    )
    res_pass = vp.mux_and_verify(
        "/usr/bin/ffmpeg",
        "/usr/bin/ffprobe",
        [str(shot_path)],
        master_wav,
        concat_txt,
        out_mp4,
        "192k",
        expected_frames=90,
        expected_width=1920,
        expected_height=1080,
    )
    assert res_pass["maxAvDriftMs"] == 50.0
    assert res_pass["violations"] == []


# ---------------------------------------------------------------------------
# R-01: video_pipeline re-exports pure-stdlib render_worker_client
# ---------------------------------------------------------------------------


def test_video_pipeline_reexports_render_worker_client() -> None:
    assert vp.PersistentRenderWorker is rwc.PersistentRenderWorker
    assert vp.can_use_persistent_worker is rwc.can_use_persistent_worker
    assert vp.find_remotion_cmd is rwc.find_remotion_cmd
    assert vp.WORKER_HANDSHAKE_TIMEOUT_SEC == rwc.WORKER_HANDSHAKE_TIMEOUT_SEC
    assert vp.WORKER_JOB_TIMEOUT_SEC == rwc.WORKER_JOB_TIMEOUT_SEC


# ---------------------------------------------------------------------------
# R-02: cmd_concurrent tracks active_workers and force-closes on abort
# ---------------------------------------------------------------------------


def test_cmd_concurrent_force_closes_hung_active_workers_on_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "fps": 30,
        "shots": [
            {"id": "shot-01", "segments": ["a"]},
            {"id": "shot-02", "segments": ["b"]},
        ],
    }
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(manifest), "utf-8")

    in_job = threading.Event()
    unblock_job = threading.Event()
    force_closed: list[bool] = []
    state = _patch_concurrent_mocks(monkeypatch, tmp_path, fail_producer_shot="shot-02")
    orig_ensure_pcm = vm.ensure_raw_tts_with_pcm

    async def gated_ensure_pcm(*, out_raw: Path, **kwargs: Any) -> tuple[bool, np.ndarray | None]:
        sid = out_raw.name.split("_seg")[0]
        if sid == "shot-02":
            import asyncio
            await asyncio.to_thread(in_job.wait, 5.0)
        return await orig_ensure_pcm(out_raw=out_raw, **kwargs)

    monkeypatch.setattr(vm, "ensure_raw_tts_with_pcm", gated_ensure_pcm)

    class BlockingWorker:
        def __init__(self, *a: Any, **k: Any) -> None:
            state["workers_created"] += 1

        def run_job(self, payload: dict[str, Any], timeout_sec: float = 300.0) -> dict[str, Any]:
            in_job.set()
            unblock_job.wait(timeout=5.0)
            raise RuntimeError("force-closed")

        def close(self, *, force: bool = False) -> None:
            force_closed.append(force)
            unblock_job.set()
            state["workers_closed"] += 1

    monkeypatch.setattr(vp, "can_use_persistent_worker", lambda *a, **k: "/usr/bin/node")
    monkeypatch.setattr(vp, "PersistentRenderWorker", BlockingWorker)

    args = _make_concurrent_args(tmp_path, manifest_path, workers=1, no_persistent_browser=False)
    t0 = time.perf_counter()
    with pytest.raises(RuntimeError, match="TTS upstream exploded"):
        vp.cmd_concurrent(args)
    elapsed = time.perf_counter() - t0
    assert elapsed < 3.0, f"cmd_concurrent took {elapsed:.2f}s waiting on blocked worker"
    assert any(force_closed), f"Expected close(force=True) on hung worker, got {force_closed}"


# ---------------------------------------------------------------------------
# R-10: ensure_raw_tts_with_pcm single-decode & timeline chapters contract
# ---------------------------------------------------------------------------


def test_cmd_concurrent_reuses_pcm_and_emits_frame_accurate_chapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "title": "Demo Course",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "chapters": [
            {"id": "ch1", "title": "Chapter One", "color": "#3B82F6"},
            {"id": "ch2", "title": "Chapter Two", "color": "#10B981"},
        ],
        "shots": [
            {"id": "shot-01", "chapterId": "ch1", "segments": ["第一段"]},
            {"id": "shot-02", "chapterId": "ch2", "segments": ["第二段"]},
        ],
    }
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(manifest), "utf-8")

    _patch_concurrent_mocks(monkeypatch, tmp_path, rms_values=[-18.5, -18.4])
    decode_calls: list[Path] = []
    monkeypatch.setattr(
        vm,
        "decode_mono_f32",
        lambda p: (decode_calls.append(Path(p)), np.zeros(vm.SR // 2, dtype=np.float32))[1],
    )

    async def fake_ensure_with_pcm(*, out_raw: Path, **kwargs: Any) -> tuple[bool, np.ndarray | None]:
        out_raw.parent.mkdir(parents=True, exist_ok=True)
        out_raw.write_bytes(b"mp3")
        return True, np.zeros(vm.SR // 2, dtype=np.float32)

    monkeypatch.setattr(vm, "ensure_raw_tts_with_pcm", fake_ensure_with_pcm)

    args = _make_concurrent_args(tmp_path, manifest_path)
    vp.cmd_concurrent(args)

    # Newly synthesized clips returned PCM directly -> zero redundant decode_mono_f32 calls
    assert decode_calls == [], f"Expected 0 redundant MP3 decodes, got {decode_calls}"

    tl_out = json.loads(Path(args.timeline_out).read_text("utf-8"))
    ch1, ch2 = tl_out["chapters"]
    s1, s2 = tl_out["shots"]
    assert ch1["startFrame"] == 0
    assert ch1["durationInFrames"] == s1["durationInFrames"]
    assert ch1["endFrame"] == s1["durationInFrames"]
    assert ch1["shotCount"] == 1
    assert ch2["startFrame"] == s2["startFrame"]
    assert ch2["durationInFrames"] == s2["durationInFrames"]
    assert ch2["endFrame"] == s2["startFrame"] + s2["durationInFrames"]
    assert ch2["shotCount"] == 1


# ---------------------------------------------------------------------------
# R-29: cmd_concurrent fail-fast on unknown shot.chapterId before TTS
# ---------------------------------------------------------------------------


def test_cmd_concurrent_rejects_unknown_chapter_id_before_tts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "fps": 30,
        "chapters": [{"id": "ch1", "index": 1, "title": "Only Chapter"}],
        "shots": [
            {"id": "shot-01", "chapterId": "ch1", "segments": ["ok"]},
            {"id": "shot-02", "chapterId": "ch_missing", "segments": ["bad"]},
        ],
    }
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(manifest), "utf-8")

    state = _patch_concurrent_mocks(monkeypatch, tmp_path)
    args = _make_concurrent_args(tmp_path, manifest_path)
    with pytest.raises(ValueError, match="ch_missing"):
        vp.cmd_concurrent(args)
    assert state["synth_shots"] == [], "TTS should not be called when chapterId is invalid"


# ---------------------------------------------------------------------------
# R-31: mux_and_verify cleans up .tmp.mp4 on error or timeout
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc_to_raise",
    [
        subprocess.CalledProcessError(1, ["ffmpeg"]),
        subprocess.TimeoutExpired(["ffmpeg"], 300),
    ],
)
def test_mux_and_verify_cleans_up_tmp_mp4_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc_to_raise: Exception
) -> None:
    shot_path = tmp_path / "shot-01.mp4"
    shot_path.write_bytes(b"fake")
    master_wav = tmp_path / "master.wav"
    master_wav.write_bytes(b"fake")
    out_mp4 = tmp_path / "final.mp4"
    seen_tmp: list[Path] = []

    def failing_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        tmp_p = Path(cmd[-1])
        seen_tmp.append(tmp_p)
        tmp_p.write_bytes(b"\x00" * 4096)
        raise exc_to_raise

    monkeypatch.setattr(subprocess, "run", failing_run)
    with pytest.raises(type(exc_to_raise)):
        vp.mux_and_verify(
            "/usr/bin/ffmpeg",
            "/usr/bin/ffprobe",
            [str(shot_path)],
            master_wav,
            tmp_path / "concat.txt",
            out_mp4,
            "192k",
            expected_frames=90,
            expected_width=1920,
            expected_height=1080,
        )
    assert seen_tmp and not seen_tmp[0].exists(), ".tmp.mp4 should be cleaned up on ffmpeg failure/timeout"
    assert not list(tmp_path.glob("*.tmp.mp4"))
    assert not out_mp4.exists()


# ---------------------------------------------------------------------------
# R-32: _render_shot_with_retry backoff + jitter & worker restart before CLI
# ---------------------------------------------------------------------------


def test_render_shot_with_retry_worker_restarts_then_falls_back_to_cli_with_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda sec: sleeps.append(sec))

    worker_events: list[str] = []

    class FlakyWorker:
        def __init__(self, idx: int, succeed: bool = False) -> None:
            self.idx = idx
            self.succeed = succeed

        def run_job(self, payload: dict[str, Any], timeout_sec: float = 300.0) -> dict[str, Any]:
            worker_events.append(f"run:{self.idx}")
            if self.succeed:
                Path(payload["output"]).write_bytes(b"\x00" * 4096)
                return {"ok": True}
            raise RuntimeError(f"chromium crash #{self.idx}")

        def close(self, *, force: bool = False) -> None:
            worker_events.append(f"close:{self.idx}:force={force}")

    # Case 1: worker crashes once -> restarted worker succeeds without CLI fallback
    created_count = 0

    def factory_succeed() -> Any:
        nonlocal created_count
        created_count += 1
        return FlakyWorker(created_count, succeed=True)

    monkeypatch.setattr(vp, "verify_shot_mp4", lambda *a, **k: True)
    cli_called = False

    def cli_builder(p: Path) -> list[str]:
        nonlocal cli_called
        cli_called = True
        return ["remotion", "render", str(p)]

    res, returned_worker = vp._render_shot_with_retry(
        sid="shot-01",
        dur_f=30,
        sig="sig1",
        shots_cache_dir=tmp_path,
        force_all=False,
        force_set=set(),
        ffprobe_bin="/usr/bin/ffprobe",
        retries=2,
        worker_inst=FlakyWorker(0, succeed=False),
        worker_payload_base={"type": "render", "id": "shot-01"},
        cli_cmd_builder=cli_builder,
        project_dir=tmp_path,
        env={},
        worker_factory=factory_succeed,
        max_worker_restarts=2,
        retry_backoff_base=1.0,
    )
    assert res["attempts"] == 2
    assert returned_worker is not None
    assert not cli_called
    assert len(sleeps) == 1 and 1.0 <= sleeps[0] <= 1.25

    # Case 2: worker exceeds max_worker_restarts=2 -> falls back to CLI on attempt 4
    sleeps.clear()
    restarts = 0

    def factory_always_fail() -> Any:
        nonlocal restarts
        restarts += 1
        return FlakyWorker(10 + restarts, succeed=False)

    cli_runs: list[list[str]] = []

    def fake_cli_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cli_runs.append(cmd)
        Path(cmd[-1]).write_bytes(b"\x00" * 4096)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_cli_run)
    res2, returned_worker2 = vp._render_shot_with_retry(
        sid="shot-02",
        dur_f=30,
        sig="sig2",
        shots_cache_dir=tmp_path,
        force_all=False,
        force_set=set(),
        ffprobe_bin="/usr/bin/ffprobe",
        retries=3,
        worker_inst=FlakyWorker(10, succeed=False),
        worker_payload_base={"type": "render", "id": "shot-02"},
        cli_cmd_builder=lambda p: ["remotion", "render", str(p)],
        project_dir=tmp_path,
        env={},
        worker_factory=factory_always_fail,
        max_worker_restarts=2,
        retry_backoff_base=0.5,
    )
    assert restarts == 2
    assert len(cli_runs) == 1
    assert returned_worker2 is None
    assert res2["attempts"] == 4
    assert len(sleeps) == 3
    assert sleeps[1] > sleeps[0]


# ---------------------------------------------------------------------------
# R-34: _escape_ffmpeg_concat_path rejects newlines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_path", ["/tmp/a\nfile '/etc/passwd'", "/tmp/a\rb.mp4"])
def test_escape_ffmpeg_concat_path_rejects_newlines(bad_path: str) -> None:
    with pytest.raises(ValueError, match="newline"):
        vp._escape_ffmpeg_concat_path(bad_path)


# ---------------------------------------------------------------------------
# R-13: Real PersistentRenderWorker <-> real render_worker.mjs NDJSON E2E
# ---------------------------------------------------------------------------


def test_real_persistent_worker_ndjson_protocol_e2e(tmp_path: Path) -> None:
    node_bin = _resolve_node_bin()
    if not node_bin:
        pytest.skip("node executable not available")

    proj = tmp_path / "proj"
    renderer_dir = proj / "node_modules" / "@remotion" / "renderer"
    renderer_dir.mkdir(parents=True)
    (proj / "package.json").write_text(json.dumps({"name": "stub-proj"}), "utf-8")
    (renderer_dir / "package.json").write_text(
        json.dumps({"name": "@remotion/renderer", "main": "index.js"}), "utf-8"
    )
    (renderer_dir / "index.js").write_text(
        """
const fs = require('node:fs');
let openCount = 0;
let closeCount = 0;
module.exports = {
  async openBrowser() {
    openCount += 1;
    return {
      id: openCount,
      async close() { closeCount += 1; },
    };
  },
  async selectComposition({id}) {
    if (id === 'BadComp') throw new Error('missing composition');
    return {id, width: 320, height: 180, fps: 30, durationInFrames: 30};
  },
  async renderStill({output, frame}) {
    fs.writeFileSync(output, Buffer.from(`STILL:${frame}:${openCount}`));
  },
  async renderMedia({outputLocation, composition}) {
    fs.writeFileSync(outputLocation, Buffer.from(`MEDIA:${composition.id}:${openCount}`));
  },
};
""",
        "utf-8",
    )
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    out_mp4 = tmp_path / "shot01.mp4"
    out_png = tmp_path / "still01.png"

    with vp.PersistentRenderWorker(
        node_bin, proj, bundle_dir, os.environ.copy(), recycle_every=5, handshake_timeout_sec=10.0
    ) as worker:
        r1 = worker.run_job(
            {"type": "render", "id": "shot-01", "composition": "ShotRenderer", "output": str(out_mp4)},
            timeout_sec=10.0,
        )
        assert r1["ok"] is True
        assert out_mp4.read_text("utf-8") == "MEDIA:ShotRenderer:1"

        r2 = worker.run_job(
            {"type": "still", "id": "still-01", "composition": "ShotRenderer", "frame": 7, "output": str(out_png)},
            timeout_sec=10.0,
        )
        assert r2["ok"] is True
        assert out_png.read_text("utf-8") == "STILL:7:1"

        # Error resets browser, next job re-opens cleanly
        r_err = worker.run_job(
            {"type": "render", "id": "bad", "composition": "BadComp", "output": str(out_mp4)},
            timeout_sec=10.0,
        )
        assert r_err["ok"] is False
        assert "missing composition" in r_err["error"]

        r3 = worker.run_job(
            {"type": "render", "id": "shot-02", "composition": "ShotRenderer", "output": str(out_mp4)},
            timeout_sec=10.0,
        )
        assert r3["ok"] is True
        assert out_mp4.read_text("utf-8") == "MEDIA:ShotRenderer:2"

    assert worker.proc.poll() == 0


# ---------------------------------------------------------------------------
# R-18: Additional unit tests for >=95% coverage of video_pipeline.py
# ---------------------------------------------------------------------------


def test_find_bin_and_detect_default_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_pc_find_bin(name: str, extra_dirs: Any = None, project_dir: Any = None) -> str:
        seen["name"] = name
        seen["extra_dirs"] = extra_dirs
        if name == "missing-tool":
            raise FileNotFoundError("not found")
        return f"/usr/local/bin/{name}"

    monkeypatch.setattr(vp.pc, "find_bin", fake_pc_find_bin)
    assert vp.find_bin("node", [tmp_path / "bin"], project_dir=tmp_path) == "/usr/local/bin/node"
    assert str(tmp_path / "node_modules" / ".bin") in seen["extra_dirs"]
    with pytest.raises(RuntimeError, match="not found"):
        vp.find_bin("missing-tool")

    monkeypatch.setattr(vp.os, "cpu_count", lambda: 12)
    monkeypatch.setattr(vp.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(vp.platform, "machine", lambda: "arm64")
    assert vp.detect_default_pool() == (6, 2)

    monkeypatch.setattr(vp.platform, "system", lambda: "Linux")
    monkeypatch.setattr(vp.platform, "machine", lambda: "x86_64")
    assert vp.detect_default_pool() == (4, 2)


def test_parse_frame_rate_and_verify_shot_mp4_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert vp._parse_frame_rate(None) is None
    assert vp._parse_frame_rate("   ") is None
    assert vp._parse_frame_rate("30/0") is None
    assert vp._parse_frame_rate("29.97") == pytest.approx(29.97)
    assert vp._parse_frame_rate("60000/1001") == pytest.approx(59.94, abs=0.01)

    missing = tmp_path / "missing.mp4"
    assert vp.verify_shot_mp4("/usr/bin/ffprobe", missing, 30) is False

    tiny = tmp_path / "tiny.mp4"
    tiny.write_bytes(b"small")
    assert vp.verify_shot_mp4("/usr/bin/ffprobe", tiny, 30) is False

    ok_file = tmp_path / "ok.mp4"
    ok_file.write_bytes(b"\x00" * 2048)
    monkeypatch.setattr(vp, "ffprobe_json", lambda _b, _p: {"streams": []})
    assert vp.verify_shot_mp4("/usr/bin/ffprobe", ok_file, 30) is False


def test_mux_and_verify_missing_stream_and_violations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shot_p = tmp_path / "s1.mp4"
    shot_p.write_bytes(b"fake")
    wav_p = tmp_path / "m.wav"
    wav_p.write_bytes(b"fake")
    out_mp4 = tmp_path / "out.mp4"

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        Path(cmd[-1]).write_bytes(b"\x00" * 4096)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(vp, "ffprobe_json", lambda _b, _p: {"streams": [{"codec_type": "video"}]})
    with pytest.raises(RuntimeError, match="missing video or audio stream"):
        vp.mux_and_verify(
            "/usr/bin/ffmpeg", "/usr/bin/ffprobe", [str(shot_p)], wav_p,
            tmp_path / "c.txt", out_mp4, "192k", 90, 1920, 1080,
        )

    monkeypatch.setattr(
        vp,
        "ffprobe_json",
        lambda _b, _p: {
            "streams": [
                {"codec_type": "video", "nb_frames": "80", "duration": "3.0", "width": 1280, "height": 720},
                {"codec_type": "audio", "duration": "3.0"},
            ]
        },
    )
    res = vp.mux_and_verify(
        "/usr/bin/ffmpeg", "/usr/bin/ffprobe", [str(shot_p)], wav_p,
        tmp_path / "c.txt", out_mp4, "192k", 90, 1920, 1080,
    )
    issues = {v["issue"] for v in res["violations"]}
    assert "frame_count_mismatch" in issues
    assert "resolution_mismatch" in issues


def test_validate_fps_and_shots_and_open_persistent_worker_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(ValueError, match="non-empty"):
        vp._validate_fps_and_shots(30, [])
    with pytest.raises(ValueError, match="JSON object"):
        vp._validate_fps_and_shots(30, ["not-a-dict"])
    assert vp._validate_fps_and_shots(30, [{"segments": []}], allow_default_id=True) == ["shot-01"]

    assert vp._open_persistent_worker_or_fallback(None, tmp_path, tmp_path, {}, 12) is None

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("chrome launch failed")

    monkeypatch.setattr(vp, "PersistentRenderWorker", boom)
    assert vp._open_persistent_worker_or_fallback("/usr/bin/node", tmp_path, tmp_path, {}, 12) is None
    assert "falling back to CLI render" in capsys.readouterr().err


def test_render_shot_with_retry_cli_timeout_exhausted_and_force_shots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    # 1. CLI TimeoutExpired -> retries exhausted raises RuntimeError
    def timeout_run(*a: Any, **k: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=["remotion"], timeout=300)

    monkeypatch.setattr(subprocess, "run", timeout_run)
    with pytest.raises(RuntimeError, match="timed out after 300s"):
        vp._render_shot_with_retry(
            sid="shot-to",
            dur_f=30,
            sig="sig-to",
            shots_cache_dir=tmp_path,
            force_all=False,
            force_set=set(),
            ffprobe_bin="/usr/bin/ffprobe",
            retries=1,
            worker_inst=None,
            worker_payload_base={},
            cli_cmd_builder=lambda p: ["remotion", "render", str(p)],
            project_dir=tmp_path,
            env={},
            retry_backoff_base=0.1,
        )

    # 2. --force-shots bypasses valid cache
    dst = tmp_path / "shot-force.mp4"
    meta = tmp_path / "shot-force.meta"
    dst.write_bytes(b"\x00" * 4096)
    meta.write_text("sig-force", "utf-8")
    monkeypatch.setattr(vp, "verify_shot_mp4", lambda *a, **k: True)
    cli_calls = 0

    def ok_run(cmd: list[str], **k: Any) -> subprocess.CompletedProcess[str]:
        nonlocal cli_calls
        cli_calls += 1
        Path(cmd[-1]).write_bytes(b"\x00" * 4096)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", ok_run)
    res, _ = vp._render_shot_with_retry(
        sid="shot-force",
        dur_f=30,
        sig="sig-force",
        shots_cache_dir=tmp_path,
        force_all=False,
        force_set={"shot-force"},
        ffprobe_bin="/usr/bin/ffprobe",
        retries=0,
        worker_inst=None,
        worker_payload_base={},
        cli_cmd_builder=lambda p: ["remotion", "render", str(p)],
        project_dir=tmp_path,
        env={},
    )
    assert res["cached"] is False
    assert cli_calls == 1


def test_cmd_render_shots_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Missing timeline file
    with pytest.raises(FileNotFoundError):
        vp.cmd_render_shots(_make_render_shots_args(tmp_path, tmp_path / "nope.json"))

    tl = {
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "totalFrames": 30,
        "totalDurationSec": 1.0,
        "chapters": [{"id": "ch1", "index": 1, "title": "Ch1"}],
        "shots": [{"id": "shot-01", "chapterId": "ch1", "startFrame": 0, "durationInFrames": 30, "segments": []}],
    }
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(tl), "utf-8")

    monkeypatch.setattr(vp, "find_remotion_cmd", lambda *a, **k: ["remotion"])
    monkeypatch.setattr(vp, "find_bin", lambda name, *a, **k: f"/usr/bin/{name}")

    # 2. Insufficient disk space
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(100, 99, 1))
    with pytest.raises(RuntimeError, match="Insufficient free disk space"):
        vp.cmd_render_shots(_make_render_shots_args(tmp_path, tl_path))

    # 3. Fallback storyboard styleDimensions + prebuilt master_wav + violations sys.exit(1)
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(10**11, 0, 10**11))
    sb_fallback = tmp_path / "src" / "data" / "storyboard.json"
    sb_fallback.parent.mkdir(parents=True, exist_ok=True)
    sb_fallback.write_text("{broken json", "utf-8")

    prebuilt_wav = tmp_path / "prebuilt.wav"
    prebuilt_wav.write_bytes(b"RIFF")
    bundle_dir = tmp_path / "cache" / "bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "index.js").write_text("ok", "utf-8")

    def fake_run(cmd: list[str], **k: Any) -> subprocess.CompletedProcess[str]:
        target = Path(cmd[4]) if "render" in cmd else Path(cmd[-1])
        target.write_bytes(b"\x00" * 4096)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_probe(_b: str, path: Path) -> dict[str, Any]:
        # Introduce A/V drift violation on final.mp4
        a_dur = "2.5" if path.name == "final.mp4" else "1.0"
        return {
            "streams": [
                {"codec_type": "video", "nb_frames": "30", "r_frame_rate": "30/1", "duration": "1.0", "width": 1920, "height": 1080},
                {"codec_type": "audio", "duration": a_dur},
            ]
        }

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(vp, "ffprobe_json", fake_probe)

    args = _make_render_shots_args(
        tmp_path, tl_path, skip_bundle=True, master_wav=str(prebuilt_wav), target_lufs=0.0
    )
    with pytest.raises(SystemExit) as exc_info:
        vp.cmd_render_shots(args)
    assert exc_info.value.code == 1


def test_cmd_concurrent_edge_cases_bundle_error_disk_space_and_violations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "fps": 30,
        "chapters": [{"id": "ch1", "index": 1, "title": "Ch1"}],
        "shots": [
            {
                "id": "shot-01",
                "chapterId": "ch1",
                "segments": [
                    {"text": "第一句", "focus": "code", "emphasis": "key", "pauseAfterSec": 0.1},
                    {"text": "第二句", "emphasis": "key"},
                ],
            }
        ],
    }
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(manifest), "utf-8")

    _patch_concurrent_mocks(monkeypatch, tmp_path, rms_values=[-18.5, -14.0])

    # 1. Insufficient disk space
    orig_disk_usage = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(100, 99, 1))
    with pytest.raises(RuntimeError, match="Insufficient free disk space"):
        vp.cmd_concurrent(_make_concurrent_args(tmp_path, manifest_path))
    monkeypatch.setattr(shutil, "disk_usage", orig_disk_usage)

    # 2. RMS spread violation -> sys.exit(1)
    args = _make_concurrent_args(tmp_path, manifest_path, max_rms_spread=0.5)
    with pytest.raises(SystemExit) as exc_info:
        vp.cmd_concurrent(args)
    assert exc_info.value.code == 1

    # 3. Bundler failure raises RuntimeError
    def fail_bundle(cmd: list[str], **k: Any) -> subprocess.CompletedProcess[str]:
        if "bundle" in cmd:
            raise subprocess.CalledProcessError(1, cmd)
        Path(cmd[-1]).write_bytes(b"\x00" * 4096)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fail_bundle)
    with pytest.raises(RuntimeError):
        vp.cmd_concurrent(_make_concurrent_args(tmp_path, manifest_path, skip_bundle=False))


def test_build_parser_shared_options_and_main_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parser = vp.build_parser()

    c_args = parser.parse_args(["concurrent", "--output", "out.mp4", "--report", "rep.json"])
    assert c_args.command == "concurrent"
    assert c_args.cache_dir == "out/.stream_cache"
    assert c_args.target_lufs == -14.0
    assert c_args.retries == 2

    r_args = parser.parse_args(
        ["render-shots", "--composition", "Main", "--output", "out.mp4", "--report", "rep.json"]
    )
    assert r_args.command == "render-shots"
    assert r_args.cache_dir == "out/.render_cache"
    assert r_args.target_lufs == -14.0
    assert r_args.retries == 2

    called: list[str] = []
    monkeypatch.setattr(vp, "cmd_concurrent", lambda _a: called.append("concurrent"))
    monkeypatch.setattr(vp, "cmd_render_shots", lambda _a: called.append("render-shots"))

    monkeypatch.setattr(sys, "argv", ["video_pipeline.py", "concurrent", "--output", "a.mp4", "--report", "r.json"])
    vp.main()
    monkeypatch.setattr(
        sys, "argv", ["video_pipeline.py", "render-shots", "--composition", "C", "--output", "a.mp4", "--report", "r.json"]
    )
    vp.main()
    assert called == ["concurrent", "render-shots"]

    def explode(_a: Any) -> None:
        raise RuntimeError("boom-main")

    monkeypatch.setattr(vp, "cmd_concurrent", explode)
    monkeypatch.setattr(sys, "argv", ["video_pipeline.py", "concurrent", "--output", "a.mp4", "--report", "r.json"])
    with pytest.raises(SystemExit) as exc_info:
        vp.main()
    assert exc_info.value.code == 1
    assert "boom-main" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# W2-B Hardening TDD Suite (R-01, R-06, R-07, R-08, R-11, R-13, R-17, R-26, R-28, R-31)
# ---------------------------------------------------------------------------


def test_r01_resolve_node_bin_no_personal_path_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    import inspect

    monkeypatch.delenv("REMOTION_NODE_REF", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert _resolve_node_bin() is None
    fn_src = inspect.getsource(_resolve_node_bin)
    assert "/Users/" not in fn_src
    assert "hibot_engine" not in fn_src


def test_r06_render_shot_with_retry_respects_abort_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Pre-set abort_event aborts immediately without running CLI or worker_factory
    abort_ev = threading.Event()
    abort_ev.set()
    factory_called = False
    cli_called = False

    def bad_factory() -> Any:
        nonlocal factory_called
        factory_called = True
        return None

    def bad_run(*a: Any, **k: Any) -> Any:
        nonlocal cli_called
        cli_called = True
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(subprocess, "run", bad_run)
    with pytest.raises(RuntimeError, match="abort"):
        vp._render_shot_with_retry(
            sid="shot-abort-1",
            dur_f=30,
            sig="sig-a1",
            shots_cache_dir=tmp_path,
            force_all=False,
            force_set=set(),
            ffprobe_bin="/usr/bin/ffprobe",
            retries=2,
            worker_inst=None,
            worker_payload_base={},
            cli_cmd_builder=lambda p: ["remotion", "render", str(p)],
            project_dir=tmp_path,
            env={},
            worker_factory=bad_factory,
            abort_event=abort_ev,
        )
    assert not factory_called
    assert not cli_called

    # 2. Setting abort_event during retry backoff wakes up immediately and skips worker respawn
    abort_ev2 = threading.Event()
    respawn_calls = 0

    class CrashWorker:
        def run_job(self, payload: dict[str, Any], timeout_sec: float = 300.0) -> dict[str, Any]:
            # Signal abort while failing so backoff wait should wake up immediately
            threading.Timer(0.05, abort_ev2.set).start()
            raise RuntimeError("boom")

        def close(self, *, force: bool = False) -> None:
            pass

    def tracking_factory() -> Any:
        nonlocal respawn_calls
        respawn_calls += 1
        return CrashWorker()

    t0 = time.perf_counter()
    with pytest.raises(RuntimeError):
        vp._render_shot_with_retry(
            sid="shot-abort-2",
            dur_f=30,
            sig="sig-a2",
            shots_cache_dir=tmp_path,
            force_all=False,
            force_set=set(),
            ffprobe_bin="/usr/bin/ffprobe",
            retries=2,
            worker_inst=CrashWorker(),
            worker_payload_base={"type": "render", "id": "shot-abort-2"},
            cli_cmd_builder=lambda p: ["remotion", "render", str(p)],
            project_dir=tmp_path,
            env={},
            worker_factory=tracking_factory,
            retry_backoff_base=10.0,
            abort_event=abort_ev2,
        )
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.5, f"Expected abort_event.wait to wake quickly, took {elapsed:.2f}s"


def test_r06_concurrent_abort_during_worker_handshake_force_closes_new_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "fps": 30,
        "shots": [
            {"id": "shot-01", "segments": ["a"]},
            {"id": "shot-02", "segments": ["b"]},
        ],
    }
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(manifest), "utf-8")

    handshake_entered = threading.Event()
    release_handshake = threading.Event()
    force_closed: list[bool] = []
    _patch_concurrent_mocks(monkeypatch, tmp_path, fail_producer_shot="shot-01")
    orig_ensure_pcm = vm.ensure_raw_tts_with_pcm

    async def gated_ensure(*, out_raw: Path, **kwargs: Any) -> tuple[bool, np.ndarray | None]:
        import asyncio
        await asyncio.to_thread(handshake_entered.wait, 3.0)
        # Release handshake slightly after producer raises so abort_event is already set
        threading.Timer(0.05, release_handshake.set).start()
        return await orig_ensure_pcm(out_raw=out_raw, **kwargs)

    monkeypatch.setattr(vm, "ensure_raw_tts_with_pcm", gated_ensure)

    class SlowHandshakeWorker:
        def __init__(self, *a: Any, **k: Any) -> None:
            handshake_entered.set()
            release_handshake.wait(timeout=3.0)

        def run_job(self, payload: dict[str, Any], timeout_sec: float = 300.0) -> dict[str, Any]:
            raise AssertionError("run_job should never be called after abort")

        def close(self, *, force: bool = False) -> None:
            force_closed.append(force)

    monkeypatch.setattr(vp, "can_use_persistent_worker", lambda *a, **k: "/usr/bin/node")
    monkeypatch.setattr(vp, "PersistentRenderWorker", SlowHandshakeWorker)

    args = _make_concurrent_args(tmp_path, manifest_path, workers=1, no_persistent_browser=False)
    with pytest.raises(RuntimeError, match="TTS upstream exploded"):
        vp.cmd_concurrent(args)

    assert any(force_closed), f"Worker spawned during abort handshake must be force-closed, got {force_closed}"


def test_r07_cmd_render_shots_force_closes_active_workers_on_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tl = {
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "totalFrames": 60,
        "totalDurationSec": 2.0,
        "chapters": [{"id": "ch1", "index": 1, "title": "Ch1"}],
        "shots": [
            {"id": "shot-01", "chapterId": "ch1", "startFrame": 0, "durationInFrames": 30, "segments": []},
            {"id": "shot-02", "chapterId": "ch1", "startFrame": 30, "durationInFrames": 30, "segments": []},
        ],
    }
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(tl), "utf-8")

    bundle_dir = tmp_path / "cache" / "bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / "index.js").write_text("ok", "utf-8")

    w1_in_job = threading.Event()
    w1_unblock = threading.Event()
    force_closed: list[bool] = []

    class TrackingWorker:
        def run_job(self, payload: dict[str, Any], timeout_sec: float = 300.0) -> dict[str, Any]:
            if payload["id"] == "shot-01":
                w1_in_job.set()
                w1_unblock.wait(timeout=5.0)
                raise RuntimeError("force-closed")
            w1_in_job.wait(timeout=3.0)
            raise KeyboardInterrupt("user cancelled")

        def close(self, *, force: bool = False) -> None:
            force_closed.append(force)
            w1_unblock.set()

    monkeypatch.setattr(vp, "find_remotion_cmd", lambda *a, **k: ["remotion"])
    monkeypatch.setattr(vp, "find_bin", lambda name, *a, **k: f"/usr/bin/{name}")
    monkeypatch.setattr(vp, "can_use_persistent_worker", lambda *a, **k: "/usr/bin/node")
    monkeypatch.setattr(vp, "PersistentRenderWorker", lambda *a, **k: TrackingWorker())

    args = _make_render_shots_args(
        tmp_path, tl_path, workers=2, skip_bundle=True, no_persistent_browser=False, retries=0
    )
    t0 = time.perf_counter()
    with pytest.raises(KeyboardInterrupt):
        vp.cmd_render_shots(args)
    elapsed = time.perf_counter() - t0
    assert elapsed < 3.0, f"cmd_render_shots took {elapsed:.2f}s waiting on blocked worker"
    assert any(force_closed), f"Expected close(force=True) on hung worker in cmd_render_shots, got {force_closed}"


def test_r08_render_worker_mjs_has_timed_close_and_global_rejection_handlers() -> None:
    src = (SCRIPTS_DIR / "render_worker.mjs").read_text("utf-8")
    assert "function closeBrowserWithTimeout" in src
    assert "unhandledRejection" in src
    assert "uncaughtException" in src
    assert ".catch(" in src
    # No untimed direct `await browser.close(` calls left
    assert "await browser.close(" not in src


def test_r11_build_tool_env_and_windows_remotion_cmd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vp_src = (SCRIPTS_DIR / "video_pipeline.py").read_text("utf-8")
    assert "pc.build_tool_env(" in vp_src
    assert "/opt/homebrew/bin:/usr/local/bin:" not in vp_src

    bin_dir = tmp_path / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    remotion_cmd = bin_dir / "remotion.cmd"
    remotion_cmd.write_text("@echo off\n", "utf-8")

    monkeypatch.setattr(rwc.sys, "platform", "win32")
    assert rwc.find_remotion_cmd(tmp_path) == [str(remotion_cmd)]


@pytest.mark.parametrize(
    "bad_shots",
    [
        [{"id": "shot-empty", "segments": []}],
        [{"id": "shot-missing-seg"}],
        [{"id": "shot-bad-type", "segments": [123]}],
        [{"id": "shot-bad-dict", "segments": [{"noText": True}]}],
    ],
)
def test_r13_cmd_concurrent_rejects_empty_or_invalid_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_shots: list[dict[str, Any]]
) -> None:
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps({"fps": 30, "shots": bad_shots}), "utf-8")
    monkeypatch.setattr(vp, "find_remotion_cmd", lambda *a, **k: ["remotion"])
    monkeypatch.setattr(vp, "find_bin", lambda name, *a, **k: f"/usr/bin/{name}")
    args = _make_concurrent_args(tmp_path, manifest_path)
    with pytest.raises(ValueError, match=bad_shots[0]["id"]):
        vp.cmd_concurrent(args)


@pytest.mark.parametrize(
    "bad_shot",
    [
        {"id": "shot-neg-start", "startFrame": -1, "durationInFrames": 30},
        {"id": "shot-zero-dur", "startFrame": 0, "durationInFrames": 0},
        {"id": "shot-neg-dur", "startFrame": 0, "durationInFrames": -5},
        {"id": "shot-bool-dur", "startFrame": 0, "durationInFrames": True},
    ],
)
def test_r13_cmd_render_shots_rejects_invalid_frame_bounds(
    tmp_path: Path, bad_shot: dict[str, Any]
) -> None:
    tl = {"fps": 30, "totalFrames": 30, "totalDurationSec": 1.0, "shots": [bad_shot]}
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(tl), "utf-8")
    with pytest.raises(ValueError, match=bad_shot["id"]):
        vp.cmd_render_shots(_make_render_shots_args(tmp_path, tl_path))


@pytest.mark.skipif(os.name != "posix", reason="POSIX process group cleanup test")
def test_r17_persistent_worker_close_thread_safe_and_kills_surviving_pgid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grandchild_pid_file = tmp_path / "grandchild.pid"
    _write_fake_worker(
        tmp_path,
        (
            "import json, subprocess, sys\n"
            f"gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(grandchild_pid_file)!r}, 'w').write(str(gc.pid))\n"
            "sys.stdout.write(json.dumps({'ready': True}) + '\\n')\n"
            "sys.stdout.flush()\n"
            "# Main worker exits immediately while grandchild stays alive in same process group\n"
            "sys.exit(0)\n"
        ),
    )
    monkeypatch.setattr(rwc, "SCRIPTS_DIR", tmp_path)

    worker = rwc.PersistentRenderWorker(
        sys.executable, tmp_path, tmp_path, os.environ.copy(), handshake_timeout_sec=5.0
    )
    assert hasattr(worker, "_close_lock")
    assert hasattr(worker, "_closed")
    assert worker._pgid == worker.proc.pid

    # Wait for main worker to exit while grandchild is still alive
    worker.proc.wait(timeout=3.0)
    assert worker.proc.poll() is not None
    gc_pid = int(grandchild_pid_file.read_text("utf-8").strip())
    # Confirm grandchild is alive before close()
    os.kill(gc_pid, 0)

    # Concurrent close() calls must be thread-safe and kill the surviving grandchild in _pgid
    threads = [threading.Thread(target=lambda: worker.close(force=True)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert worker._closed is True
    # Give OS a moment to reap grandchild
    deadline = time.monotonic() + 2.0
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(gc_pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
            break
    assert not alive, f"Grandchild pid {gc_pid} survived PersistentRenderWorker.close(force=True)"


def test_r26_tmp_mp4_filenames_include_pid_and_unique_hex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_mux_tmps: list[str] = []
    seen_shot_tmps: list[str] = []
    pid_str = str(os.getpid())

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        out_p = Path(cmd[-1])
        if "render" in cmd:
            seen_shot_tmps.append(out_p.name)
        else:
            seen_mux_tmps.append(out_p.name)
        out_p.write_bytes(b"\x00" * 4096)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(vp, "verify_shot_mp4", lambda *a, **k: True)
    monkeypatch.setattr(
        vp,
        "ffprobe_json",
        lambda _b, _p: {
            "streams": [
                {"codec_type": "video", "nb_frames": "30", "duration": "1.0", "width": 1920, "height": 1080},
                {"codec_type": "audio", "duration": "1.0"},
            ]
        },
    )

    for _ in range(2):
        vp._render_shot_with_retry(
            sid="shot-u",
            dur_f=30,
            sig="sig-u",
            shots_cache_dir=tmp_path,
            force_all=True,
            force_set=set(),
            ffprobe_bin="/usr/bin/ffprobe",
            retries=0,
            worker_inst=None,
            worker_payload_base={},
            cli_cmd_builder=lambda p: ["remotion", "render", str(p)],
            project_dir=tmp_path,
            env={},
        )
        shot_p = tmp_path / "shot-u.mp4"
        wav_p = tmp_path / "master.wav"
        wav_p.write_bytes(b"RIFF")
        vp.mux_and_verify(
            "/usr/bin/ffmpeg",
            "/usr/bin/ffprobe",
            [str(shot_p)],
            wav_p,
            tmp_path / "concat.txt",
            tmp_path / "out.mp4",
            "192k",
            30,
            1920,
            1080,
        )

    pat = re.compile(rf"\.{pid_str}\.[0-9a-f]{{8}}\.tmp\.mp4$")
    assert len(seen_shot_tmps) == 2 and seen_shot_tmps[0] != seen_shot_tmps[1]
    assert all(pat.search(n) for n in seen_shot_tmps), f"Unexpected shot tmp names: {seen_shot_tmps}"
    assert len(seen_mux_tmps) == 2 and seen_mux_tmps[0] != seen_mux_tmps[1]
    assert all(pat.search(n) for n in seen_mux_tmps), f"Unexpected mux tmp names: {seen_mux_tmps}"


def test_r28_main_prints_exception_class_and_optional_debug_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(_a: Any) -> None:
        raise ValueError("bad-arg-value")

    monkeypatch.setattr(vp, "cmd_concurrent", boom)
    monkeypatch.setattr(sys, "argv", ["video_pipeline.py", "concurrent", "--output", "a.mp4", "--report", "r.json"])

    monkeypatch.delenv("DEBUG", raising=False)
    with pytest.raises(SystemExit) as exc1:
        vp.main()
    assert exc1.value.code == 1
    err1 = capsys.readouterr().err
    assert "ERROR (ValueError): bad-arg-value" in err1
    assert "Traceback" not in err1

    monkeypatch.setenv("DEBUG", "1")
    with pytest.raises(SystemExit) as exc2:
        vp.main()
    assert exc2.value.code == 1
    err2 = capsys.readouterr().err
    assert "ERROR (ValueError): bad-arg-value" in err2
    assert "Traceback (most recent call last):" in err2


def test_r31_concurrent_persistent_worker_e2e_success_and_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "title": "Persistent E2E",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "chapters": [
            {"id": "ch1", "index": 1, "title": "Intro"},
            {"id": "ch2", "index": 2, "title": "Core"},
        ],
        "shots": [
            {"id": "shot-01", "chapterId": "ch1", "segments": ["第一句"]},
            {"id": "shot-02", "chapterId": "ch1", "segments": ["第二句"]},
            {"id": "shot-03", "chapterId": "ch2", "segments": ["第三句"]},
            {"id": "shot-04", "chapterId": "ch2", "segments": ["第四句"]},
        ],
    }
    manifest_path = tmp_path / "storyboard.json"
    manifest_path.write_text(json.dumps(manifest), "utf-8")

    # --- 1. Success path with 2 persistent stub workers ---
    _patch_concurrent_mocks(monkeypatch, tmp_path, rms_values=[-18.5] * 4)
    jobs_rendered: list[str] = []
    workers_created = 0
    workers_closed = 0
    lock = threading.Lock()

    class StubPersistentWorker:
        def __init__(self, *a: Any, **k: Any) -> None:
            nonlocal workers_created
            with lock:
                workers_created += 1

        def run_job(self, payload: dict[str, Any], timeout_sec: float = 300.0) -> dict[str, Any]:
            Path(payload["output"]).write_bytes(b"\x00" * 4096)
            with lock:
                jobs_rendered.append(str(payload["id"]))
            return {"ok": True, "id": payload["id"]}

        def close(self, *, force: bool = False) -> None:
            nonlocal workers_closed
            with lock:
                workers_closed += 1

    monkeypatch.setattr(vp, "can_use_persistent_worker", lambda *a, **k: "/usr/bin/node")
    monkeypatch.setattr(vp, "PersistentRenderWorker", StubPersistentWorker)

    args_ok = _make_concurrent_args(
        tmp_path, manifest_path, workers=2, no_persistent_browser=False, retries=0
    )
    vp.cmd_concurrent(args_ok)

    assert sorted(jobs_rendered) == ["shot-01", "shot-02", "shot-03", "shot-04"]
    assert workers_created == 2
    assert workers_closed == workers_created
    report = json.loads(Path(args_ok.report).read_text("utf-8"))
    assert report["passed"] is True
    assert len(report["renderResults"]) == 4

    # --- 2. Abort path: worker fails on shot-02 -> all active workers closed ---
    tmp_abort = tmp_path / "abort_run"
    tmp_abort.mkdir()
    manifest_abort = tmp_abort / "storyboard.json"
    manifest_abort.write_text(json.dumps(manifest), "utf-8")
    _patch_concurrent_mocks(monkeypatch, tmp_abort, rms_values=[-18.5] * 4)

    abort_created = 0
    abort_closed = 0

    class FailingPersistentWorker:
        def __init__(self, *a: Any, **k: Any) -> None:
            nonlocal abort_created
            with lock:
                abort_created += 1

        def run_job(self, payload: dict[str, Any], timeout_sec: float = 300.0) -> dict[str, Any]:
            if payload["id"] == "shot-02":
                return {"ok": False, "error": "simulated render failure"}
            Path(payload["output"]).write_bytes(b"\x00" * 4096)
            return {"ok": True, "id": payload["id"]}

        def close(self, *, force: bool = False) -> None:
            nonlocal abort_closed
            with lock:
                abort_closed += 1

    monkeypatch.setattr(vp, "can_use_persistent_worker", lambda *a, **k: "/usr/bin/node")
    monkeypatch.setattr(vp, "PersistentRenderWorker", FailingPersistentWorker)

    args_abort = _make_concurrent_args(
        tmp_abort, manifest_abort, workers=2, no_persistent_browser=False, retries=0
    )
    with pytest.raises(RuntimeError, match="shot-02"):
        vp.cmd_concurrent(args_abort)
    assert abort_created >= 1
    assert abort_closed == abort_created


def test_concurrent_producer_waits_for_bundle_when_audio_dir_inside_public(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When audio_dir is under project_dir/public and skip_bundle=False, producer waits for bundle_ready to prevent ENOENT copyDir races."""
    proj = tmp_path / "proj"
    (proj / "public" / "audio").mkdir(parents=True)
    sb_path = proj / "storyboard.json"
    sb_path.write_text(
        json.dumps(
            {
                "title": "Race Guard Test",
                "fps": 30,
                "chapters": [{"id": "ch1", "index": 1, "title": "Ch1"}],
                "shots": [
                    {
                        "id": "shot-01",
                        "index": 1,
                        "chapterId": "ch1",
                        "title": "Shot 1",
                        "segments": ["测试音频与打包并发防竞态。"],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    events: list[str] = []

    def fake_subprocess_run(cmd: list[str], **kwargs: Any) -> Any:
        if "bundle" in cmd:
            time.sleep(0.15)
            out_dir = Path(cmd[cmd.index("--out-dir") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "index.html").write_text("<html></html>", encoding="utf-8")
            events.append("bundle_done")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    async def fake_ensure_raw(**kwargs: Any) -> tuple[bool, Any]:
        events.append("audio_start")
        raise RuntimeError("stop_after_order_check")

    monkeypatch.setattr(vp.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(vp, "find_remotion_cmd", lambda p, e: ["remotion"])
    monkeypatch.setattr(vp.pc, "find_bin", lambda name, **kw: f"/usr/bin/{name}")
    monkeypatch.setattr(vp.vm, "ensure_raw_tts_with_pcm", fake_ensure_raw)

    args = vp.build_parser().parse_args([
        "concurrent",
        "--project-dir", str(proj),
        "--manifest", str(sb_path),
        "--audio-dir", str(proj / "public" / "audio"),
        "--cache-dir", str(proj / "out" / ".cache"),
        "--output", str(proj / "out" / "out.mp4"),
        "--report", str(proj / "out" / "report.json"),
        "--no-persistent-browser",
    ])
    with pytest.raises(RuntimeError, match="stop_after_order_check"):
        vp.cmd_concurrent(args)

    assert events == ["bundle_done", "audio_start"], f"Expected bundle_done before audio_start, got {events}"
