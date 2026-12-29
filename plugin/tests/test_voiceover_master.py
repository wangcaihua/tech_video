"""Comprehensive unit tests for voiceover_master.py (TDD Red -> Green)."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import io
import json
import os
import stat
import subprocess
import sys
import urllib.error
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np
import pytest
import soundfile as sf

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "skills" / "tech-video-production" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import voiceover_master as vm  # noqa: E402


# ---------------------------------------------------------------------------
# Synthetic audio helpers
# ---------------------------------------------------------------------------


def make_sine(
    duration_sec: float = 1.5,
    freq_hz: float = 440.0,
    amp: float = 0.25,
    sr: int = vm.SR,
) -> np.ndarray:
    t = np.arange(int(round(duration_sec * sr)), dtype=np.float32) / np.float32(sr)
    return (amp * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)


def make_speech_like(
    duration_sec: float = 1.5,
    amp_first: float = 0.30,
    amp_second: float = 0.30,
    pad_head_sec: float = 0.2,
    pad_tail_sec: float = 0.2,
    sr: int = vm.SR,
) -> np.ndarray:
    """Synthetic speech-like tone with silent head/tail padding and configurable 1st/2nd half amplitude."""
    n_active = int(round(duration_sec * sr))
    mid = n_active // 2
    t1 = np.arange(mid, dtype=np.float32) / np.float32(sr)
    t2 = np.arange(n_active - mid, dtype=np.float32) / np.float32(sr)
    s1 = (amp_first * np.sin(2.0 * np.pi * 220.0 * t1)).astype(np.float32)
    s2 = (amp_second * np.sin(2.0 * np.pi * 260.0 * t2)).astype(np.float32)
    head = np.zeros(int(round(pad_head_sec * sr)), dtype=np.float32)
    tail = np.zeros(int(round(pad_tail_sec * sr)), dtype=np.float32)
    return np.concatenate([head, s1, s2, tail])


def write_wav_bytes(samples: np.ndarray, sr: int = vm.SR) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, samples, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class FakeTTSProvider(vm.TTSProvider):
    """Deterministic mock TTS provider emitting valid 24 kHz WAV bytes (>1000 bytes)."""

    name = "fake"

    def __init__(self, duration_sec: float = 1.5, amp: float = 0.25, fail_effects: list[Exception] | None = None) -> None:
        self.duration_sec = duration_sec
        self.amp = amp
        self.fail_effects = list(fail_effects or [])
        self.calls: list[dict[str, Any]] = []

    async def synthesize_to_file(self, text: str, voice: str, rate: str, out_path: Path) -> None:
        self.calls.append({"text": text, "voice": voice, "rate": rate, "out_path": out_path})
        if self.fail_effects:
            exc = self.fail_effects.pop(0)
            raise exc
        wave = make_speech_like(duration_sec=self.duration_sec, amp_first=self.amp, amp_second=self.amp)
        out_path.write_bytes(write_wav_bytes(wave))


# ---------------------------------------------------------------------------
# P2-6 & P2-18 & P2-12: Lazy imports, PEP 723 upper bounds, legacy naming
# ---------------------------------------------------------------------------


def test_lazy_imports_do_not_load_edge_tts_or_scipy_signal_at_import() -> None:
    """Importing voiceover_master in a fresh subprocess must not eagerly import edge_tts or scipy.signal."""
    code = (
        f"import sys; sys.path.insert(0, {str(SCRIPTS_DIR)!r}); "
        "import voiceover_master; "
        "loaded = [m for m in ('edge_tts', 'scipy.signal') if m in sys.modules]; "
        "print(','.join(loaded))"
    )
    out = subprocess.check_output([sys.executable, "-c", code], text=True).strip()
    assert out == "", f"Heavy modules eagerly imported at top-level: {out}"


def test_plugin_pyproject_dependencies_have_upper_bounds() -> None:
    import tomllib

    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text("utf-8"))
    deps = data["project"]["dependencies"]
    assert len(deps) >= 6
    for dep in deps:
        assert "<" in dep, f"Dependency missing upper bound: {dep}"


def test_no_legacy_tts_voiceover_mastering_name_in_script() -> None:
    src = Path(vm.__file__).read_text("utf-8")
    assert "tts-voiceover-mastering" not in src
    assert "tts_voiceover_mastering" not in src


# ---------------------------------------------------------------------------
# Normalization & pronunciation dict
# ---------------------------------------------------------------------------


def test_normalize_for_tts_and_polyphone_longest_match(tmp_path: Path) -> None:
    extra = tmp_path / "extra_dict.json"
    extra.write_text(
        json.dumps({"_comment": "ignored", "重": "虫", "重复": "崇复", "重排": "崇排"}, ensure_ascii=False),
        encoding="utf-8",
    )
    rules = vm.load_pronunciation_dict(str(extra), {"自定义词": "自定意词"})
    # Longest key must match before single-char substring
    out = vm.normalize_for_tts("重复执行重排，自定义词和 foo-bar-baz", rules)
    assert "崇复" in out
    assert "崇排" in out
    assert "自定意词" in out
    assert "foo bar baz" in out


# ---------------------------------------------------------------------------
# P1-2: EdgeTTSProvider timeout & ffmpeg fallback timeout
# ---------------------------------------------------------------------------


def test_edge_tts_provider_enforces_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class HangingCommunicate:
        def __init__(self, text: str, voice: str, rate: str) -> None:
            pass

        async def save(self, path: str) -> None:
            await asyncio.sleep(5.0)

    fake_edge_mod = mock.MagicMock()
    fake_edge_mod.Communicate = HangingCommunicate
    monkeypatch.setitem(sys.modules, "edge_tts", fake_edge_mod)

    provider = vm.EdgeTTSProvider(timeout=0.05)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(provider.synthesize_to_file("测试", "zh-CN-YunxiNeural", "+0%", tmp_path / "out.mp3"))


def test_decode_mono_f32_ffmpeg_fallback_passes_timeout_and_collects_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_file = tmp_path / "corrupt.m4a"
    bad_file.write_bytes(b"not-a-valid-audio-file")

    captured_kwargs: dict[str, Any] = {}

    def fake_check_output(cmd: list[str], **kwargs: Any) -> bytes:
        captured_kwargs.update(kwargs)
        raise subprocess.CalledProcessError(1, cmd, output=b"ffmpeg decode error")

    monkeypatch.setattr(vm, "find_ffmpeg_optional", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(subprocess, "check_output", fake_check_output)

    with pytest.raises(RuntimeError) as exc_info:
        vm.decode_mono_f32(bad_file)

    assert captured_kwargs.get("timeout") == 120
    msg = str(exc_info.value)
    # Must include error diagnostics from decoders rather than swallowing silently
    assert "soundfile" in msg.lower()
    assert "ffmpeg" in msg.lower()


# ---------------------------------------------------------------------------
# P1-6: AzureSpeechTTSProvider SSML/XML injection protection
# ---------------------------------------------------------------------------


def test_azure_tts_escapes_xml_attributes_and_body_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_body: list[bytes] = []

    class FakeResp:
        def __enter__(self) -> "FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def read(self) -> bytes:
            return b"FAKE_MP3" * 200

    def fake_urlopen(req: Any, timeout: float = 60) -> FakeResp:
        captured_body.append(req.data)
        return FakeResp()

    monkeypatch.setattr(vm.urllib.request, "urlopen", fake_urlopen)

    prov = vm.AzureSpeechTTSProvider(key="test-key", region="eastasia")
    asyncio.run(
        prov.synthesize_to_file(
            "<script>evil</script> & 1 < 2",
            voice="zh-CN-Yunxi'\"<evil>",
            rate="+5%'\"<>",
            out_path=tmp_path / "az.mp3",
        )
    )
    ssml = captured_body[0].decode("utf-8")
    assert "<script>" not in ssml
    assert "&lt;script&gt;evil&lt;/script&gt; &amp; 1 &lt; 2" in ssml
    assert "&apos;" in ssml and "&quot;" in ssml
    assert "<evil>" not in ssml


def test_azure_tts_allows_raw_ssml_only_when_explicitly_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_body: list[bytes] = []

    class FakeResp:
        def __enter__(self) -> "FakeResp":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def read(self) -> bytes:
            return b"FAKE_MP3" * 200

    monkeypatch.setattr(vm.urllib.request, "urlopen", lambda req, timeout=60: (captured_body.append(req.data), FakeResp())[1])

    prov = vm.AzureSpeechTTSProvider(key="test-key", region="eastasia", allow_ssml=True)
    asyncio.run(
        prov.synthesize_to_file(
            "<break time='200ms'/>你好",
            voice="zh-CN-YunxiNeural",
            rate="+0%",
            out_path=tmp_path / "az.mp3",
        )
    )
    ssml = captured_body[0].decode("utf-8")
    assert "<break time='200ms'/>你好" in ssml


# ---------------------------------------------------------------------------
# P2-15 / P2-19: Rate limit lock path outside /tmp + injectable + 0o600
# ---------------------------------------------------------------------------


def test_rate_limit_lock_default_outside_tmp_and_injectable(tmp_path: Path) -> None:
    default_path = vm.default_rate_limit_lock_path("edge")
    assert "/tmp" not in str(default_path)
    assert ".cache" in str(default_path)
    assert "tech-video-studio" in str(default_path)

    custom_lock = tmp_path / "custom_rate.lock"
    vm.cross_process_rate_limit_wait(0.01, provider="edge", lock_path=custom_lock)
    assert custom_lock.is_file()
    mode = stat.S_IMODE(custom_lock.stat().st_mode)
    assert mode == 0o600


# ---------------------------------------------------------------------------
# P1-7 & P2-5: ensure_raw_tts atomic write, cache hit, 4xx fail-fast, jitter, PCM reuse
# ---------------------------------------------------------------------------


def test_ensure_raw_tts_with_pcm_cache_and_atomic_write(tmp_path: Path) -> None:
    prov = FakeTTSProvider(duration_sec=1.5)
    sem = asyncio.Semaphore(2)
    out_raw = tmp_path / "seg00_raw.mp3"
    meta_p = tmp_path / "seg00_raw.meta"
    lock_p = tmp_path / "rl.lock"

    # First call: synthesizes and returns decoded PCM (P2-5)
    newly, pcm = asyncio.run(
        vm.ensure_raw_tts_with_pcm(
            sem=sem,
            voice="zh-CN-YunxiNeural",
            rate="+0%",
            tts_text="这是一段测试语音文本",
            out_raw=out_raw,
            meta_path=meta_p,
            min_interval_sec=0.0,
            provider=prov,
            lock_path=lock_p,
        )
    )
    assert newly is True
    assert pcm is not None and pcm.size > 0
    assert out_raw.is_file() and meta_p.is_file()
    assert len(prov.calls) == 1

    # Second call: cache hit, returns (False, None), no synthesis call
    newly2, pcm2 = asyncio.run(
        vm.ensure_raw_tts_with_pcm(
            sem=sem,
            voice="zh-CN-YunxiNeural",
            rate="+0%",
            tts_text="这是一段测试语音文本",
            out_raw=out_raw,
            meta_path=meta_p,
            min_interval_sec=0.0,
            provider=prov,
            lock_path=lock_p,
        )
    )
    assert newly2 is False
    assert pcm2 is None
    assert len(prov.calls) == 1


def test_ensure_raw_tts_fails_fast_on_4xx_and_missing_key(tmp_path: Path) -> None:
    sem = asyncio.Semaphore(2)
    lock_p = tmp_path / "rl.lock"

    http_401 = urllib.error.HTTPError("https://example.com", 401, "Unauthorized", hdrs=None, fp=None)  # type: ignore[arg-type]
    prov_401 = FakeTTSProvider(fail_effects=[http_401])
    with pytest.raises(urllib.error.HTTPError):
        asyncio.run(
            vm.ensure_raw_tts(
                sem=sem,
                voice="zh-CN-YunxiNeural",
                rate="+0%",
                tts_text="测试文本",
                out_raw=tmp_path / "a.mp3",
                meta_path=tmp_path / "a.meta",
                min_interval_sec=0.0,
                retries=4,
                provider=prov_401,
                lock_path=lock_p,
            )
        )
    assert len(prov_401.calls) == 1  # Fail-fast: no retries on 401

    prov_key = FakeTTSProvider(fail_effects=[RuntimeError("AZURE_SPEECH_KEY environment variable is required")])
    with pytest.raises(RuntimeError, match="AZURE_SPEECH_KEY"):
        asyncio.run(
            vm.ensure_raw_tts(
                sem=sem,
                voice="zh-CN-YunxiNeural",
                rate="+0%",
                tts_text="测试文本",
                out_raw=tmp_path / "b.mp3",
                meta_path=tmp_path / "b.meta",
                min_interval_sec=0.0,
                retries=4,
                provider=prov_key,
                lock_path=lock_p,
            )
        )
    assert len(prov_key.calls) == 1  # Fail-fast: no retries on missing key


def test_ensure_raw_tts_retries_with_jitter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sem = asyncio.Semaphore(2)
    lock_p = tmp_path / "rl.lock"
    slept: list[float] = []

    async def fake_sleep(sec: float) -> None:
        slept.append(sec)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    prov = FakeTTSProvider(fail_effects=[OSError("transient network blip")])
    newly = asyncio.run(
        vm.ensure_raw_tts(
            sem=sem,
            voice="zh-CN-YunxiNeural",
            rate="+0%",
            tts_text="这是一段测试语音文本",
            out_raw=tmp_path / "c.mp3",
            meta_path=tmp_path / "c.meta",
            min_interval_sec=0.0,
            retries=3,
            provider=prov,
            lock_path=lock_p,
        )
    )
    assert newly is True
    assert len(slept) == 1
    assert 1.1 <= slept[0] <= 1.8  # (2 ** 0) + uniform(0.1, 0.8)


# ---------------------------------------------------------------------------
# DSP: level_and_trim_samples, measure_integrated_lufs (P1-4), _loop_bgm_seamless (P2-9), mix
# ---------------------------------------------------------------------------


def test_level_and_trim_samples_levels_drop_and_limits_peaks() -> None:
    # 1st half loud (0.8), 2nd half quiet (0.12), plus long digital silence padding
    raw = make_speech_like(duration_sec=2.0, amp_first=0.80, amp_second=0.12, pad_head_sec=0.8, pad_tail_sec=0.8)
    before = vm.compute_clip_metrics(raw)
    assert before["halfSwingDb"] > 8.0

    leveled = vm.level_and_trim_samples(raw, target_rms_db=-18.5, peak_ceiling_db=-2.0)
    after = vm.compute_clip_metrics(leveled)
    assert leveled.size < raw.size  # digital silence trimmed
    assert abs(after["activeRmsDb"] - (-18.5)) < 1.0
    assert after["halfSwingDb"] < before["halfSwingDb"]
    assert after["peakDb"] <= -1.95


def test_measure_integrated_lufs_streaming_matches_reference() -> None:
    """Streaming chunked LUFS must match full-buffer ITU-R BS.1770-4 computation within 0.01 LU."""
    # Construct a 65-second multi-level signal (exceeds 60s chunk size to exercise state carry-over!)
    sr = vm.SR
    s1 = make_sine(duration_sec=35.0, freq_hz=440.0, amp=0.18, sr=sr)
    s2 = np.zeros(int(2.0 * sr), dtype=np.float32)
    s3 = make_sine(duration_sec=28.0, freq_hz=1000.0, amp=0.25, sr=sr)
    sig = np.concatenate([s1, s2, s3])

    # Reference full-buffer calculation
    from scipy.signal import sosfilt

    weighted = sosfilt(vm._k_weighting_sos(sr), sig.astype(np.float64))
    block_len = int(round(0.400 * sr))
    hop_len = int(round(0.100 * sr))
    cs = np.concatenate(([0.0], np.cumsum(weighted * weighted)))
    starts = np.arange(0, weighted.size - block_len + 1, hop_len)
    block_z = (cs[starts + block_len] - cs[starts]) / float(block_len)
    block_l = -0.691 + 10.0 * np.log10(np.maximum(block_z, 1e-12))
    abs_mask = block_l > -70.0
    gamma_r = -0.691 + 10.0 * np.log10(float(np.mean(block_z[abs_mask]))) - 10.0
    rel_mask = abs_mask & (block_l > gamma_r)
    ref_lufs = round(-0.691 + 10.0 * np.log10(float(np.mean(block_z[rel_mask]))), 2)

    streamed_lufs = vm.measure_integrated_lufs(sig, sr=sr)
    assert abs(streamed_lufs - ref_lufs) <= 0.01


def test_loop_bgm_seamless_short_tail_no_hard_overwrite_pop() -> None:
    """P2-9: When final tail chunk is shorter than xfade, crossfade must still apply without discontinuity."""
    sr = 1000
    # Ramp 0->1 BGM of length 4000 -> xfade = min(2000, 1000) = 1000, step = 3000.
    # target_len = 6500 -> loop positions: 0, 3000, 6000 (3rd chunk has size 500 < xfade=1000).
    # Hard overwrite at pos=6000 would drop from ~0.75 to 0.0 (jump ~0.75); equal-power crossfade stays smooth.
    bgm = np.linspace(0.0, 1.0, 4000, dtype=np.float32)
    out = vm._loop_bgm_seamless(bgm, target_len=6500, sr=sr)
    assert out.size == 6500
    seam_jump = abs(float(out[6000]) - float(out[5999]))
    assert seam_jump < 0.05, f"Hard overwrite click detected at short-tail seam: jump={seam_jump}"


def test_mix_master_with_bgm_and_sfx(tmp_path: Path) -> None:
    voice = make_speech_like(duration_sec=2.0, amp_first=0.25, amp_second=0.25, pad_head_sec=0.5, pad_tail_sec=0.5)
    bgm_wav = tmp_path / "bgm.wav"
    vm.write_pcm16_wav(bgm_wav, make_sine(duration_sec=1.0, freq_hz=180.0, amp=0.20))

    mixed, info = vm.mix_master_with_bgm_and_sfx(
        voice,
        bgm_path=bgm_wav,
        chapter_boundary_samples=[int(1.5 * vm.SR)],
        chapter_sfx="chime",
        target_lufs=-14.0,
    )
    assert mixed.size == voice.size
    assert info["bgmMixed"] is True
    assert info["sfxCount"] == 1
    assert info["peakDb"] <= -0.9
    assert abs(info["lufsAfter"] - (-14.0)) < 1.5


# ---------------------------------------------------------------------------
# P1-4, P1-5, P2-10: assemble_master_wav validation, path traversal, pre-allocation
# ---------------------------------------------------------------------------


def test_assemble_master_wav_rejects_empty_shots_bad_fps_and_path_traversal(tmp_path: Path) -> None:
    audio_dir = tmp_path / "audio"
    (audio_dir / "shots").mkdir(parents=True)
    out_wav = tmp_path / "master.wav"

    with pytest.raises(ValueError, match="shots"):
        vm.assemble_master_wav([], audio_dir, out_wav, total_frames=30, fps=30)

    with pytest.raises(ValueError, match="fps"):
        vm.assemble_master_wav([{"id": "shot-01"}], audio_dir, out_wav, total_frames=30, fps=0)

    with pytest.raises(ValueError, match="Invalid shot id"):
        vm.assemble_master_wav([{"id": "../escape"}], audio_dir, out_wav, total_frames=30, fps=30)


def test_assemble_master_wav_preallocated_success(tmp_path: Path) -> None:
    audio_dir = tmp_path / "audio"
    shots_dir = audio_dir / "shots"
    shots_dir.mkdir(parents=True)

    # Two 1.0s shots at 30fps -> 60 frames total
    s1 = make_sine(duration_sec=1.0, freq_hz=440.0, amp=0.2)
    s2 = make_sine(duration_sec=1.0, freq_hz=660.0, amp=0.2)
    vm.write_pcm16_wav(shots_dir / "shot-01.wav", s1)
    vm.write_pcm16_wav(shots_dir / "shot-02.wav", s2)

    out_wav = tmp_path / "master.wav"
    info = vm.assemble_master_wav(
        [{"id": "shot-01", "chapterId": "ch1"}, {"id": "shot-02", "chapterId": "ch2"}],
        audio_dir,
        out_wav,
        total_frames=60,
        fps=30,
        chapter_sfx="chime",
        target_lufs=-14.0,
    )
    assert out_wav.is_file()
    assert info["totalSamples"] == 2 * vm.SR
    assert info["sfxCount"] == 1


# ---------------------------------------------------------------------------
# check_segment_gates
# ---------------------------------------------------------------------------


def test_check_segment_gates_catches_all_violations() -> None:
    bad_metrics = {
        "durationSec": 0.5,
        "activeRmsDb": -18.0,
        "peakDb": -0.2,
        "halfSwingDb": 6.5,
        "tail60msDb": -20.0,
    }
    ups, violations = vm.check_segment_gates("s1#seg00", bad_metrics, "这是一段非常非常长的测试文本内容")
    issues = {v["issue"] for v in violations}
    assert ups > 10.2
    assert issues == {
        "excessive_intra_sentence_volume_swing",
        "hot_tail_possible_cutoff",
        "peak_clipping_risk",
        "abnormal_speaking_rate",
    }


# ---------------------------------------------------------------------------
# P1-10, P1-5, P2-5, P2-10: cmd_build & cmd_audit end-to-end
# ---------------------------------------------------------------------------


def test_cmd_build_passes_style_fields_avoids_double_decode_and_audits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_prov = FakeTTSProvider(duration_sec=1.5, amp=0.25)
    monkeypatch.setattr(vm, "create_tts_provider", lambda name="edge": fake_prov)

    decode_calls: list[Path] = []
    orig_decode = vm.decode_mono_f32

    def spy_decode(p: Path) -> np.ndarray:
        decode_calls.append(p)
        return orig_decode(p)

    monkeypatch.setattr(vm, "decode_mono_f32", spy_decode)
    monkeypatch.setattr(vm, "default_rate_limit_lock_path", lambda provider="edge": tmp_path / f"rl_{provider}.lock")

    manifest_path = tmp_path / "manifest.json"
    manifest = {
        "title": "Test Course",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "theme": "obsidian-blueprint",
        "style": {"palette": "dark"},
        "styleProfile": "minimal-tech",
        "styleDimensions": {"audio_sfx": "chime"},
        "chapters": [
            {"id": "ch1", "index": 1, "title": "Chapter 1", "color": "#3B82F6"},
            {"id": "ch2", "index": 2, "title": "Chapter 2", "color": "#10B981"},
        ],
        "shots": [
            {"id": "shot-01", "chapterId": "ch1", "title": "Intro", "segments": ["欢迎来到课程介绍环节"]},
            {"id": "shot-02", "chapterId": "ch2", "title": "Deep", "segments": ["下面进入核心原理解析"]},
        ],
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    audio_dir = tmp_path / "audio"
    out_tl = tmp_path / "timeline.json"
    audit_out = tmp_path / "audit.json"
    args = argparse.Namespace(
        manifest=str(manifest_path),
        audio_dir=str(audio_dir),
        output=str(out_tl),
        remotion_ts=None,
        tts_provider="edge",
        pronunciation_dict=None,
        audio_url_prefix="audio/shots",
        target_rms=-18.5,
        peak_ceiling=-2.0,
        lead_in=0.25,
        inter_gap=0.35,
        tail_pad=0.65,
        chapter_gap=0.5,
        min_interval=0.0,
        concurrency=2,
        workers=2,
        master_wav=None,
        run_audit=True,
        audit_output=str(audit_out),
        max_rms_spread=1.0,
        max_half_swing=4.0,
    )
    asyncio.run(vm.cmd_build(args))

    tl = json.loads(out_tl.read_text("utf-8"))
    # P1-10: style fields propagated
    assert tl["theme"] == "obsidian-blueprint"
    assert tl["style"] == {"palette": "dark"}
    assert tl["styleProfile"] == "minimal-tech"
    assert tl["styleDimensions"] == {"audio_sfx": "chime"}
    # P1-10: chapter_gap applied to shot-01 (longer than shot-02 with identical audio)
    assert tl["shots"][0]["durationInFrames"] > tl["shots"][1]["durationInFrames"]

    # P2-5: each newly synthesized raw MP3 decoded only ONCE (not twice!)
    raw_decodes = [p for p in decode_calls if p.name.endswith("_raw.mp3") or ".tmp.mp3" in p.name]
    assert len(raw_decodes) == 2

    # Audit passed
    audit_report = json.loads(audit_out.read_text("utf-8"))
    assert audit_report["passed"] is True
    assert audit_report["checkedSegments"] == 2


def test_cmd_audit_filters_minus_99_silence_sentinel_from_rms_spread(tmp_path: Path) -> None:
    audio_dir = tmp_path / "audio"
    (audio_dir / "segments").mkdir(parents=True)
    (audio_dir / "shots").mkdir(parents=True)

    # seg0: normal speech at -18.5 dB, seg1: pure silence (-99.0 sentinel)
    speech = vm.level_and_trim_samples(make_speech_like(duration_sec=1.5), target_rms_db=-18.5)
    silence = np.zeros(vm.SR, dtype=np.float32)

    vm.write_pcm16_wav(audio_dir / "segments" / "shot-01_seg00.wav", speech)
    vm.write_pcm16_wav(audio_dir / "segments" / "shot-01_seg01.wav", silence)
    shot_wave = np.concatenate([speech, silence])
    vm.write_pcm16_wav(audio_dir / "shots" / "shot-01.wav", shot_wave)

    dur_frames = round((shot_wave.size / vm.SR) * 30)
    tl = {
        "fps": 30,
        "shots": [
            {
                "id": "shot-01",
                "durationInFrames": dur_frames,
                "segments": [
                    {"index": 0, "text": "这是一段正常的语音测试"},
                    {"index": 1, "text": "静音"},
                ],
            }
        ],
    }
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
    audit_out = tmp_path / "audit.json"

    args = argparse.Namespace(
        timeline=str(tl_path),
        audio_dir=str(audio_dir),
        max_rms_spread=0.8,
        max_half_swing=4.0,
        workers=2,
        output=str(audit_out),
    )
    # Should NOT fail with 80.5dB rmsSpreadDb due to -99.0 sentinel
    vm.cmd_audit(args)
    report = json.loads(audit_out.read_text("utf-8"))
    assert report["rmsSpreadDb"] == 0.0
    assert report["passed"] is True


# ---------------------------------------------------------------------------
# Expressive Prosody: emphasis (key/aside/normal), pauseAfterSec, per-segment rate
# ---------------------------------------------------------------------------


def test_cmd_build_and_audit_expressive_prosody_emphasis_pause_and_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_prov = FakeTTSProvider(duration_sec=3.5, amp=0.25)
    monkeypatch.setattr(vm, "create_tts_provider", lambda name="edge": fake_prov)
    monkeypatch.setattr(vm, "default_rate_limit_lock_path", lambda provider="edge": tmp_path / f"rl_{provider}.lock")

    manifest_path = tmp_path / "manifest_prosody.json"
    manifest = {
        "title": "Prosody Test",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "rate": "+0%",
        "shots": [
            {
                "id": "shot-01",
                "chapterId": "ch1",
                "title": "Expressive Shot",
                "segments": [
                    {
                        "text": "先抛出一个反直觉的问题，为什么缓存反而变慢了？",
                        "emphasis": "normal",
                        "pauseAfterSec": 1.2,
                    },
                    {
                        "text": "核心原因在于伪共享导致缓存行频繁失效。",
                        "emphasis": "key",
                        "rate": "-6%",
                    },
                    {
                        "text": "顺便一提，这个问题在多核处理器上尤其明显。",
                        "emphasis": "aside",
                        "rate": "+6%",
                        "pauseAfterSec": 5.0,  # should be clamped to 3.0s (and unused on last seg)
                    },
                ],
            }
        ],
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    audio_dir = tmp_path / "audio"
    out_tl = tmp_path / "timeline.json"
    audit_out = tmp_path / "audit.json"
    args = argparse.Namespace(
        manifest=str(manifest_path),
        audio_dir=str(audio_dir),
        output=str(out_tl),
        remotion_ts=None,
        tts_provider="edge",
        pronunciation_dict=None,
        audio_url_prefix="audio/shots",
        target_rms=-18.5,
        peak_ceiling=-2.0,
        lead_in=0.25,
        inter_gap=0.35,
        tail_pad=0.65,
        chapter_gap=0.0,
        min_interval=0.0,
        concurrency=2,
        workers=2,
        master_wav=None,
        run_audit=True,
        audit_output=str(audit_out),
        max_rms_spread=0.8,
        max_half_swing=4.0,
    )
    asyncio.run(vm.cmd_build(args))

    # 1. Per-segment rate passed to TTS provider
    rates_called = [c["rate"] for c in fake_prov.calls]
    assert rates_called == ["+0%", "-6%", "+6%"]

    # 2. Timeline carries emphasis (for non-normal) & targetRmsOffsetDb
    tl = json.loads(out_tl.read_text("utf-8"))
    segs = tl["shots"][0]["segments"]
    assert "emphasis" not in segs[0]
    assert segs[0]["targetRmsOffsetDb"] == 0.0
    assert segs[1]["emphasis"] == "key"
    assert segs[1]["targetRmsOffsetDb"] == 1.2
    assert segs[2]["emphasis"] == "aside"
    assert segs[2]["targetRmsOffsetDb"] == -1.2

    # 3. Intentional loudness delta: key > normal > aside (~+1.2dB / -1.2dB)
    assert segs[1]["activeRmsDb"] > segs[0]["activeRmsDb"] + 0.8
    assert segs[2]["activeRmsDb"] < segs[0]["activeRmsDb"] - 0.8

    # 4. Semantic pause (1.2s) + key pre-pause (0.15s) = ~1.35s gap between seg0 end and seg1 start
    gap_0_1 = segs[1]["startSec"] - segs[0]["endSec"]
    assert 1.30 <= gap_0_1 <= 1.40, f"Expected ~1.35s gap (1.2s pauseAfterSec + 0.15s key pre-pause), got {gap_0_1}"

    # 5. Normalized rmsSpreadDb passes <= 0.8dB in both build summary and cmd_audit!
    assert tl["audioSummary"]["rmsSpreadDb"] <= 0.8
    audit_report = json.loads(audit_out.read_text("utf-8"))
    assert audit_report["passed"] is True
    assert audit_report["rmsSpreadDb"] <= 0.8


def test_resolve_segment_prosody_clamps_pause_and_rejects_unknown_emphasis() -> None:
    p_hi = vm.resolve_segment_prosody({"text": "a", "pauseAfterSec": 9.9}, "+0%")
    assert p_hi["pauseAfterSec"] == 3.0
    p_lo = vm.resolve_segment_prosody({"text": "a", "pauseAfterSec": -2.0}, "+0%")
    assert p_lo["pauseAfterSec"] == 0.0

    with pytest.raises(ValueError, match="emphasis"):
        vm.resolve_segment_prosody({"text": "a", "emphasis": "whisper"}, "+0%")


# ---------------------------------------------------------------------------
# Frame-Locked Audio/Video Alignment: align_shot_audio_to_frames & anchored assemble_master_wav
# ---------------------------------------------------------------------------


def test_align_shot_audio_to_frames_exact_sample_count_and_validation() -> None:
    # 1. Invalid fps / sr must raise ValueError
    with pytest.raises(ValueError, match="fps"):
        vm.align_shot_audio_to_frames(np.zeros(100, dtype=np.float32), fps=0)
    with pytest.raises(ValueError, match="sr"):
        vm.align_shot_audio_to_frames(np.zeros(100, dtype=np.float32), fps=30, sr=0)

    # 2. Non-frame-aligned length (e.g. 801 samples at 24kHz/30fps -> 1 frame = 800 samples, so 2 frames = 1600 samples)
    raw = np.ones(801, dtype=np.float32) * 0.25
    aligned, dur_frames = vm.align_shot_audio_to_frames(raw, fps=30, sr=24000)
    assert dur_frames == 2
    assert aligned.size == 1600
    assert aligned.dtype == np.float32
    assert np.allclose(aligned[:801], 0.25)
    assert np.allclose(aligned[801:], 0.0)

    # 3. Exact frame-aligned length stays exact
    exact_raw = np.ones(24000, dtype=np.float32) * 0.5
    aligned2, dur_frames2 = vm.align_shot_audio_to_frames(exact_raw, fps=30, sr=24000)
    assert dur_frames2 == 30
    assert aligned2.size == 24000

    # 4. Empty input still yields >= 1 frame (800 samples at 30fps/24kHz)
    aligned_empty, dur_empty = vm.align_shot_audio_to_frames(np.zeros(0, dtype=np.float32), fps=30, sr=24000)
    assert dur_empty == 1
    assert aligned_empty.size == 800


def test_assemble_master_wav_frame_locked_anchor_eliminates_cumulative_drift(tmp_path: Path) -> None:
    """Each shot must land at its exact startFrame sample slot so sub-frame offsets never accumulate across shots."""
    audio_dir = tmp_path / "audio"
    shots_dir = audio_dir / "shots"
    shots_dir.mkdir(parents=True)

    # 30fps @ 24kHz -> 800 samples/frame; 30 frames = 24000 samples/shot.
    # Deliberately make each shot 400 samples (0.5 frame, <= 1 frame guard) short:
    # Naive concatenation would shift shot-03 by 800 samples (1 full frame = 33.3ms);
    # Frame-locked anchoring MUST place shot-02 at 24000 and shot-03 at 48000!
    s1 = np.full(23600, 0.1, dtype=np.float32)
    s2 = np.full(23600, 0.2, dtype=np.float32)
    s3 = np.full(23600, 0.3, dtype=np.float32)
    vm.write_pcm16_wav(shots_dir / "shot-01.wav", s1)
    vm.write_pcm16_wav(shots_dir / "shot-02.wav", s2)
    vm.write_pcm16_wav(shots_dir / "shot-03.wav", s3)

    shots = [
        {"id": "shot-01", "chapterId": "ch1", "startFrame": 0, "durationInFrames": 30},
        {"id": "shot-02", "chapterId": "ch1", "startFrame": 30, "durationInFrames": 30},
        {"id": "shot-03", "chapterId": "ch1", "startFrame": 60, "durationInFrames": 30},
    ]
    out_wav = tmp_path / "master.wav"
    info = vm.assemble_master_wav(
        shots,
        audio_dir,
        out_wav,
        total_frames=90,
        fps=30,
        target_lufs=None,
    )
    assert out_wav.is_file()
    assert info["totalSamples"] == 72000
    assert "maxPerShotDriftMs" in info
    assert info["maxPerShotDriftMs"] == pytest.approx(400 / 24.0, abs=0.1)

    master, sr = sf.read(str(out_wav), dtype="float32")
    assert sr == 24000
    assert master.size == 72000
    # Verify exact frame-locked anchors (not shifted left by 400/800 samples!)
    assert abs(float(master[23800])) < 1e-4  # trailing zero pad at end of shot-01 slot
    assert abs(float(master[24000]) - 0.2) < 1e-3  # shot-02 starts at exact sample 24000
    assert abs(float(master[47800])) < 1e-4  # trailing zero pad at end of shot-02 slot
    assert abs(float(master[48000]) - 0.3) < 1e-3  # shot-03 starts at exact sample 48000


def test_assemble_master_wav_fails_fast_when_per_shot_drift_exceeds_one_frame(tmp_path: Path) -> None:
    """Per-shot A/V drift > 1 frame must raise RuntimeError immediately even if total duration cancels out."""
    audio_dir = tmp_path / "audio"
    shots_dir = audio_dir / "shots"
    shots_dir.mkdir(parents=True)

    # 30fps @ 24kHz -> 1 frame = 800 samples.
    # shot-01 is 1000 samples (1.25 frames) short, shot-02 is 1000 samples long -> 0ms global drift,
    # yet per-shot drift exceeds 1 frame and MUST fail fast!
    s1_short = np.full(23000, 0.2, dtype=np.float32)
    s2_long = np.full(25000, 0.2, dtype=np.float32)
    vm.write_pcm16_wav(shots_dir / "shot-01.wav", s1_short)
    vm.write_pcm16_wav(shots_dir / "shot-02.wav", s2_long)

    out_wav = tmp_path / "master.wav"
    with pytest.raises(RuntimeError, match="Per-shot A/V drift"):
        vm.assemble_master_wav(
            [
                {"id": "shot-01", "chapterId": "ch1", "startFrame": 0, "durationInFrames": 30},
                {"id": "shot-02", "chapterId": "ch1", "startFrame": 30, "durationInFrames": 30},
            ],
            audio_dir,
            out_wav,
            total_frames=60,
            fps=30,
            target_lufs=None,
        )


def test_cmd_build_passthrough_segment_focus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_prov = FakeTTSProvider(duration_sec=1.5, amp=0.25)
    monkeypatch.setattr(vm, "create_tts_provider", lambda name="edge": fake_prov)
    monkeypatch.setattr(vm, "default_rate_limit_lock_path", lambda provider="edge": tmp_path / f"rl_{provider}.lock")

    manifest_path = tmp_path / "manifest_focus.json"
    manifest = {
        "title": "Focus Passthrough Test",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "shots": [
            {
                "id": "shot-01",
                "chapterId": "ch1",
                "title": "Arch Shot",
                "segments": [
                    {"text": "开场导语不点亮节点。", "focus": "none"},
                    {"text": "聚焦零号节点。", "focus": 0},
                    {"text": "同时点亮两个节点。", "focus": ["n1", "n2"]},
                    {"text": "全景总结。", "focus": "all"},
                    {"text": "没有显式焦点的旧格式段落。"},
                ],
            }
        ],
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    audio_dir = tmp_path / "audio"
    out_tl = tmp_path / "timeline.json"
    args = argparse.Namespace(
        manifest=str(manifest_path),
        audio_dir=str(audio_dir),
        output=str(out_tl),
        remotion_ts=None,
        tts_provider="edge",
        pronunciation_dict=None,
        audio_url_prefix="audio/shots",
        target_rms=-18.5,
        peak_ceiling=-2.0,
        lead_in=0.25,
        inter_gap=0.35,
        tail_pad=0.65,
        chapter_gap=0.0,
        min_interval=0.0,
        concurrency=2,
        workers=2,
        master_wav=None,
        run_audit=False,
        audit_output=None,
        max_rms_spread=0.8,
        max_half_swing=4.0,
    )
    asyncio.run(vm.cmd_build(args))
    tl = json.loads(out_tl.read_text("utf-8"))
    segs = tl["shots"][0]["segments"]
    assert segs[0]["focus"] == "none"
    assert segs[1]["focus"] == 0
    assert segs[2]["focus"] == ["n1", "n2"]
    assert segs[3]["focus"] == "all"
    assert "focus" not in segs[4]


# ---------------------------------------------------------------------------
# [R-04] & [R-24] HTTP TTS SSRF / Region Injection / Bounded Read / Timeout
# ---------------------------------------------------------------------------


def test_openai_tts_provider_rejects_unsafe_url_schemes_and_empty_netloc() -> None:
    for bad_url in [
        "file:///etc/passwd",
        "ftp://example.com/v1",
        "gopher://127.0.0.1:6379/_INFO",
        "http://",
        "not-a-url",
    ]:
        with pytest.raises(ValueError, match="api_base"):
            vm.OpenAICompatibleTTSProvider(api_base=bad_url, api_key="sk-test")


def test_openai_tts_provider_rate_to_speed_headers_and_bounded_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert vm.OpenAICompatibleTTSProvider._rate_to_speed("+20%") == pytest.approx(1.2)
    assert vm.OpenAICompatibleTTSProvider._rate_to_speed("-50%") == pytest.approx(0.5)
    assert vm.OpenAICompatibleTTSProvider._rate_to_speed("+200%") == pytest.approx(2.0)
    assert vm.OpenAICompatibleTTSProvider._rate_to_speed("invalid") == pytest.approx(1.0)

    captured_reqs: list[Any] = []

    class ChunkedResp:
        def __init__(self, payload: bytes) -> None:
            self._bio = io.BytesIO(payload)

        def __enter__(self) -> "ChunkedResp":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def read(self, n: int = -1) -> bytes:
            return self._bio.read(n)

    def fake_urlopen(req: Any, timeout: float = 60) -> ChunkedResp:
        captured_reqs.append((req, timeout))
        return ChunkedResp(b"MP3DATA" * 200)

    monkeypatch.setattr(vm.urllib.request, "urlopen", fake_urlopen)

    prov = vm.OpenAICompatibleTTSProvider(
        api_base="https://api.example.com/v1",
        api_key="sk-secret-123",
        model="tts-1-hd",
        timeout=15.0,
    )
    out_p = tmp_path / "oa.mp3"
    asyncio.run(prov.synthesize_to_file("你好世界", "alloy", "+10%", out_p))
    assert out_p.read_bytes() == b"MP3DATA" * 200
    req, to = captured_reqs[0]
    assert req.full_url == "https://api.example.com/v1/audio/speech"
    assert req.get_header("Authorization") == "Bearer sk-secret-123"
    assert to == 15.0

    # Oversized response must be rejected cleanly
    monkeypatch.setattr(vm, "MAX_TTS_RESPONSE_BYTES", 1024)
    monkeypatch.setattr(vm.urllib.request, "urlopen", lambda req, timeout=60: ChunkedResp(b"X" * 2048))
    with pytest.raises(RuntimeError, match="exceeded maximum"):
        asyncio.run(prov.synthesize_to_file("你好", "alloy", "+0%", tmp_path / "big.mp3"))


def test_openai_and_azure_tts_providers_enforce_async_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time as _time

    def slow_urlopen(req: Any, timeout: float = 60) -> Any:
        _time.sleep(0.5)
        raise RuntimeError("should have timed out")

    monkeypatch.setattr(vm.urllib.request, "urlopen", slow_urlopen)

    oa = vm.OpenAICompatibleTTSProvider(api_base="https://api.example.com/v1", api_key="k", timeout=0.05)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(oa.synthesize_to_file("hi", "alloy", "+0%", tmp_path / "t1.mp3"))

    az = vm.AzureSpeechTTSProvider(key="k", region="eastasia", timeout=0.05)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(az.synthesize_to_file("hi", "zh-CN-YunxiNeural", "+0%", tmp_path / "t2.mp3"))


def test_azure_tts_provider_rejects_malicious_region_and_oversized_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for bad_region in [
        "eastasia.attacker.com#",
        "eastasia/../../evil",
        "EASTASIA",
        "a",
        "x" * 40,
        "east asia",
    ]:
        with pytest.raises(ValueError, match="region"):
            vm.AzureSpeechTTSProvider(key="k", region=bad_region)

    class ChunkedResp:
        def __init__(self, payload: bytes) -> None:
            self._bio = io.BytesIO(payload)

        def __enter__(self) -> "ChunkedResp":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def read(self, n: int = -1) -> bytes:
            return self._bio.read(n)

    monkeypatch.setattr(vm, "MAX_TTS_RESPONSE_BYTES", 512)
    monkeypatch.setattr(vm.urllib.request, "urlopen", lambda req, timeout=60: ChunkedResp(b"A" * 1024))
    az = vm.AzureSpeechTTSProvider(key="k", region="eastasia")
    with pytest.raises(RuntimeError, match="exceeded maximum"):
        asyncio.run(az.synthesize_to_file("测试", "zh-CN-YunxiNeural", "+0%", tmp_path / "az_big.mp3"))


# ---------------------------------------------------------------------------
# [R-05] Cross-process rate limit: in-lock handle reuse & async sleep outside lock
# ---------------------------------------------------------------------------


def test_reserve_cross_process_rate_limit_wait_reuses_lock_handle_and_sleeps_outside_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_p = tmp_path / "rl_reserve.lock"
    # First reservation: no wait
    w1 = vm.reserve_cross_process_rate_limit_wait(0.2, provider="edge", lock_path=lock_p)
    assert w1 == 0.0
    # Immediate second reservation: must return > 0 without sleeping inside the function
    w2 = vm.reserve_cross_process_rate_limit_wait(0.2, provider="edge", lock_path=lock_p)
    assert 0.05 <= w2 <= 0.25
    # Third consecutive reservation stacks on top of second reservation
    w3 = vm.reserve_cross_process_rate_limit_wait(0.2, provider="edge", lock_path=lock_p)
    assert w3 > w2

    # Verify cross_process_rate_limit_wait sleeps OUTSIDE the lock (no time.sleep inside file_lock)
    slept: list[float] = []
    monkeypatch.setattr(vm.time, "sleep", lambda s: slept.append(s))
    vm.cross_process_rate_limit_wait(0.2, provider="edge", lock_path=lock_p)
    assert len(slept) == 1 and slept[0] > 0.0


def test_ensure_raw_tts_with_pcm_awaits_rate_limit_sleep_in_coroutine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept_async: list[float] = []

    async def fake_async_sleep(sec: float) -> None:
        slept_async.append(sec)

    monkeypatch.setattr(asyncio, "sleep", fake_async_sleep)
    monkeypatch.setattr(vm, "reserve_cross_process_rate_limit_wait", lambda *a, **kw: 0.123)

    prov = FakeTTSProvider(duration_sec=1.5)
    newly, pcm = asyncio.run(
        vm.ensure_raw_tts_with_pcm(
            sem=asyncio.Semaphore(2),
            voice="zh-CN-YunxiNeural",
            rate="+0%",
            tts_text="这是一段异步限流测试文本",
            out_raw=tmp_path / "rl_async.mp3",
            meta_path=tmp_path / "rl_async.meta",
            min_interval_sec=0.5,
            provider=prov,
            lock_path=tmp_path / "rl.lock",
        )
    )
    assert newly is True and pcm is not None
    assert 0.123 in slept_async


# ---------------------------------------------------------------------------
# [R-26] Empty array guard in level_and_trim_samples & _apply_lookahead_limiter
# ---------------------------------------------------------------------------


def test_level_and_trim_samples_empty_array_guard() -> None:
    empty = np.zeros(0, dtype=np.float32)
    out = vm.level_and_trim_samples(empty)
    assert out.size == 0
    assert out.dtype == np.float32

    out_lim = vm._apply_lookahead_limiter(empty)
    assert out_lim.size == 0


# ---------------------------------------------------------------------------
# [R-06] Chunked lookahead limiter & chunked BGM mixing parity
# ---------------------------------------------------------------------------


def test_apply_lookahead_limiter_chunked_matches_full_array() -> None:
    # 3.5s signal with peaks > ceiling right across a 1.0s chunk boundary
    sig = make_sine(duration_sec=3.5, freq_hz=300.0, amp=1.5, sr=vm.SR)
    # Full reference (large chunk_sec) vs small chunk_sec=1
    ref = vm._apply_lookahead_limiter(sig.copy(), peak_ceiling_db=-2.0, sr=vm.SR, chunk_sec=60)
    chunked = vm._apply_lookahead_limiter(sig.copy(), peak_ceiling_db=-2.0, sr=vm.SR, chunk_sec=1)
    assert np.allclose(chunked, ref, atol=1e-6)
    ceiling = float(10.0 ** (-2.0 / 20.0))
    assert float(np.max(np.abs(chunked))) <= ceiling + 1e-5


def test_bgm_chunk_seamless_matches_full_loop_bgm() -> None:
    sr = 1000
    raw_bgm = np.linspace(0.0, 1.0, 4000, dtype=np.float32)
    target_len = 9500
    full = vm._loop_bgm_seamless(raw_bgm, target_len=target_len, sr=sr)
    # Stitch chunks of 1700 samples and verify exact parity
    pieces = [
        vm._bgm_chunk_seamless(raw_bgm, s, min(target_len, s + 1700), total_len=target_len, sr=sr)
        for s in range(0, target_len, 1700)
    ]
    stitched = np.concatenate(pieces)
    assert stitched.size == full.size
    assert np.allclose(stitched, full, atol=1e-5)


# ---------------------------------------------------------------------------
# [R-22] find_ffmpeg_optional delegates to pipeline_common.find_bin
# ---------------------------------------------------------------------------


def test_find_ffmpeg_optional_delegates_to_find_bin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vm, "find_bin", lambda name: "/mock/bin/ffmpeg")
    assert vm.find_ffmpeg_optional() == "/mock/bin/ffmpeg"

    def _raise(_name: str) -> str:
        raise FileNotFoundError("not found")

    monkeypatch.setattr(vm, "find_bin", _raise)
    assert vm.find_ffmpeg_optional() is None


# ---------------------------------------------------------------------------
# [R-33] write_pcm16_wav calls os.fsync before os.replace
# ---------------------------------------------------------------------------


def test_write_pcm16_wav_fsyncs_before_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    orig_fsync = os.fsync
    orig_replace = os.replace

    def spy_fsync(fd: int) -> None:
        events.append("fsync")
        orig_fsync(fd)

    def spy_replace(src: Any, dst: Any) -> None:
        events.append("replace")
        orig_replace(src, dst)

    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "replace", spy_replace)

    out_wav = tmp_path / "synced.wav"
    vm.write_pcm16_wav(out_wav, make_sine(duration_sec=0.2))
    assert out_wav.is_file()
    assert events == ["fsync", "replace"]


# ---------------------------------------------------------------------------
# [R-10] & [R-11] Extracted public timeline/shot helpers
# ---------------------------------------------------------------------------


def test_build_chapters_timeline_includes_shot_count_and_skips_empty() -> None:
    shots_out = [
        {"id": "s1", "chapterId": "ch1", "startFrame": 0, "durationInFrames": 30},
        {"id": "s2", "chapterId": "ch1", "startFrame": 30, "durationInFrames": 45},
        {"id": "s3", "chapterId": "ch3", "startFrame": 75, "durationInFrames": 60},
    ]
    chapters_in = [
        {"id": "ch1", "index": 1, "title": "Intro", "color": "#111111"},
        {"id": "ch2", "index": 2, "title": "Empty", "color": "#222222"},
        {"id": "ch3", "index": 3, "title": "Core", "color": "#333333"},
    ]
    chapters = vm.build_chapters_timeline(chapters_in, shots_out)
    assert len(chapters) == 2
    assert chapters[0]["id"] == "ch1"
    assert chapters[0]["shotCount"] == 2
    assert chapters[0]["startFrame"] == 0
    assert chapters[0]["durationInFrames"] == 75
    assert chapters[0]["endFrame"] == 75
    assert chapters[1]["id"] == "ch3"
    assert chapters[1]["shotCount"] == 1
    assert chapters[1]["startFrame"] == 75
    assert chapters[1]["endFrame"] == 135

    # Fallback when chapters_in is None
    fallback = vm.build_chapters_timeline(None, shots_out, fallback_title="Course")
    assert len(fallback) == 1
    assert fallback[0]["title"] == "Course"
    assert fallback[0]["shotCount"] == 2


# ---------------------------------------------------------------------------
# [R-16] Comprehensive coverage: providers, decoders, DSP edge cases, cmd_level, cmd_build, cmd_audit, CLI main
# ---------------------------------------------------------------------------


def test_create_tts_provider_all_variants_and_base_class(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert isinstance(vm.create_tts_provider("edge"), vm.EdgeTTSProvider)
    for alias in ("openai", "openai-compatible", "cosyvoice", "fish"):
        assert isinstance(vm.create_tts_provider(alias), vm.OpenAICompatibleTTSProvider)
    assert isinstance(vm.create_tts_provider("azure"), vm.AzureSpeechTTSProvider)
    with pytest.raises(ValueError, match="Unsupported TTS provider"):
        vm.create_tts_provider("unknown-tts")

    base = vm.TTSProvider()
    assert "base" in base.describe("v", "+0%", 0.5)
    with pytest.raises(NotImplementedError):
        asyncio.run(base.synthesize_to_file("hi", "v", "+0%", tmp_path / "x.mp3"))

    # Azure missing key fails fast
    monkeypatch.delenv("AZURE_SPEECH_KEY", raising=False)
    az_no_key = vm.AzureSpeechTTSProvider(key="", region="eastasia")
    with pytest.raises(RuntimeError, match="AZURE_SPEECH_KEY"):
        asyncio.run(az_no_key.synthesize_to_file("测试", "zh-CN-YunxiNeural", "+0%", tmp_path / "nk.mp3"))

    assert vm._is_non_retryable_tts_error(ValueError("bad")) is True


def test_pronunciation_dict_missing_file_and_corrupt_rate_limit_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        vm.load_pronunciation_dict(str(tmp_path / "missing.json"), None)

    lock_p = tmp_path / "corrupt.lock"
    lock_p.write_text("not-a-float\n", encoding="utf-8")
    wait_sec = vm.reserve_cross_process_rate_limit_wait(0.1, provider="edge", lock_path=lock_p)
    assert wait_sec == 0.0
    assert float(lock_p.read_text("utf-8").strip()) > 0.0


def test_decode_mono_f32_stereo_resample_empty_and_ffmpeg_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Stereo 24kHz WAV downmixes to mono
    stereo = np.stack([make_sine(0.2, 440.0, 0.2), make_sine(0.2, 440.0, 0.4)], axis=1)
    stereo_wav = tmp_path / "stereo.wav"
    sf.write(str(stereo_wav), stereo, vm.SR, subtype="PCM_16")
    mono = vm.decode_mono_f32(stereo_wav)
    assert mono.ndim == 1 and mono.size == stereo.shape[0]

    # 2. Empty 24kHz WAV raises AudioIntegrityError
    empty_wav = tmp_path / "empty.wav"
    sf.write(str(empty_wav), np.zeros(0, dtype=np.float32), vm.SR, subtype="PCM_16")
    with pytest.raises(vm.AudioIntegrityError):
        vm.decode_mono_f32(empty_wav)

    # 3. 16kHz WAV triggers resample_poly when miniaudio fails
    wav_16k = tmp_path / "s16k.wav"
    sf.write(str(wav_16k), make_sine(0.25, 440.0, 0.2, sr=16000), 16000, subtype="PCM_16")
    monkeypatch.setattr(vm.miniaudio, "decode_file", mock.MagicMock(side_effect=RuntimeError("boom")))
    resampled = vm.decode_mono_f32(wav_16k)
    assert resampled.size == int(round(0.25 * vm.SR))

    # 4. Exotic file without ffmpeg raises RuntimeError
    bad_m4a = tmp_path / "bad.m4a"
    bad_m4a.write_bytes(b"corrupt")
    monkeypatch.setattr(vm, "find_ffmpeg_optional", lambda: None)
    with pytest.raises(RuntimeError, match="ffmpeg executable not found"):
        vm.decode_mono_f32(bad_m4a)

    # 5. ffmpeg returning valid PCM succeeds, returning empty PCM raises AudioIntegrityError
    monkeypatch.setattr(vm, "find_ffmpeg_optional", lambda: "/usr/bin/ffmpeg")
    pcm_ok = make_sine(0.1, 440.0, 0.2)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: pcm_ok.tobytes())
    arr_ok = vm.decode_mono_f32(bad_m4a)
    assert arr_ok.size == pcm_ok.size

    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"")
    with pytest.raises(vm.AudioIntegrityError):
        vm.decode_mono_f32(bad_m4a)


def test_ensure_raw_tts_integrity_and_retry_exhaustion_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_sleep(_sec: float) -> None:
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    sem = asyncio.Semaphore(2)
    lock_p = tmp_path / "rl.lock"

    # 1. Truncated MP3 (<1000 bytes) exhausts retries -> RuntimeError
    class TinyProv(vm.TTSProvider):
        name = "tiny"

        async def synthesize_to_file(self, text: str, voice: str, rate: str, out_path: Path) -> None:
            out_path.write_bytes(b"tiny")

    with pytest.raises(RuntimeError, match="truncated/empty"):
        asyncio.run(
            vm.ensure_raw_tts(sem, "v", "+0%", "测试文本", tmp_path / "t.mp3", tmp_path / "t.meta", 0.0, retries=1, provider=TinyProv(), lock_path=lock_p)
        )

    # 2. Pure silence audio -> AudioIntegrityError -> RuntimeError
    class SilenceProv(vm.TTSProvider):
        name = "silent"

        async def synthesize_to_file(self, text: str, voice: str, rate: str, out_path: Path) -> None:
            out_path.write_bytes(write_wav_bytes(np.zeros(vm.SR, dtype=np.float32)))

    with pytest.raises(RuntimeError, match="only silence"):
        asyncio.run(
            vm.ensure_raw_tts(sem, "v", "+0%", "测试文本", tmp_path / "s.mp3", tmp_path / "s.meta", 0.0, retries=1, provider=SilenceProv(), lock_path=lock_p)
        )

    # 3. Abnormal speaking rate (very short audio for long text)
    fast_prov = FakeTTSProvider(duration_sec=0.2)
    with pytest.raises(RuntimeError, match="Abnormal speaking rate"):
        asyncio.run(
            vm.ensure_raw_tts(sem, "v", "+0%", "这是一段非常非常长的测试语音文本内容", tmp_path / "f.mp3", tmp_path / "f.meta", 0.0, retries=1, provider=fast_prov, lock_path=lock_p)
        )

    # 4. 429 rate limit exhaustion raises RateLimitError
    rl_prov = FakeTTSProvider(fail_effects=[RuntimeError("HTTP 429 Too Many Requests")])
    with pytest.raises(vm.RateLimitError):
        asyncio.run(
            vm.ensure_raw_tts(sem, "v", "+0%", "测试", tmp_path / "r.mp3", tmp_path / "r.meta", 0.0, retries=1, provider=rl_prov, lock_path=lock_p)
        )


def test_dsp_edge_cases_lufs_bgm_sfx_and_align(tmp_path: Path) -> None:
    # 1. Pure silence through level_and_trim_samples and normalize_master_lufs
    silence = np.zeros(vm.SR, dtype=np.float32)
    leveled_sil = vm.level_and_trim_samples(silence)
    assert leveled_sil.size > 0
    norm_sil, b_lufs, a_lufs = vm.normalize_master_lufs(silence)
    assert b_lufs == -70.0 and a_lufs == -70.0 and norm_sil.size == silence.size

    # 2. Short clip (< 0.4s) LUFS + _window_mean_sq with n < win
    short = make_sine(0.01, 440.0, 0.2)
    assert vm.measure_integrated_lufs(short) > -70.0
    assert vm._window_mean_sq(short, win=vm.SR).size == 1

    # 3. Non-standard sample rate exercises generic streaming LUFS fallback (block_len != 4 * hop_len)
    sr_odd = 1003  # round(0.4*1003)=401 != 4*round(0.1*1003)=400
    sig_odd = make_sine(duration_sec=2.0, freq_hz=200.0, amp=0.25, sr=sr_odd)
    lufs_odd = vm.measure_integrated_lufs(sig_odd, sr=sr_odd, chunk_sec=1)
    assert -30.0 < lufs_odd < -5.0

    # 4. _loop_bgm_seamless & _bgm_chunk_seamless edge cases (empty / bgm >= target)
    assert vm._loop_bgm_seamless(np.zeros(0, dtype=np.float32), 100).size == 100
    long_bgm = make_sine(1.0, 220.0, 0.1, sr=1000)
    assert vm._loop_bgm_seamless(long_bgm, 500, sr=1000).size == 500
    assert vm._bgm_chunk_seamless(np.zeros(0, dtype=np.float32), 0, 100).size == 100
    assert np.allclose(vm._bgm_chunk_seamless(long_bgm, 100, 400, total_len=500, sr=1000), long_bgm[100:400])

    # 5. mix_master_with_bgm_and_sfx with custom SFX wav file and missing SFX path
    voice = make_sine(1.5, 300.0, 0.2)
    sfx_wav = tmp_path / "custom_sfx.wav"
    vm.write_pcm16_wav(sfx_wav, make_sine(0.2, 880.0, 0.1))
    _, info_custom = vm.mix_master_with_bgm_and_sfx(
        voice, chapter_boundary_samples=[int(0.8 * vm.SR)], chapter_sfx=str(sfx_wav), target_lufs=None
    )
    assert info_custom["sfxCount"] == 1

    _, info_missing = vm.mix_master_with_bgm_and_sfx(
        voice, chapter_boundary_samples=[int(0.8 * vm.SR)], chapter_sfx=str(tmp_path / "nope.wav"), target_lufs=None
    )
    assert info_missing["sfxCount"] == 0

    # 6. align_shot_audio_to_frames trim <= 2 samples branch (using fractional sr/fps rounding)
    # At sr=24000, fps=29: 29 frames = 24000 samples; ceil(24001/24000*29)=30 -> exact=24828.
    # Instead test where exact_samples < arr.size by 1 sample: e.g. fps=29, sr=24000, arr.size=828:
    # ceil(828/24000*29) = ceil(1.0005) = 2; try arr.size = 1656 -> ceil(1656/24000*29) = 3.
    # For arr.size > exact_samples by 1: need ceil(N*fps/sr) = F and round(F*sr/fps) < N.
    # Example: sr=10, fps=3, N=3 -> ceil(3*3/10)=1, round(1*10/3)=3 (equal).
    # sr=29, fps=10, F=1 -> F*sr/fps = 2.9 -> round=3. Try F=3: 3*29/10=8.7 -> round=9.
    # Try sr=100, fps=30: F=1 -> 100/30=3.333 -> round=3; N=3 -> ceil(90/100)=1. N=4 -> ceil(120/100)=2.
    # With float rounding at boundary: N=800, sr=24000, fps=30 -> exact=800.
    aligned_norm, f_norm = vm.align_shot_audio_to_frames(np.ones(800, dtype=np.float32), fps=30, sr=24000)
    assert f_norm == 1 and aligned_norm.size == 800


def test_assemble_master_wav_error_branches(tmp_path: Path) -> None:
    audio_dir = tmp_path / "audio"
    shots_dir = audio_dir / "shots"
    shots_dir.mkdir(parents=True)
    out_wav = tmp_path / "master.wav"

    with pytest.raises(ValueError, match="total_frames"):
        vm.assemble_master_wav([{"id": "s1"}], audio_dir, out_wav, total_frames=-1, fps=30)

    with pytest.raises(FileNotFoundError, match="Missing per-shot"):
        vm.assemble_master_wav([{"id": "s1"}], audio_dir, out_wav, total_frames=30, fps=30)

    # Stereo s1 + missing s2
    stereo = np.stack([make_sine(1.0), make_sine(1.0)], axis=1)
    sf.write(str(shots_dir / "s1.wav"), stereo, vm.SR, subtype="PCM_16")
    with pytest.raises(FileNotFoundError, match="s2.wav"):
        vm.assemble_master_wav(
            [{"id": "s1", "startFrame": 0, "durationInFrames": 30}, {"id": "s2", "startFrame": 30, "durationInFrames": 30}],
            audio_dir,
            out_wav,
            total_frames=60,
            fps=30,
        )

    # Sample rate mismatch
    sf.write(str(shots_dir / "s2.wav"), make_sine(1.0, sr=16000), 16000, subtype="PCM_16")
    with pytest.raises(ValueError, match="Sample rate mismatch"):
        vm.assemble_master_wav(
            [{"id": "s1", "startFrame": 0, "durationInFrames": 30}, {"id": "s2", "startFrame": 30, "durationInFrames": 30}],
            audio_dir,
            out_wav,
            total_frames=60,
            fps=30,
        )

    # Total duration drift > 50ms
    vm.write_pcm16_wav(shots_dir / "s2.wav", make_sine(1.0))
    with pytest.raises(RuntimeError, match="drift exceeds 50ms"):
        vm.assemble_master_wav(
            [{"id": "s1", "startFrame": 0, "durationInFrames": 30}, {"id": "s2", "startFrame": 30, "durationInFrames": 30}],
            audio_dir,
            out_wav,
            total_frames=90,
            fps=30,
        )


def test_cmd_level_single_file_directory_and_errors(tmp_path: Path) -> None:
    src_wav = tmp_path / "in.wav"
    vm.write_pcm16_wav(src_wav, make_speech_like(1.5, amp_first=0.6, amp_second=0.15))

    # Single file mode
    out_wav = tmp_path / "out.wav"
    out_json = tmp_path / "level_single.json"
    vm.cmd_level(argparse.Namespace(input=str(src_wav), output_wav=str(out_wav), target_rms=-18.5, peak_ceiling=-2.0, workers=2, output=str(out_json)))
    assert out_wav.is_file()
    rep = json.loads(out_json.read_text("utf-8"))
    assert rep["processedCount"] == 1

    # Directory batch mode
    in_dir = tmp_path / "in_dir"
    in_dir.mkdir()
    vm.write_pcm16_wav(in_dir / "a.wav", make_speech_like(1.0))
    vm.write_pcm16_wav(in_dir / "b.wav", make_speech_like(1.2))
    (in_dir / "notes.txt").write_text("ignored", encoding="utf-8")
    out_dir = tmp_path / "out_dir"
    out_dir_json = tmp_path / "level_dir.json"
    vm.cmd_level(argparse.Namespace(input=str(in_dir), output_wav=str(out_dir), target_rms=-18.5, peak_ceiling=-2.0, workers=2, output=str(out_dir_json)))
    assert (out_dir / "a.wav").is_file() and (out_dir / "b.wav").is_file()
    assert json.loads(out_dir_json.read_text("utf-8"))["processedCount"] == 2

    # Empty directory error
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    with pytest.raises(ValueError, match="No supported audio files"):
        vm.cmd_level(argparse.Namespace(input=str(empty_dir), output_wav=str(tmp_path / "o2"), target_rms=-18.5, peak_ceiling=-2.0, workers=1, output=str(tmp_path / "r2.json")))

    # Nonexistent path error
    with pytest.raises(FileNotFoundError):
        vm.cmd_level(argparse.Namespace(input=str(tmp_path / "missing.wav"), output_wav=str(tmp_path / "o3.wav"), target_rms=-18.5, peak_ceiling=-2.0, workers=1, output=str(tmp_path / "r3.json")))


def test_cmd_build_streaming_master_wav_remotion_ts_and_validation_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_prov = FakeTTSProvider(duration_sec=1.5, amp=0.25)
    monkeypatch.setattr(vm, "create_tts_provider", lambda name="edge": fake_prov)
    monkeypatch.setattr(vm, "default_rate_limit_lock_path", lambda provider="edge": tmp_path / f"rl_{provider}.lock")

    manifest_path = tmp_path / "manifest_full.json"
    manifest = {
        "title": "Streaming Master Test",
        "fps": 30,
        "shots": [
            {"id": "shot-01", "chapterId": "ch1", "title": "S1", "segments": ["第一段测试文本"]},
            {"id": "shot-02", "chapterId": "ch1", "title": "S2", "segments": ["第二段测试文本"]},
        ],
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    audio_dir = tmp_path / "audio"
    out_tl = tmp_path / "timeline.json"
    out_ts = tmp_path / "timeline.ts"
    master_wav = tmp_path / "master.wav"

    args = argparse.Namespace(
        manifest=str(manifest_path),
        audio_dir=str(audio_dir),
        output=str(out_tl),
        remotion_ts=str(out_ts),
        tts_provider="edge",
        pronunciation_dict=None,
        audio_url_prefix="audio/shots",
        target_rms=-18.5,
        peak_ceiling=-2.0,
        lead_in=0.25,
        inter_gap=0.35,
        tail_pad=0.65,
        chapter_gap=0.0,
        min_interval=0.0,
        concurrency=2,
        workers=2,
        master_wav=str(master_wav),
        run_audit=False,
        audit_output=None,
        max_rms_spread=0.8,
        max_half_swing=4.0,
    )
    asyncio.run(vm.cmd_build(args))

    # Verify Remotion TS output
    ts_text = out_ts.read_text("utf-8")
    assert "export const TIMELINE =" in ts_text
    assert "export type ChapterTimeline =" in ts_text

    # Verify streaming master WAV equals concatenation of shot WAVs
    assert master_wav.is_file()
    m_data, m_sr = sf.read(str(master_wav), dtype="float32")
    s1_data, _ = sf.read(str(audio_dir / "shots" / "shot-01.wav"), dtype="float32")
    s2_data, _ = sf.read(str(audio_dir / "shots" / "shot-02.wav"), dtype="float32")
    assert m_sr == vm.SR
    assert m_data.size == s1_data.size + s2_data.size
    assert np.allclose(m_data, np.concatenate([s1_data, s2_data]), atol=1e-4)

    # Validation error branches
    bad_args = argparse.Namespace(**vars(args))
    bad_args.manifest = str(tmp_path / "nope.json")
    with pytest.raises(FileNotFoundError):
        asyncio.run(vm.cmd_build(bad_args))

    bad_fps = tmp_path / "bad_fps.json"
    bad_fps.write_text(json.dumps({"fps": 0, "shots": [{"id": "s1", "segments": ["a"]}]}), encoding="utf-8")
    bad_args.manifest = str(bad_fps)
    with pytest.raises(ValueError, match="fps"):
        asyncio.run(vm.cmd_build(bad_args))

    empty_shots = tmp_path / "empty_shots.json"
    empty_shots.write_text(json.dumps({"fps": 30, "shots": []}), encoding="utf-8")
    bad_args.manifest = str(empty_shots)
    with pytest.raises(ValueError, match="shots"):
        asyncio.run(vm.cmd_build(bad_args))

    empty_segs = tmp_path / "empty_segs.json"
    empty_segs.write_text(json.dumps({"fps": 30, "shots": [{"id": "s1", "segments": []}]}), encoding="utf-8")
    bad_args.manifest = str(empty_segs)
    with pytest.raises(ValueError, match="empty 'segments'"):
        asyncio.run(vm.cmd_build(bad_args))

    bad_seg_type = tmp_path / "bad_seg_type.json"
    bad_seg_type.write_text(json.dumps({"fps": 30, "shots": [{"id": "s1", "segments": [123]}]}), encoding="utf-8")
    bad_args.manifest = str(bad_seg_type)
    with pytest.raises(TypeError, match="Invalid segment entry"):
        asyncio.run(vm.cmd_build(bad_args))


def test_cmd_audit_failure_branches_and_main_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audio_dir = tmp_path / "audio"
    (audio_dir / "segments").mkdir(parents=True)
    (audio_dir / "shots").mkdir(parents=True)

    # Missing timeline
    with pytest.raises(FileNotFoundError):
        vm.cmd_audit(argparse.Namespace(timeline=str(tmp_path / "nope.json"), audio_dir=str(audio_dir), max_rms_spread=0.8, max_half_swing=4.0, workers=1, output=str(tmp_path / "a.json")))

    # Bad fps
    bad_tl = tmp_path / "bad_tl.json"
    bad_tl.write_text(json.dumps({"fps": 0, "shots": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="fps"):
        vm.cmd_audit(argparse.Namespace(timeline=str(bad_tl), audio_dir=str(audio_dir), max_rms_spread=0.8, max_half_swing=4.0, workers=1, output=str(tmp_path / "a.json")))

    # Missing shot wav, shot duration mismatch, missing segment wav, excessive rms spread -> SystemExit(1)
    vm.write_pcm16_wav(audio_dir / "shots" / "s1.wav", make_sine(1.0))
    vm.write_pcm16_wav(audio_dir / "segments" / "s1_seg00.wav", vm.level_and_trim_samples(make_speech_like(1.5), target_rms_db=-16.0))
    vm.write_pcm16_wav(audio_dir / "segments" / "s1_seg01.wav", vm.level_and_trim_samples(make_speech_like(1.5), target_rms_db=-22.0))
    tl = {
        "fps": 30,
        "shots": [
            {
                "id": "s1",
                "durationInFrames": 60,  # mismatch vs 1.0s wav
                "segments": [
                    {"index": 0, "text": "这是一段正常测试语音"},
                    {"index": 1, "text": "这是另一段音量不同的语音"},
                    {"index": 2, "text": "缺失段落"},
                ],
            },
            {"id": "s2", "durationInFrames": 30, "segments": []},  # missing shot wav
        ],
    }
    tl_path = tmp_path / "tl_fail.json"
    tl_path.write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
    audit_out = tmp_path / "audit_fail.json"
    with pytest.raises(SystemExit) as exc_info:
        vm.cmd_audit(argparse.Namespace(timeline=str(tl_path), audio_dir=str(audio_dir), max_rms_spread=0.8, max_half_swing=4.0, workers=2, output=str(audit_out)))
    assert exc_info.value.code == 1
    rep = json.loads(audit_out.read_text("utf-8"))
    issues = {v["issue"] for v in rep["violations"]}
    assert "shot_duration_mismatch" in issues
    assert "missing_shot_wav" in issues
    assert "missing_segment_wav" in issues
    assert "excessive_cross_segment_rms_spread" in issues

    # CLI main() dispatch: level + audit + build + error exit
    src_wav = tmp_path / "cli_in.wav"
    vm.write_pcm16_wav(src_wav, make_speech_like(1.0))
    monkeypatch.setattr(sys, "argv", ["voiceover_master.py", "level", "--input", str(src_wav), "--output-wav", str(tmp_path / "cli_out.wav"), "--output", str(tmp_path / "cli_rep.json")])
    vm.main()
    assert (tmp_path / "cli_out.wav").is_file()

    # main() error handling exits with 1
    monkeypatch.setattr(sys, "argv", ["voiceover_master.py", "audit", "--timeline", str(tmp_path / "missing_tl.json"), "--audio-dir", str(audio_dir), "--output", str(tmp_path / "err.json")])
    with pytest.raises(SystemExit) as exc_err:
        vm.main()
    assert exc_err.value.code == 1

    # main() build dispatch
    fake_prov = FakeTTSProvider(duration_sec=1.5, amp=0.25)
    monkeypatch.setattr(vm, "create_tts_provider", lambda name="edge": fake_prov)
    monkeypatch.setattr(vm, "default_rate_limit_lock_path", lambda provider="edge": tmp_path / f"rl_{provider}.lock")
    m_cli = tmp_path / "cli_manifest.json"
    m_cli.write_text(json.dumps({"fps": 30, "shots": [{"id": "s1", "segments": ["命令行构建测试"]}]}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["voiceover_master.py", "build", "--manifest", str(m_cli), "--audio-dir", str(tmp_path / "cli_audio"), "--output", str(tmp_path / "cli_tl.json"), "--min-interval", "0"])
    vm.main()
    assert (tmp_path / "cli_tl.json").is_file()


# ---------------------------------------------------------------------------
# [R-18] Temp file cleanup on BaseException (CancelledError / KeyboardInterrupt)
# ---------------------------------------------------------------------------


def test_ensure_raw_tts_cleans_up_temp_file_on_base_exception(tmp_path: Path) -> None:
    sem = asyncio.Semaphore(2)
    lock_p = tmp_path / "rl.lock"

    class CancelProv(vm.TTSProvider):
        name = "cancel"

        def __init__(self, exc_cls: type[BaseException]) -> None:
            self.exc_cls = exc_cls

        async def synthesize_to_file(self, text: str, voice: str, rate: str, out_path: Path) -> None:
            out_path.write_bytes(b"partial-bytes")
            raise self.exc_cls()

    for idx, exc_cls in enumerate((asyncio.CancelledError, KeyboardInterrupt)):
        work_dir = tmp_path / f"case_{idx}"
        work_dir.mkdir()
        with pytest.raises(exc_cls):
            asyncio.run(
                vm.ensure_raw_tts_with_pcm(
                    sem=sem,
                    voice="zh-CN-YunxiNeural",
                    rate="+0%",
                    tts_text="取消测试文本",
                    out_raw=work_dir / "seg00_raw.mp3",
                    meta_path=work_dir / "seg00_raw.meta",
                    min_interval_sec=0.0,
                    retries=2,
                    provider=CancelProv(exc_cls),
                    lock_path=lock_p,
                )
            )
        leftovers = list(work_dir.glob("*.tmp.mp3"))
        assert leftovers == [], f"Leaked temp files on {exc_cls.__name__}: {leftovers}"


# ---------------------------------------------------------------------------
# [R-19] In-place master audio mixing & LUFS normalization
# ---------------------------------------------------------------------------


def test_in_place_master_mixing_and_lufs_and_assemble_master_wav(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. normalize_master_lufs: default in_place=False does not mutate input; in_place=True reuses buffer
    sig_ro = make_sine(duration_sec=1.0, freq_hz=440.0, amp=0.15)
    sig_orig = sig_ro.copy()
    out_copy, _, _ = vm.normalize_master_lufs(sig_ro, target_lufs=-14.0)
    assert out_copy is not sig_ro
    assert np.array_equal(sig_ro, sig_orig)

    sig_ip = sig_orig.copy()
    out_ip, _, _ = vm.normalize_master_lufs(sig_ip, target_lufs=-14.0, in_place=True)
    assert out_ip is sig_ip
    assert np.allclose(out_ip, out_copy, atol=1e-6)

    # 2. mix_master_with_bgm_and_sfx: default in_place=False preserves voice; in_place=True reuses buffer
    voice_orig = make_speech_like(duration_sec=1.5, amp_first=0.2, amp_second=0.2)
    voice_copy_in = voice_orig.copy()
    mixed_copy, _ = vm.mix_master_with_bgm_and_sfx(voice_copy_in, target_lufs=-14.0)
    assert mixed_copy is not voice_copy_in
    assert np.array_equal(voice_copy_in, voice_orig)

    voice_ip = voice_orig.copy()
    mixed_ip, _ = vm.mix_master_with_bgm_and_sfx(voice_ip, target_lufs=-14.0, in_place=True)
    assert mixed_ip is voice_ip
    assert np.allclose(mixed_ip, mixed_copy, atol=1e-6)

    # 3. assemble_master_wav passes in_place=True
    captured_in_place: list[bool] = []
    orig_mix = vm.mix_master_with_bgm_and_sfx

    def spy_mix(*args: Any, **kwargs: Any) -> Any:
        captured_in_place.append(bool(kwargs.get("in_place", False)))
        return orig_mix(*args, **kwargs)

    monkeypatch.setattr(vm, "mix_master_with_bgm_and_sfx", spy_mix)

    audio_dir = tmp_path / "audio"
    shots_dir = audio_dir / "shots"
    shots_dir.mkdir(parents=True)
    vm.write_pcm16_wav(shots_dir / "shot-01.wav", make_sine(duration_sec=1.0, freq_hz=440.0, amp=0.2))
    vm.assemble_master_wav(
        [{"id": "shot-01", "chapterId": "ch1", "startFrame": 0, "durationInFrames": 30}],
        audio_dir,
        tmp_path / "master.wav",
        total_frames=30,
        fps=30,
        target_lufs=-14.0,
    )
    assert captured_in_place == [True]


# ---------------------------------------------------------------------------
# [R-22] Slow-trickle HTTP TTS deadline & no detached-thread temp/file write
# ---------------------------------------------------------------------------


def test_http_tts_slow_trickle_deadline_and_no_detached_thread_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time as _time

    # 1. _read_http_response_bounded enforces total deadline across slow-trickle chunks
    class SlowTrickleResp:
        def __init__(self) -> None:
            self.calls = 0

        def read(self, n: int = 65536) -> bytes:
            self.calls += 1
            _time.sleep(0.03)
            return b"x" * 16 if self.calls < 10 else b""

    deadline = _time.monotonic() + 0.05
    with pytest.raises(TimeoutError):
        vm._read_http_response_bounded(SlowTrickleResp(), deadline=deadline)

    # 2. OpenAI & Azure providers must NOT write out_path from a detached thread after timeout
    class DelayedResp:
        def __init__(self, delay: float) -> None:
            self.delay = delay

        def __enter__(self) -> "DelayedResp":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def read(self, n: int = -1) -> bytes:
            _time.sleep(self.delay)
            return b"LATE_PAYLOAD" * 100

    monkeypatch.setattr(vm.urllib.request, "urlopen", lambda req, timeout=60: DelayedResp(0.15))

    oa_out = tmp_path / "oa_late.mp3"
    oa = vm.OpenAICompatibleTTSProvider(api_base="https://api.example.com/v1", api_key="sk-k", timeout=0.04)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(oa.synthesize_to_file("hi", "alloy", "+0%", oa_out))

    az_out = tmp_path / "az_late.mp3"
    az = vm.AzureSpeechTTSProvider(key="k", region="eastasia", timeout=0.04)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(az.synthesize_to_file("hi", "zh-CN-YunxiNeural", "+0%", az_out))

    # Wait past the detached thread's completion and verify nothing was written to disk
    _time.sleep(0.25)
    assert not oa_out.exists()
    assert not az_out.exists()
    assert list(tmp_path.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# [R-24] measure_integrated_lufs returns -70.0 on empty array (never NaN)
# ---------------------------------------------------------------------------


def test_measure_integrated_lufs_empty_array_returns_minus_70() -> None:
    empty = np.zeros(0, dtype=np.float32)
    val = vm.measure_integrated_lufs(empty)
    assert val == -70.0
    assert not np.isnan(val)


# ---------------------------------------------------------------------------
# [R-26] Uncapped TTS backoff & retries <= 0
# ---------------------------------------------------------------------------


def test_ensure_raw_tts_retries_clamped_to_at_least_one_and_backoff_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sem = asyncio.Semaphore(2)
    lock_p = tmp_path / "rl.lock"

    # 1. retries=0 and retries=-3 must still execute at least 1 attempt
    for bad_retries in (0, -3):
        prov = FakeTTSProvider(duration_sec=1.5)
        newly, pcm = asyncio.run(
            vm.ensure_raw_tts_with_pcm(
                sem=sem,
                voice="zh-CN-YunxiNeural",
                rate="+0%",
                tts_text="这是一段重试下限测试文本",
                out_raw=tmp_path / f"r_{bad_retries}.mp3",
                meta_path=tmp_path / f"r_{bad_retries}.meta",
                min_interval_sec=0.0,
                retries=bad_retries,
                provider=prov,
                lock_path=lock_p,
            )
        )
        assert newly is True
        assert pcm is not None
        assert len(prov.calls) == 1

    # 2. High retry count caps wait_sec at 30.0 + uniform(0.1, 0.8)
    slept: list[float] = []

    async def fake_sleep(sec: float) -> None:
        slept.append(sec)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    prov_many = FakeTTSProvider(fail_effects=[OSError("net")] * 8)
    newly, _ = asyncio.run(
        vm.ensure_raw_tts_with_pcm(
            sem=sem,
            voice="zh-CN-YunxiNeural",
            rate="+0%",
            tts_text="这是一段退避上限测试文本",
            out_raw=tmp_path / "cap.mp3",
            meta_path=tmp_path / "cap.meta",
            min_interval_sec=0.0,
            retries=10,
            provider=prov_many,
            lock_path=lock_p,
        )
    )
    assert newly is True
    assert len(slept) == 8
    assert all(s <= 30.81 for s in slept), f"Uncapped backoff detected: {slept}"
    # Attempts 5, 6, 7 have 2**attempt >= 32 -> capped at 30.0 + [0.1, 0.8]
    assert all(30.1 <= s <= 30.8 for s in slept[5:])


# ---------------------------------------------------------------------------
# [R-27] Reject cleartext API key over non-loopback http://
# ---------------------------------------------------------------------------


def test_openai_tts_rejects_cleartext_api_key_over_non_loopback_http(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TTS_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    # Non-loopback http:// with API key must be rejected
    with pytest.raises(ValueError, match="http://"):
        vm.OpenAICompatibleTTSProvider(api_base="http://api.example.com/v1", api_key="sk-secret")

    with pytest.raises(ValueError, match="http://"):
        vm.OpenAICompatibleTTSProvider(api_base="http://10.0.0.5:8000/v1", api_key="sk-secret")

    # https:// with API key is allowed
    p_https = vm.OpenAICompatibleTTSProvider(api_base="https://api.example.com/v1", api_key="sk-secret")
    assert p_https.api_base == "https://api.example.com/v1"

    # Loopback http:// hosts with API key are allowed
    for local_url in (
        "http://localhost:8000/v1",
        "http://127.0.0.1:8000/v1",
        "http://[::1]:8000/v1",
    ):
        p_local = vm.OpenAICompatibleTTSProvider(api_base=local_url, api_key="sk-secret")
        assert p_local.api_base == local_url

    # Non-loopback http:// WITHOUT API key is allowed
    p_nokey = vm.OpenAICompatibleTTSProvider(api_base="http://internal-tts.lan/v1", api_key="")
    assert p_nokey.api_key == ""


# ---------------------------------------------------------------------------
# [R-28] No misleading "retrying in" log on final attempt & CLI error class / DEBUG traceback
# ---------------------------------------------------------------------------


def test_final_attempt_no_retrying_log_and_cli_error_class_and_debug_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def no_sleep(_sec: float) -> None:
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    sem = asyncio.Semaphore(2)
    lock_p = tmp_path / "rl.lock"

    # 1. With retries=2 and 2 failures, "retrying in" should be logged only ONCE (attempt 1/2), not on final attempt 2/2
    prov = FakeTTSProvider(fail_effects=[OSError("boom-1"), OSError("boom-2")])
    with pytest.raises(RuntimeError, match="after 2 attempts"):
        asyncio.run(
            vm.ensure_raw_tts(
                sem=sem,
                voice="zh-CN-YunxiNeural",
                rate="+0%",
                tts_text="测试文本",
                out_raw=tmp_path / "fail.mp3",
                meta_path=tmp_path / "fail.meta",
                min_interval_sec=0.0,
                retries=2,
                provider=prov,
                lock_path=lock_p,
            )
        )
    err_out = capsys.readouterr().err
    assert err_out.count("retrying in") == 1
    assert "attempt 2/2" not in err_out

    # 2. main() prints ERROR (<ClassName>): <msg> without traceback when DEBUG != "1"
    monkeypatch.delenv("DEBUG", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        ["voiceover_master.py", "audit", "--timeline", str(tmp_path / "missing.json"), "--audio-dir", str(tmp_path), "--output", str(tmp_path / "o.json")],
    )
    with pytest.raises(SystemExit) as exc1:
        vm.main()
    assert exc1.value.code == 1
    stderr_no_debug = capsys.readouterr().err
    assert "ERROR (FileNotFoundError):" in stderr_no_debug
    assert "Traceback" not in stderr_no_debug

    # 3. main() prints traceback when DEBUG=1
    monkeypatch.setenv("DEBUG", "1")
    with pytest.raises(SystemExit) as exc2:
        vm.main()
    assert exc2.value.code == 1
    stderr_debug = capsys.readouterr().err
    assert "ERROR (FileNotFoundError):" in stderr_debug
    assert "Traceback (most recent call last):" in stderr_debug




