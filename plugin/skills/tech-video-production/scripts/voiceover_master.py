#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = [
#   "edge-tts>=7.0.0,<8.0.0",
#   "miniaudio>=1.60,<2.0",
#   "numpy>=2.0.0,<3.0.0",
#   "scipy>=1.14.0,<2.0.0",
#   "soundfile>=0.12.1,<1.0.0",
# ]
# ///
"""Broadcast-grade Edge TTS voiceover synthesis, in-process audio decoding,
vectorized zero-cutoff PCM trimming, lookahead loudness leveling, lossless WAV
assembly, and acoustic QA CLI.

Architecture (In-Process GIL-Releasing C + Vectorized NumPy/SciPy Engine):
  - Decoding  : soundfile (libsndfile) fast path for 24kHz WAV + miniaudio CFFI
                in-process decoder/resampler for MP3/WAV/FLAC/OGG (ffmpeg only
                used as a last-resort fallback for exotic containers like M4A/MP4).
  - DSP       : Vectorized float32 NumPy + SciPy C filters (prefix-sum gated speech
                envelope, uniform_filter1d Gaussian gain smoothing, minimum_filter1d
                B-spline zero-overshoot 5ms lookahead soft limiter).
  - Threading : Multi-threaded ThreadPoolExecutor across segments (releases GIL in
                miniaudio, libsndfile, NumPy, and SciPy; ~120x faster than spawning
                ffmpeg subprocesses + pure-Python sample loops).

Subcommands:
  - build : Synthesize (with hash cache & cross-process rate limit), level in parallel,
            assemble lossless per-shot WAVs, and export timeline JSON / Remotion TS.
  - level : Apply zero-cutoff trimming + lookahead broadcast leveling to an existing
            audio file or directory of audio files in parallel.
  - audit : Audit segment & shot WAVs in parallel for loudness spread, intra-sentence
            volume drop, clipped tail syllables, true-peak headroom, and speaking rate.
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import miniaudio
import numpy as np
import soundfile as sf

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from pipeline_common import (  # noqa: E402
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    count_spoken_units as _common_count_spoken_units,
    file_lock,
    find_bin,
    load_pronunciation_dict as _common_load_pronunciation_dict,
    safe_child_path,
    validate_shot_id,
)

SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_DICT_PATH = SKILL_ROOT / "references" / "pronunciation-dict.json"
DEFAULT_RATE_LIMIT_LOCK_DIR = Path.home() / ".cache" / "tech-video-studio"
MAX_TTS_RESPONSE_BYTES = 16 * 1024 * 1024  # 16 MiB upper bound on HTTP TTS response payloads
AZURE_REGION_RE = re.compile(r"^[a-z0-9-]{2,32}$")

SR = 24000
DIGITAL_PAD_THRESHOLD_DB = -60.0  # Pure digital silence boundary in 10ms peak windows
HEAD_MARGIN_SEC = 0.045           # 45ms leading unvoiced consonant guard
TAIL_MARGIN_SEC = 0.150           # 150ms trailing tone-drop & breath decay guard
DEFAULT_WORKERS = min(8, max(2, os.cpu_count() or 4))

# Controlled prosody & emphasis dynamics (keeps broadcast stability while allowing expressive delivery)
EMPHASIS_RMS_OFFSET_DB: dict[str, float] = {
    "normal": 0.0,
    "key": 1.2,
    "aside": -1.2,
}
KEY_EMPHASIS_PRE_PAUSE_SEC = 0.15


def resolve_segment_prosody(item: Any, default_rate: str) -> dict[str, Any]:
    """Extracts optional per-segment emphasis, pauseAfterSec (clamped [0.0, 3.0]), and rate."""
    if not isinstance(item, dict):
        return {
            "emphasis": "normal",
            "targetRmsOffsetDb": 0.0,
            "pauseAfterSec": None,
            "rate": default_rate,
        }

    raw_emph = item.get("emphasis")
    emphasis = "normal" if raw_emph is None else str(raw_emph).strip().lower()
    if emphasis not in EMPHASIS_RMS_OFFSET_DB:
        raise ValueError(
            f"Unsupported segment emphasis '{raw_emph}'. Allowed: {', '.join(sorted(EMPHASIS_RMS_OFFSET_DB))}"
        )

    raw_pause = item.get("pauseAfterSec")
    pause_after: float | None = None
    if raw_pause is not None:
        pause_after = round(max(0.0, min(3.0, float(raw_pause))), 3)

    raw_rate = item.get("rate")
    seg_rate = str(raw_rate).strip() if raw_rate is not None and str(raw_rate).strip() else default_rate

    return {
        "emphasis": emphasis,
        "targetRmsOffsetDb": EMPHASIS_RMS_OFFSET_DB[emphasis],
        "pauseAfterSec": pause_after,
        "rate": seg_rate,
    }


def default_rate_limit_lock_path(provider: str = "edge") -> Path:
    """Return per-provider rate-limit lock path under user cache dir (outside /tmp)."""
    safe_prov = re.sub(r"[^A-Za-z0-9_-]+", "_", (provider or "edge").strip().lower()) or "edge"
    return DEFAULT_RATE_LIMIT_LOCK_DIR / f"ratelimit_{safe_prov}.lock"


class RateLimitError(RuntimeError):
    """Raised when Edge TTS rate limiting or stream throttling persists after retries."""


class AudioIntegrityError(RuntimeError):
    """Raised when synthesized or decoded audio fails completeness / speaking-rate checks."""


def find_ffmpeg_optional() -> str | None:
    try:
        return find_bin("ffmpeg")
    except FileNotFoundError:
        return None


def load_pronunciation_dict(extra_dict_path: str | None, inline_dict: dict[str, str] | None) -> list[tuple[str, str]]:
    merged: dict[str, str] = {}
    merged.update(_common_load_pronunciation_dict(DEFAULT_DICT_PATH))
    if extra_dict_path:
        p = Path(extra_dict_path)
        if not p.is_file():
            raise FileNotFoundError(f"Custom pronunciation dictionary not found: {p}")
        merged.update(_common_load_pronunciation_dict(p))
    if inline_dict:
        for k, v in inline_dict.items():
            if not k.startswith("_") and isinstance(v, str):
                merged[k] = v
    # Sort longest keys first so specific phrases ("托管子进程") match before substrings
    return sorted(merged.items(), key=lambda kv: len(kv[0]), reverse=True)


def normalize_for_tts(display_text: str, rules: list[tuple[str, str]]) -> str:
    out = display_text
    for src_tok, dst_tok in rules:
        out = out.replace(src_tok, dst_tok)
    # Split remaining lowercase hyphenated identifiers like foo-bar -> foo bar for cleaner English prosody
    out = re.sub(r"\b([a-z]{2,})-([a-z]{2,})(?:-([a-z]{2,}))?\b", lambda m: " ".join(g for g in m.groups() if g), out)
    return out


def count_spoken_units(text: str) -> float:
    """Counts CJK characters + English words/numbers to estimate reasonable speaking rate."""
    return _common_count_spoken_units(text, minimum=1.0)


def reserve_cross_process_rate_limit_wait(
    min_interval_sec: float,
    *,
    provider: str = "edge",
    lock_path: Path | None = None,
) -> float:
    """Reserves the next allowed monotonic send timestamp inside the OS file lock and returns wait seconds.

    Reads and writes strictly through the locked file handle `fh` (safe under Windows mandatory locking)
    and releases the lock immediately without sleeping inside the critical section.
    """
    if min_interval_sec <= 0:
        return 0.0
    target_lock = lock_path or default_rate_limit_lock_path(provider)
    target_lock.parent.mkdir(parents=True, exist_ok=True)
    # Create with 0o600 permissions before acquiring advisory lock
    fd = os.open(str(target_lock), os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    try:
        os.chmod(target_lock, 0o600)
    except OSError:
        pass
    with file_lock(target_lock) as fh:
        fh.seek(0)
        content = fh.read().strip()
        now_mono = time.monotonic()
        wait_sec = 0.0
        reserved_mono = now_mono
        if content:
            try:
                last_mono = float(content)
                max_reasonable_future = max(60.0, float(min_interval_sec) * 100.0)
                if last_mono <= now_mono + max_reasonable_future:
                    next_slot = last_mono + float(min_interval_sec)
                    if next_slot > now_mono:
                        wait_sec = next_slot - now_mono
                        reserved_mono = next_slot
            except ValueError:
                pass
        fh.seek(0)
        fh.truncate()
        fh.write(f"{reserved_mono:.6f}\n")
        fh.flush()
    return wait_sec


def cross_process_rate_limit_wait(
    min_interval_sec: float,
    *,
    provider: str = "edge",
    lock_path: Path | None = None,
) -> None:
    """Enforces cross-process rate limiting via OS file lock + monotonic timestamp state (POSIX & Windows)."""
    wait_sec = reserve_cross_process_rate_limit_wait(
        min_interval_sec,
        provider=provider,
        lock_path=lock_path,
    )
    if wait_sec > 0:
        time.sleep(wait_sec)


def decode_mono_f32(audio_path: Path) -> np.ndarray:
    """In-process GIL-releasing audio decoder returning 24 kHz mono float32 ndarray.

    Tier 1a: soundfile (libsndfile) zero-resample fast path for native 24 kHz WAVs.
    Tier 1b: miniaudio CFFI in-process C decoder + resampler (MP3, WAV, FLAC, OGG).
    Tier 2 : soundfile + scipy.signal.resample_poly (AIFF, CAF, W64, Opus/OGG variants).
    Tier 3 : ffmpeg subprocess fallback for AAC/M4A/MP4 containers.
    """
    suffix = audio_path.suffix.lower()
    errors: list[tuple[str, str]] = []

    # Fast path for already-24kHz WAVs (e.g. during `audit`)
    if suffix == ".wav":
        try:
            data, sr = sf.read(str(audio_path), dtype="float32", always_2d=False)
            if data.ndim > 1:
                data = np.mean(data, axis=1, dtype=np.float32)
            if sr == SR:
                if data.size == 0:
                    raise AudioIntegrityError(f"Decoded 0 PCM samples from {audio_path}")
                return np.ascontiguousarray(data, dtype=np.float32)
        except AudioIntegrityError:
            raise
        except Exception as exc:
            errors.append(("soundfile_24k", repr(exc)))

    # Primary in-process C decoder + resampler (releases GIL; ~16ms for 85 MP3s on 8 threads)
    if suffix in {".mp3", ".wav", ".flac", ".ogg"}:
        try:
            decoded = miniaudio.decode_file(
                str(audio_path),
                output_format=miniaudio.SampleFormat.FLOAT32,
                nchannels=1,
                sample_rate=SR,
            )
            arr = np.frombuffer(decoded.samples, dtype=np.float32).copy()
            if arr.size == 0:
                raise AudioIntegrityError(f"Decoded 0 PCM samples from {audio_path}")
            return arr
        except AudioIntegrityError:
            raise
        except Exception as exc:
            errors.append(("miniaudio", repr(exc)))

    # Secondary in-process libsndfile + polyphase resampler
    try:
        data, sr = sf.read(str(audio_path), dtype="float32", always_2d=False)
        if data.ndim > 1:
            data = np.mean(data, axis=1, dtype=np.float32)
        if data.size == 0:
            raise AudioIntegrityError(f"Decoded 0 PCM samples from {audio_path}")
        if sr != SR:
            from scipy.signal import resample_poly

            g = math.gcd(int(sr), SR)
            data = resample_poly(data, SR // g, int(sr) // g).astype(np.float32, copy=False)
        return np.ascontiguousarray(data, dtype=np.float32)
    except AudioIntegrityError:
        raise
    except Exception as exc:
        errors.append(("soundfile", repr(exc)))

    # Last-resort fallback for M4A / AAC / MP4 video containers
    ffmpeg_bin = find_ffmpeg_optional()
    if not ffmpeg_bin:
        errors.append(("ffmpeg", "ffmpeg executable not found"))
        detail = "; ".join(f"{name}: {err}" for name, err in errors)
        raise RuntimeError(f"Cannot decode {audio_path.name} ({detail})")
    try:
        pcm_bytes = subprocess.check_output(
            [ffmpeg_bin, "-v", "error", "-i", str(audio_path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
            timeout=120,
        )
    except Exception as exc:
        errors.append(("ffmpeg", repr(exc)))
        detail = "; ".join(f"{name}: {err}" for name, err in errors)
        raise RuntimeError(f"Cannot decode {audio_path.name} ({detail})") from exc
    arr = np.frombuffer(pcm_bytes, dtype=np.float32).copy()
    if arr.size == 0:
        raise AudioIntegrityError(f"Decoded 0 PCM samples from {audio_path}")
    return arr


def _window_peaks_db_10ms(samples: np.ndarray) -> np.ndarray:
    win10 = SR // 100  # 240 samples = 10ms
    n = samples.size
    pad_len = (-n) % win10
    abs_s = np.abs(samples)
    if pad_len:
        abs_s = np.pad(abs_s, (0, pad_len))
    return 20.0 * np.log10(np.max(abs_s.reshape(-1, win10), axis=1) + 1e-9)


def _window_mean_sq(samples: np.ndarray, win: int) -> np.ndarray:
    n = samples.size
    n_full = (n // win) * win
    if n_full > 0:
        blocks = samples[:n_full].reshape(-1, win)
        ms = np.mean(blocks * blocks, axis=1, dtype=np.float64)
        if n > n_full:
            rem = samples[n_full:]
            ms = np.append(ms, float(np.mean(rem * rem, dtype=np.float64)))
        return ms
    return np.array([float(np.mean(samples * samples, dtype=np.float64))], dtype=np.float64)


class TTSProvider:
    """Pluggable TTS synthesis provider interface (Edge / OpenAI-compatible / Azure SSML)."""

    name: str = "base"

    def describe(self, voice: str, rate: str, min_interval_sec: float) -> str:
        return f"{self.name} (voice={voice}, rate={rate}, min_interval={min_interval_sec}s)"

    async def synthesize_to_file(self, text: str, voice: str, rate: str, out_path: Path) -> None:
        raise NotImplementedError


class EdgeTTSProvider(TTSProvider):
    name = "edge"

    def __init__(self, timeout: float = 60.0) -> None:
        self.timeout = timeout

    def describe(self, voice: str, rate: str, min_interval_sec: float) -> str:
        return f"wss://speech.platform.bing.com (edge-tts voice={voice}, rate={rate}, min_interval={min_interval_sec}s)"

    async def synthesize_to_file(
        self,
        text: str,
        voice: str,
        rate: str,
        out_path: Path,
        *,
        timeout: float | None = None,
    ) -> None:
        import edge_tts

        eff_timeout = self.timeout if timeout is None else timeout
        comm = edge_tts.Communicate(text, voice=voice, rate=rate)
        await asyncio.wait_for(comm.save(str(out_path)), timeout=eff_timeout)


def _read_http_response_bounded(
    resp: Any,
    max_bytes: int | None = None,
    chunk_size: int = 65536,
    deadline: float | None = None,
) -> bytes:
    """Read an HTTP response stream in chunks while enforcing a hard byte ceiling and total deadline."""
    limit = MAX_TTS_RESPONSE_BYTES if max_bytes is None else max_bytes
    chunks: list[bytes] = []
    total = 0
    while True:
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("TTS HTTP response exceeded total timeout deadline")
        try:
            chunk = resp.read(chunk_size)
        except TypeError:
            # Compatibility fallback for minimal test doubles implementing read() with no args
            data = resp.read()
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("TTS HTTP response exceeded total timeout deadline")
            if len(data) > limit:
                raise RuntimeError(f"TTS HTTP response exceeded maximum allowed size ({limit} bytes)")
            return data
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("TTS HTTP response exceeded total timeout deadline")
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise RuntimeError(f"TTS HTTP response exceeded maximum allowed size ({limit} bytes)")
        chunks.append(chunk)
    return b"".join(chunks)


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _validate_http_api_base(api_base: str, *, has_api_key: bool = False) -> str:
    parsed = urllib.parse.urlparse(api_base)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(
            f"Invalid TTS api_base {api_base!r}: scheme must be http or https with a non-empty host"
        )
    if has_api_key and scheme == "http":
        host = (parsed.hostname or "").lower()
        if host not in _LOOPBACK_HOSTS:
            raise ValueError(
                f"Refusing to send Authorization Bearer API key over cleartext http:// to non-loopback host {host!r} "
                f"(api_base={api_base!r}). Use https:// or a loopback host (localhost, 127.0.0.1, ::1)."
            )
    return api_base


def _validate_azure_region(region: str) -> str:
    if not AZURE_REGION_RE.match(region):
        raise ValueError(
            f"Invalid Azure Speech region {region!r}: must match {AZURE_REGION_RE.pattern}"
        )
    return region


class OpenAICompatibleTTSProvider(TTSProvider):
    """Works with OpenAI TTS, CosyVoice, Fish Speech, Kokoro, or any OpenAI-compatible /v1/audio/speech server."""

    name = "openai"

    def __init__(
        self,
        api_base: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        raw_base = (api_base or os.environ.get("TTS_API_BASE") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = (
            api_key
            if api_key is not None
            else (os.environ.get("TTS_API_KEY") or os.environ.get("OPENAI_API_KEY") or "")
        )
        self.api_base = _validate_http_api_base(raw_base, has_api_key=bool(self.api_key))
        self.model = model or os.environ.get("TTS_MODEL") or "tts-1"
        self.timeout = float(timeout)

    @staticmethod
    def _rate_to_speed(rate: str) -> float:
        m = re.match(r"^([+-]?\d+(?:\.\d+)?)%$", rate.strip())
        if not m:
            return 1.0
        return max(0.5, min(2.0, 1.0 + float(m.group(1)) / 100.0))

    def _call_sync(self, text: str, voice: str, rate: str) -> bytes:
        api_base = _validate_http_api_base(self.api_base, has_api_key=bool(self.api_key))
        url = f"{api_base}/audio/speech" if not api_base.endswith("/audio/speech") else api_base
        payload = json.dumps({
            "model": self.model,
            "input": text,
            "voice": voice,
            "speed": self._rate_to_speed(rate),
            "response_format": "mp3",
        }).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        deadline = time.monotonic() + self.timeout
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return _read_http_response_bounded(resp, deadline=deadline)

    async def synthesize_to_file(self, text: str, voice: str, rate: str, out_path: Path) -> None:
        data = await asyncio.wait_for(
            asyncio.to_thread(self._call_sync, text, voice, rate),
            timeout=self.timeout,
        )
        atomic_write_bytes(out_path, data)


def _xml_attr_escape(value: str) -> str:
    """Escape XML special chars including both single and double quotes for safe attribute interpolation."""
    return xml_escape(value, {'"': "&quot;", "'": "&apos;"})


class AzureSpeechTTSProvider(TTSProvider):
    """Official Azure AI Speech REST + SSML provider (requires AZURE_SPEECH_KEY & AZURE_SPEECH_REGION)."""

    name = "azure"

    def __init__(
        self,
        key: str | None = None,
        region: str | None = None,
        *,
        allow_ssml: bool = False,
        timeout: float = 60.0,
    ) -> None:
        self.key = key or os.environ.get("AZURE_SPEECH_KEY") or ""
        raw_region = region if region is not None else (os.environ.get("AZURE_SPEECH_REGION") or "eastasia")
        self.region = _validate_azure_region(raw_region)
        self.allow_ssml = allow_ssml
        self.timeout = float(timeout)

    def _call_sync(self, text: str, voice: str, rate: str) -> bytes:
        if not self.key:
            raise RuntimeError("AZURE_SPEECH_KEY environment variable is required for --tts-provider azure")
        region = _validate_azure_region(self.region)
        raw_lang = "-".join(voice.split("-")[:2]) if "-" in voice else "zh-CN"
        lang_esc = _xml_attr_escape(raw_lang)
        voice_esc = _xml_attr_escape(voice)
        rate_esc = _xml_attr_escape(rate)
        body_inner = text if self.allow_ssml else xml_escape(text)
        ssml = (
            f"<speak version='1.0' xml:lang='{lang_esc}'>"
            f"<voice name='{voice_esc}'><prosody rate='{rate_esc}'>{body_inner}</prosody></voice>"
            f"</speak>"
        ).encode("utf-8")
        url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
        headers = {
            "Ocp-Apim-Subscription-Key": self.key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "audio-24khz-96kbitrate-mono-mp3",
            "User-Agent": "tech-video-studio",
        }
        req = urllib.request.Request(url, data=ssml, headers=headers, method="POST")
        deadline = time.monotonic() + self.timeout
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return _read_http_response_bounded(resp, deadline=deadline)

    async def synthesize_to_file(self, text: str, voice: str, rate: str, out_path: Path) -> None:
        data = await asyncio.wait_for(
            asyncio.to_thread(self._call_sync, text, voice, rate),
            timeout=self.timeout,
        )
        atomic_write_bytes(out_path, data)


def _is_non_retryable_tts_error(exc: BaseException) -> bool:
    """Return True for permanent client/config errors that should fail fast without retrying."""
    if isinstance(exc, urllib.error.HTTPError) and exc.code in (400, 401, 403, 404):
        return True
    if isinstance(exc, ValueError):
        return True
    if isinstance(exc, RuntimeError) and not isinstance(exc, (AudioIntegrityError, RateLimitError)):
        msg_l = str(exc).lower()
        if any(tok in msg_l for tok in ("key", "credential", "required", "unauthorized", "forbidden", "missing")):
            return True
    return False


def create_tts_provider(provider_name: str = "edge") -> TTSProvider:
    key = (provider_name or "edge").strip().lower()
    if key == "edge":
        return EdgeTTSProvider()
    if key in {"openai", "openai-compatible", "cosyvoice", "fish"}:
        return OpenAICompatibleTTSProvider()
    if key == "azure":
        return AzureSpeechTTSProvider()
    raise ValueError(f"Unsupported TTS provider '{provider_name}'. Supported: edge, openai, azure")


async def ensure_raw_tts_with_pcm(
    sem: asyncio.Semaphore,
    voice: str,
    rate: str,
    tts_text: str,
    out_raw: Path,
    meta_path: Path,
    min_interval_sec: float,
    retries: int = 4,
    provider: TTSProvider | None = None,
    lock_path: Path | None = None,
) -> tuple[bool, np.ndarray | None]:
    """Synthesizes raw TTS MP3 atomically if cache signature differs.

    Returns `(newly_synthesized, decoded_pcm)` so callers can reuse already-decoded PCM
    for newly synthesized clips without decoding the MP3 twice.
    """
    prov = provider or EdgeTTSProvider()
    signature = hashlib.sha256(f"{prov.name}|{voice}|{rate}|{tts_text}".encode("utf-8")).hexdigest()[:20]
    if out_raw.is_file() and out_raw.stat().st_size >= 1000 and meta_path.is_file():
        if meta_path.read_text("utf-8").strip() == signature:
            return False, None

    retries = max(1, int(retries))
    endpoint_desc = prov.describe(voice, rate, min_interval_sec)
    out_raw.parent.mkdir(parents=True, exist_ok=True)
    async with sem:
        for attempt in range(retries):
            wait_rl = await asyncio.to_thread(
                reserve_cross_process_rate_limit_wait,
                min_interval_sec,
                provider=prov.name,
                lock_path=lock_path,
            )
            if wait_rl > 0:
                await asyncio.sleep(wait_rl)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{out_raw.name}.", suffix=".tmp.mp3", dir=str(out_raw.parent))
            os.close(fd)
            tmp_raw = Path(tmp_name)
            try:
                await prov.synthesize_to_file(tts_text, voice=voice, rate=rate, out_path=tmp_raw)
                if not tmp_raw.is_file() or tmp_raw.stat().st_size < 1000:
                    raise AudioIntegrityError(
                        f"TTS provider '{prov.name}' returned truncated/empty MP3 "
                        f"({tmp_raw.stat().st_size if tmp_raw.exists() else 0} bytes)"
                    )
                # In-process C decode + vectorized speaking-rate sanity check (< 0.4ms)
                samples = await asyncio.to_thread(decode_mono_f32, tmp_raw)
                peaks_db = _window_peaks_db_10ms(samples)
                active_wins = np.flatnonzero(peaks_db > DIGITAL_PAD_THRESHOLD_DB)
                if active_wins.size == 0:
                    raise AudioIntegrityError("Decoded TTS stream contains only silence")
                speech_dur = (int(active_wins[-1]) - int(active_wins[0]) + 1) * 0.01
                units = count_spoken_units(tts_text)
                ups = units / max(0.15, speech_dur)
                if ups > 10.5 or (units >= 6 and ups < 1.8):
                    raise AudioIntegrityError(
                        f"Abnormal speaking rate ({ups:.2f} units/s across {speech_dur:.2f}s for {tts_text!r}); "
                        "stream may have dropped words or stalled."
                    )
                os.replace(tmp_raw, out_raw)
                atomic_write_text(meta_path, signature)
                return True, samples
            except Exception as exc:
                tmp_raw.unlink(missing_ok=True)
                if _is_non_retryable_tts_error(exc):
                    raise
                msg = str(exc)
                is_rate_limit = "429" in msg or "Too Many Requests" in msg or "throttl" in msg.lower()
                if attempt == retries - 1:
                    if is_rate_limit:
                        raise RateLimitError(
                            f"Rate limited by {endpoint_desc} after {retries} attempts: {msg}"
                        ) from exc
                    raise RuntimeError(
                        f"TTS synthesis failed from {endpoint_desc} for {tts_text!r} after {retries} attempts: {msg}"
                    ) from exc
                wait_sec = min(30.0, float(2 ** attempt)) + random.uniform(0.1, 0.8)
                print(
                    f"[tech-video-production] {'Rate limit (429)' if is_rate_limit else 'Transient TTS error'} "
                    f"on {out_raw.name}: {msg} — retrying in {wait_sec:.2f}s (attempt {attempt + 1}/{retries})...",
                    file=sys.stderr,
                )
                await asyncio.sleep(wait_sec)
            except BaseException:
                tmp_raw.unlink(missing_ok=True)
                raise
    return False, None


async def ensure_raw_tts(
    sem: asyncio.Semaphore,
    voice: str,
    rate: str,
    tts_text: str,
    out_raw: Path,
    meta_path: Path,
    min_interval_sec: float,
    retries: int = 4,
    provider: TTSProvider | None = None,
    lock_path: Path | None = None,
) -> bool:
    """Synthesizes raw TTS MP3 if cache signature differs. Returns True if newly synthesized."""
    newly, _ = await ensure_raw_tts_with_pcm(
        sem=sem,
        voice=voice,
        rate=rate,
        tts_text=tts_text,
        out_raw=out_raw,
        meta_path=meta_path,
        min_interval_sec=min_interval_sec,
        retries=retries,
        provider=provider,
        lock_path=lock_path,
    )
    return newly


def compute_clip_metrics(samples: np.ndarray) -> dict[str, float]:
    n = samples.size
    dur_sec = n / SR
    ms = _window_mean_sq(samples, SR // 20)  # 50ms windows
    act = ms[10.0 * np.log10(ms + 1e-12) > -42.0]

    if act.size == 0:
        return {
            "durationSec": round(dur_sec, 3),
            "activeRmsDb": -99.0,
            "peakDb": -99.0,
            "firstHalfDb": -99.0,
            "secondHalfDb": -99.0,
            "halfSwingDb": 0.0,
            "tail60msDb": -99.0,
        }

    mean_act_db = float(10.0 * np.log10(np.mean(act)))
    mid = max(1, act.size // 2)
    h1_db = float(10.0 * np.log10(np.mean(act[:mid])))
    h2_slice = act[mid:] if act.size > mid else act
    h2_db = float(10.0 * np.log10(np.mean(h2_slice)))
    peak_db = float(20.0 * np.log10(float(np.max(np.abs(samples))) + 1e-9))

    tail_n = min(n, int(0.060 * SR))
    tail_slice = samples[-tail_n:] if tail_n > 0 else np.zeros(1, dtype=np.float32)
    tail_ms = float(np.mean(tail_slice * tail_slice, dtype=np.float64))
    tail_db = 10.0 * math.log10(tail_ms + 1e-12)

    return {
        "durationSec": round(dur_sec, 3),
        "activeRmsDb": round(mean_act_db, 2),
        "peakDb": round(peak_db, 2),
        "firstHalfDb": round(h1_db, 2),
        "secondHalfDb": round(h2_db, 2),
        "halfSwingDb": round(abs(h1_db - h2_db), 2),
        "tail60msDb": round(tail_db, 2),
    }


def level_and_trim_samples(
    samples: np.ndarray,
    target_rms_db: float = -18.5,
    peak_ceiling_db: float = -2.0,
    pull_strength: float = 0.82,
) -> np.ndarray:
    """Vectorized zero-cutoff digital silence trim + two-stage lookahead broadcast leveler:
      1. Trims only pure digital zero-padding (< -60 dB peak), keeping 45ms head & 150ms tail guard.
      2. Prefix-sum +-320ms gated active-speech envelope leveling (~450ms 3-pass Gaussian smoothing)
         eliminating Edge TTS's 6-10 dB second-half volume drop without pumping or raising pause noise.
      3. Whole-clip gated speech RMS lock to target_rms_db + C-vectorized B-spline zero-overshoot
         5ms lookahead soft limiter + cosine edge fades.
    """
    if samples.size == 0:
        return np.zeros(0, dtype=np.float32)

    from scipy.ndimage import uniform_filter1d

    n = samples.size
    win10 = SR // 100  # 240 samples = 10ms
    peaks_db = _window_peaks_db_10ms(samples)
    active_idx = np.flatnonzero(peaks_db > DIGITAL_PAD_THRESHOLD_DB)
    if active_idx.size > 0:
        first_w = int(active_idx[0])
        last_w = int(active_idx[-1])
    else:
        first_w, last_w = 0, peaks_db.size - 1

    s0 = max(0, first_w * win10 - int(HEAD_MARGIN_SEC * SR))
    s1 = min(n, (last_w + 1) * win10 + int(TAIL_MARGIN_SEC * SR))
    x = samples[s0:s1].astype(np.float32, copy=True)
    m = x.size
    if m == 0:
        return np.zeros(0, dtype=np.float32)

    hop = SR // 50  # 480 samples = 20ms
    hop_ms = _window_mean_sq(x, hop)
    frames_rms_db = 10.0 * np.log10(hop_ms + 1e-12)
    nf = frames_rms_db.size

    act_mask = frames_rms_db > -46.0
    if np.any(act_mask):
        act_sorted = np.sort(frames_rms_db[act_mask])
        base_med = float(act_sorted[act_sorted.size // 2])
    else:
        base_med = -26.0

    # O(N) prefix-sum sliding +-320ms (half_span=16) active speech energy envelope
    half_span = 16
    lin_act = np.where(act_mask, np.power(10.0, frames_rms_db / 10.0), 0.0)
    cnt_ps = np.concatenate(([0], np.cumsum(act_mask.astype(np.int32))))
    lin_ps = np.concatenate(([0.0], np.cumsum(lin_act)))
    idx_arr = np.arange(nf)
    lo_arr = np.maximum(0, idx_arr - half_span)
    hi_arr = np.minimum(nf, idx_arr + half_span + 1)
    win_cnt = cnt_ps[hi_arr] - cnt_ps[lo_arr]
    win_sum = lin_ps[hi_arr] - lin_ps[lo_arr]
    valid = win_cnt >= 3
    win_db = np.where(valid, 10.0 * np.log10(np.maximum(win_sum / np.maximum(win_cnt, 1), 1e-12)), 0.0)

    local_speech_db = np.empty(nf, dtype=np.float64)
    last_valid = base_med
    for idx in range(nf):
        if valid[idx]:
            last_valid = float(win_db[idx])
        local_speech_db[idx] = last_valid

    next_valid = base_med
    for idx in range(nf - 1, -1, -1):
        if valid[idx]:
            next_valid = float(win_db[idx])
        else:
            local_speech_db[idx] = 0.5 * (local_speech_db[idx] + next_valid)

    g_db = np.clip(pull_strength * (target_rms_db - local_speech_db), -6.0, 10.0)
    for _ in range(3):
        g_db = uniform_filter1d(g_db, size=11, mode="nearest")

    sample_fpos = np.arange(m, dtype=np.float32) / np.float32(hop)
    gdb_interp = np.interp(sample_fpos, np.arange(nf, dtype=np.float32), g_db.astype(np.float32))
    y = x * np.power(np.float32(10.0), gdb_interp / np.float32(20.0))

    # Lock whole-clip gated active speech RMS to target_rms_db
    y_hop_ms = _window_mean_sq(y, hop)
    y_act = y_hop_ms[10.0 * np.log10(y_hop_ms + 1e-12) > -42.0]
    if y_act.size > 0:
        cur_rms_db = float(10.0 * np.log10(np.mean(y_act)))
        trim_gain = np.float32(10.0 ** ((target_rms_db - cur_rms_db) / 20.0))
        y *= trim_gain

    if y.size > 0:
        y = _apply_lookahead_limiter(y, peak_ceiling_db=peak_ceiling_db, sr=SR)

    # Cosine edge fades on outer safety margins
    fi = min(int(0.015 * SR), m // 4)
    fo = min(int(0.025 * SR), m // 4)
    if fi > 0:
        y[:fi] *= 0.5 * (1.0 - np.cos(np.pi * np.arange(fi, dtype=np.float32) / np.float32(fi)))
    if fo > 0:
        y[m - fo:] *= 0.5 * (1.0 - np.cos(np.pi * np.arange(fo - 1, -1, -1, dtype=np.float32) / np.float32(fo)))

    return y


def _apply_lookahead_limiter(
    y: np.ndarray,
    peak_ceiling_db: float = -1.0,
    sr: int = SR,
    *,
    chunk_sec: int = 60,
) -> np.ndarray:
    """Zero-overshoot C-vectorized 5ms lookahead B-spline soft limiter (chunked sliding window).

    Holding min gain over radius 2*la and smoothing twice with radius la (total support 4*la)
    guarantees C1-smooth gain reduction with |y[i]| <= ceiling everywhere. Processing in
    chunk_sec blocks with 4*la overlap halo gives bit-exact parity with full-array filtering
    while keeping peak memory O(chunk_len) for 45+ minute lectures.
    """
    n = y.size
    if n == 0:
        return y

    from scipy.ndimage import minimum_filter1d, uniform_filter1d

    ceiling = float(10.0 ** (peak_ceiling_db / 20.0))
    la = max(1, int(0.005 * sr))
    halo = 4 * la
    chunk_len = max(8 * la, int(max(1, chunk_sec) * sr))

    out: np.ndarray = y if (y.dtype == np.float32 and y.flags.writeable) else y.astype(np.float32, copy=True)
    left_halo = np.zeros(0, dtype=np.float32)

    for s in range(0, n, chunk_len):
        e = min(n, s + chunk_len)
        right_end = min(n, e + halo)
        next_left_halo = out[max(s, e - halo) : e].copy() if e < n else np.zeros(0, dtype=np.float32)

        right_part = out[s:right_end]
        seg = np.concatenate([left_halo, right_part]) if left_halo.size > 0 else right_part
        abs_seg = np.abs(seg)
        if float(np.max(abs_seg)) > ceiling:
            inst_g = np.minimum(1.0, ceiling / np.maximum(abs_seg, 1e-9)).astype(np.float32)
            held_g = minimum_filter1d(inst_g, size=4 * la + 1, mode="nearest")
            gain_env = uniform_filter1d(held_g, size=2 * la + 1, mode="nearest")
            gain_env = uniform_filter1d(gain_env, size=2 * la + 1, mode="nearest")
            offset = left_halo.size
            np.multiply(out[s:e], gain_env[offset : offset + (e - s)], out=out[s:e])
        left_halo = next_left_halo

    return out


def _k_weighting_sos(sr: int = SR) -> np.ndarray:
    """ITU-R BS.1770-4 K-weighting 2-stage biquad filter designed via bilinear transform for any sample rate."""
    from scipy.signal import bilinear, tf2sos

    # Stage 1: +4 dB high-shelf acoustic head filter (f0=1681.974 Hz, Q=0.707175, G=+3.99984 dB)
    f0 = 1681.974450955533
    g_db = 3.999843853973347
    q1 = 0.7071752369554196
    vh = 10.0 ** (g_db / 20.0)
    vb = vh ** 0.4996667741545416
    w0 = 2.0 * math.pi * f0
    b1_a = np.array([vh, vb * w0 / q1, w0 * w0], dtype=np.float64)
    a1_a = np.array([1.0, w0 / q1, w0 * w0], dtype=np.float64)
    b1, a1 = bilinear(b1_a, a1_a, fs=sr)

    # Stage 2: RLB 2nd-order high-pass filter (f0=38.135 Hz, Q=0.500327)
    f2 = 38.13547087602444
    q2 = 0.5003270373238773
    w2 = 2.0 * math.pi * f2
    b2_a = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    a2_a = np.array([1.0, w2 / q2, w2 * w2], dtype=np.float64)
    b2, a2 = bilinear(b2_a, a2_a, fs=sr)

    return np.vstack([tf2sos(b1, a1), tf2sos(b2, a2)])


def measure_integrated_lufs(samples: np.ndarray, sr: int = SR, *, chunk_sec: int = 60) -> float:
    """Pure NumPy/SciPy EBU R128 / ITU-R BS.1770-4 gated integrated loudness in LUFS (streaming chunked)."""
    if samples.size == 0:
        return -70.0
    if samples.size < int(0.4 * sr):
        ms = float(np.mean(samples.astype(np.float64) ** 2))
        return round(-0.691 + 10.0 * math.log10(max(ms, 1e-12)), 2)

    from scipy.signal import sosfilt

    sos = _k_weighting_sos(sr)
    zi = np.zeros((sos.shape[0], 2), dtype=np.float64)
    block_len = int(round(0.400 * sr))
    hop_len = int(round(0.100 * sr))
    chunk_hops = max(10, int(chunk_sec * 10))  # default 600 hops = 60s

    if block_len == 4 * hop_len:
        n_hops = samples.size // hop_len
        hop_sq = np.empty(n_hops, dtype=np.float64)
        for h_start in range(0, n_hops, chunk_hops):
            h_end = min(n_hops, h_start + chunk_hops)
            chunk = samples[h_start * hop_len : h_end * hop_len].astype(np.float64)
            y_chunk, zi = sosfilt(sos, chunk, zi=zi)
            hop_sq[h_start:h_end] = np.sum(y_chunk.reshape(-1, hop_len) ** 2, axis=1)
        cs_h = np.concatenate(([0.0], np.cumsum(hop_sq)))
        block_z = (cs_h[4:] - cs_h[:-4]) / float(block_len)
    else:
        # Generic streaming fallback for non-standard sample rates
        chunk_len = max(block_len * 4, chunk_sec * sr)
        overlap = np.zeros(0, dtype=np.float64)
        z_parts: list[np.ndarray] = []
        pos = 0
        next_start = 0
        while pos < samples.size:
            end = min(samples.size, pos + chunk_len)
            y_chunk, zi = sosfilt(sos, samples[pos:end].astype(np.float64), zi=zi)
            buf = np.concatenate([overlap, y_chunk]) if overlap.size else y_chunk
            buf_global_start = pos - overlap.size
            local_start = next_start - buf_global_start
            if buf.size - local_start >= block_len:
                starts = np.arange(local_start, buf.size - block_len + 1, hop_len)
                cs = np.concatenate(([0.0], np.cumsum(buf * buf)))
                z_parts.append((cs[starts + block_len] - cs[starts]) / float(block_len))
                next_start = buf_global_start + int(starts[-1]) + hop_len
            keep_from = max(0, next_start - buf_global_start)
            overlap = buf[keep_from:]
            pos = end
        block_z = np.concatenate(z_parts) if z_parts else np.zeros(0, dtype=np.float64)

    if block_z.size == 0:
        return -70.0
    block_l = -0.691 + 10.0 * np.log10(np.maximum(block_z, 1e-12))

    # Absolute gate: -70 LUFS
    abs_mask = block_l > -70.0
    if not np.any(abs_mask):
        return -70.0
    gamma_r = -0.691 + 10.0 * math.log10(float(np.mean(block_z[abs_mask]))) - 10.0
    rel_mask = abs_mask & (block_l > gamma_r)
    if not np.any(rel_mask):
        return round(gamma_r + 10.0, 2)
    return round(-0.691 + 10.0 * math.log10(float(np.mean(block_z[rel_mask]))), 2)


def normalize_master_lufs(
    samples: np.ndarray,
    target_lufs: float = -14.0,
    peak_ceiling_db: float = -1.0,
    sr: int = SR,
    in_place: bool = False,
) -> tuple[np.ndarray, float, float]:
    """Normalizes master audio to EBU R128 target LUFS with zero-overshoot lookahead peak limiting."""
    before_lufs = measure_integrated_lufs(samples, sr)
    if before_lufs <= -69.0:
        return samples, before_lufs, before_lufs
    gain_db = max(-12.0, min(12.0, target_lufs - before_lufs))
    gain = np.float32(10.0 ** (gain_db / 20.0))
    if in_place and samples.dtype == np.float32 and samples.flags.writeable:
        samples *= gain
        out = samples
    else:
        out = (samples * gain).astype(np.float32, copy=False)
    out = _apply_lookahead_limiter(out, peak_ceiling_db=peak_ceiling_db, sr=sr)
    after_lufs = measure_integrated_lufs(out, sr)
    return out, before_lufs, after_lufs


def synthesize_chapter_chime(sr: int = SR, duration_sec: float = 0.55) -> np.ndarray:
    """Synthesizes a subtle, warm harmonic chapter-transition chime in pure NumPy (no external asset)."""
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float32) / np.float32(sr)
    # Soft fifth interval (C5 523.25Hz + G5 783.99Hz) with exponential decay + soft attack
    env = (1.0 - np.exp(-t / 0.012)) * np.exp(-t / 0.14)
    wave = (
        0.55 * np.sin(2.0 * np.pi * 523.25 * t)
        + 0.30 * np.sin(2.0 * np.pi * 783.99 * t)
        + 0.15 * np.sin(2.0 * np.pi * 1046.50 * t)
    )
    return (0.14 * env * wave).astype(np.float32)


def _loop_bgm_seamless(bgm: np.ndarray, target_len: int, sr: int = SR) -> np.ndarray:
    """Loops BGM seamlessly with a 2-second equal-power crossfade at loop seams."""
    if bgm.size == 0 or target_len <= 0:
        return np.zeros(max(0, target_len), dtype=np.float32)
    if bgm.size >= target_len:
        return bgm[:target_len].copy()
    xfade = min(int(2.0 * sr), bgm.size // 4)
    step = max(1, bgm.size - xfade)
    out = np.zeros(target_len, dtype=np.float32)
    pos = 0
    first = True
    while pos < target_len:
        rem = target_len - pos
        chunk = bgm[: min(bgm.size, rem)].copy()
        xf = min(xfade, chunk.size)
        if not first and xf > 0:
            fade_in = np.sqrt(np.linspace(0.0, 1.0, xf, dtype=np.float32))
            fade_out = np.sqrt(np.linspace(1.0, 0.0, xf, dtype=np.float32))
            out[pos : pos + xf] *= fade_out
            chunk[:xf] *= fade_in
            out[pos : pos + chunk.size] += chunk
        else:
            out[pos : pos + chunk.size] = chunk
        first = False
        pos += step
    return out


def _bgm_chunk_seamless(
    bgm: np.ndarray,
    start: int,
    end: int,
    *,
    total_len: int | None = None,
    sr: int = SR,
) -> np.ndarray:
    """Generates slice [start:end) of seamlessly crossfade-looped BGM without allocating full-length buffer."""
    chunk_len = max(0, end - start)
    bgm_len = bgm.size
    if bgm_len == 0 or chunk_len == 0:
        return np.zeros(chunk_len, dtype=np.float32)
    eff_total = end if total_len is None else total_len
    if bgm_len >= eff_total:
        out = np.zeros(chunk_len, dtype=np.float32)
        copy_end = min(end, bgm_len)
        if copy_end > start:
            out[: copy_end - start] = bgm[start:copy_end]
        return out

    xfade = min(int(2.0 * sr), bgm_len // 4)
    step = max(1, bgm_len - xfade)
    out = np.zeros(chunk_len, dtype=np.float32)
    k_min = max(0, (start - bgm_len) // step + 1)
    k_max = (end - 1) // step

    for k in range(k_min, k_max + 1):
        pos = k * step
        copy_end = min(eff_total, pos + bgm_len)
        ov_s = max(start, pos)
        ov_e = min(end, copy_end)
        if ov_e <= ov_s:
            continue
        seg = bgm[ov_s - pos : ov_e - pos].astype(np.float32, copy=True)

        # Equal-power fade-in at the start of loop copy k (for k > 0)
        if k > 0 and xfade > 0:
            xf_in = min(xfade, copy_end - pos)
            fi_s = ov_s
            fi_e = min(ov_e, pos + xf_in)
            if fi_e > fi_s and xf_in > 0:
                fade_in = np.sqrt(np.linspace(0.0, 1.0, xf_in, dtype=np.float32))
                seg[fi_s - ov_s : fi_e - ov_s] *= fade_in[fi_s - pos : fi_e - pos]

        # Equal-power fade-out where loop copy k+1 overlaps copy k's tail
        next_pos = (k + 1) * step
        if xfade > 0 and next_pos < eff_total:
            xf_out = min(xfade, eff_total - next_pos)
            fo_s = max(ov_s, next_pos)
            fo_e = min(ov_e, next_pos + xf_out)
            if fo_e > fo_s and xf_out > 0:
                fade_out = np.sqrt(np.linspace(1.0, 0.0, xf_out, dtype=np.float32))
                seg[fo_s - ov_s : fo_e - ov_s] *= fade_out[fo_s - next_pos : fo_e - next_pos]

        out[ov_s - start : ov_e - start] += seg

    return out


def mix_master_with_bgm_and_sfx(
    voice: np.ndarray,
    bgm_path: Path | None = None,
    bgm_duck_db: float = -28.0,
    bgm_idle_db: float = -18.0,
    chapter_boundary_samples: list[int] | None = None,
    chapter_sfx: str | None = None,
    target_lufs: float | None = -14.0,
    peak_ceiling_db: float = -1.0,
    sr: int = SR,
    in_place: bool = False,
) -> tuple[np.ndarray, dict[str, Any]]:
    """In-process pure NumPy/SciPy broadcast mix:
      - Sidechain-ducked BGM (fast ~80ms attack under voice, smooth ~450ms release during pauses + intro/outro fades)
      - Optional chapter-transition SFX ('chime' or path to custom audio file)
      - Optional EBU R128 integrated loudness normalization (-14.0 LUFS) + zero-overshoot peak limiter
    Zero ffmpeg required.
    """
    t0 = time.perf_counter()
    if in_place and voice.dtype == np.float32 and voice.flags.writeable:
        mix = voice
    else:
        mix = voice.astype(np.float32, copy=True)
    n = mix.size
    info: dict[str, Any] = {"bgmMixed": False, "sfxCount": 0}

    if bgm_path and bgm_path.is_file() and n > 0:
        from scipy.ndimage import maximum_filter1d, uniform_filter1d

        raw_bgm = decode_mono_f32(bgm_path)
        bgm_rms_db = compute_clip_metrics(raw_bgm)["activeRmsDb"]
        if bgm_rms_db > -80.0:
            # Normalize BGM baseline to -18.5 dBFS before applying idle/duck gains
            raw_bgm = raw_bgm * np.float32(10.0 ** ((-18.5 - bgm_rms_db) / 20.0))

        # Build 20ms frame speech-activity sidechain envelope from voiceover
        hop = sr // 50  # 20ms
        v_ms = _window_mean_sq(voice, hop)
        v_db = 10.0 * np.log10(v_ms + 1e-12)
        speech_active = (v_db > -40.0).astype(np.float32)
        # Hold speech activity ~220ms across brief plosives/commas, then smooth release (~450ms)
        held = maximum_filter1d(speech_active, size=11, mode="nearest")
        duck_env_f = uniform_filter1d(uniform_filter1d(held, size=15, mode="nearest"), size=11, mode="nearest")
        frame_idx_f = np.arange(duck_env_f.size, dtype=np.float32)

        # Generate looped BGM + apply sidechain ducking & fades in 60s chunks (no full-length BGM allocation)
        fi = min(int(2.0 * sr), n // 4)
        fo = min(int(3.0 * sr), n // 3)
        chunk_len = 60 * sr
        delta_db = np.float32(bgm_duck_db - bgm_idle_db)
        idle_db_f = np.float32(bgm_idle_db)
        inv_20 = np.float32(1.0 / 20.0)
        for s in range(0, n, chunk_len):
            e = min(n, s + chunk_len)
            fpos = np.arange(s, e, dtype=np.float32) / np.float32(hop)
            duck_chunk = np.interp(fpos, frame_idx_f, duck_env_f).astype(np.float32)
            gain_chunk = np.power(np.float32(10.0), (idle_db_f + duck_chunk * delta_db) * inv_20)
            bgm_slice = _bgm_chunk_seamless(raw_bgm, s, e, total_len=n, sr=sr)
            np.multiply(bgm_slice, gain_chunk, out=bgm_slice)
            if fi > 0 and s < fi:
                fi_end = min(e, fi)
                bgm_slice[: fi_end - s] *= np.linspace(
                    s / float(max(1, fi - 1)),
                    (fi_end - 1) / float(max(1, fi - 1)),
                    fi_end - s,
                    dtype=np.float32,
                )
            if fo > 0 and e > n - fo:
                fo_start = max(s, n - fo)
                bgm_slice[fo_start - s : e - s] *= np.linspace(
                    (n - 1 - fo_start) / float(max(1, fo - 1)),
                    (n - e) / float(max(1, fo - 1)),
                    e - fo_start,
                    dtype=np.float32,
                )
            np.add(mix[s:e], bgm_slice, out=mix[s:e])
        info["bgmMixed"] = True
        info["bgmIdleDb"] = bgm_idle_db
        info["bgmDuckDb"] = bgm_duck_db

    if chapter_sfx and chapter_boundary_samples and n > 0:
        if chapter_sfx.lower() == "chime":
            sfx_wave = synthesize_chapter_chime(sr=sr)
        elif Path(chapter_sfx).is_file():
            sfx_wave = decode_mono_f32(Path(chapter_sfx)) * np.float32(0.35)
        else:
            sfx_wave = np.zeros(0, dtype=np.float32)
        if sfx_wave.size > 0:
            placed = 0
            for pos in chapter_boundary_samples:
                # Place chime gently inside the chapter pause (~0.25s before next chapter starts)
                start = max(0, pos - int(0.35 * sr))
                end = min(n, start + sfx_wave.size)
                if end > start:
                    mix[start:end] += sfx_wave[: end - start]
                    placed += 1
            info["sfxCount"] = placed

    if target_lufs is not None and target_lufs < 0.0 and n > 0:
        mix, before_lufs, after_lufs = normalize_master_lufs(
            mix, target_lufs=target_lufs, peak_ceiling_db=peak_ceiling_db, sr=sr, in_place=True
        )
        info["lufsBefore"] = before_lufs
        info["lufsAfter"] = after_lufs
        info["targetLufs"] = target_lufs
    elif n > 0:
        mix = _apply_lookahead_limiter(mix, peak_ceiling_db=peak_ceiling_db, sr=sr)
        info["lufsAfter"] = measure_integrated_lufs(mix, sr)

    info["peakDb"] = round(float(20.0 * np.log10(float(np.max(np.abs(mix))) + 1e-9)), 2) if n > 0 else -99.0
    info["mixElapsedMs"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return mix, info


def write_pcm16_wav(path: Path, samples: np.ndarray, *, sr: int = SR) -> None:
    """Atomically write a PCM_16 WAV via same-directory temp file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp.wav", dir=str(path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        sf.write(str(tmp_path), samples, sr, subtype="PCM_16", format="WAV")
        with open(tmp_path, "r+b") as sync_fh:
            os.fsync(sync_fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def read_pcm16_wav(path: Path) -> np.ndarray:
    return decode_mono_f32(path)


def check_segment_gates(
    scope: str,
    metrics: dict[str, float],
    tts_text: str,
    max_half_swing: float = 4.0,
) -> tuple[float, list[dict[str, Any]]]:
    """Single source of truth for per-segment acoustic, cutoff, peak & speaking-rate gates."""
    units = count_spoken_units(tts_text)
    ups = round(units / max(0.15, metrics["durationSec"]), 2)
    v_list: list[dict[str, Any]] = []
    if metrics["halfSwingDb"] > max_half_swing:
        v_list.append({
            "scope": scope,
            "issue": "excessive_intra_sentence_volume_swing",
            "detail": f"halfSwingDb={metrics['halfSwingDb']}dB > {max_half_swing}dB",
        })
    if metrics["tail60msDb"] > -38.0:
        v_list.append({
            "scope": scope,
            "issue": "hot_tail_possible_cutoff",
            "detail": f"tail60msDb={metrics['tail60msDb']}dB > -38.0dB (syllable may be clipped at tail)",
        })
    if metrics["peakDb"] > -1.0:
        v_list.append({
            "scope": scope,
            "issue": "peak_clipping_risk",
            "detail": f"peakDb={metrics['peakDb']}dB > -1.0dB",
        })
    if ups > 10.2 or (units >= 6 and ups < 1.9):
        v_list.append({
            "scope": scope,
            "issue": "abnormal_speaking_rate",
            "detail": f"unitsPerSec={ups} across {metrics['durationSec']}s",
        })
    return ups, v_list


def align_shot_audio_to_frames(
    samples: np.ndarray,
    fps: int,
    sr: int = SR,
) -> tuple[np.ndarray, int]:
    """Aligns a shot's PCM buffer to an exact integer number of video frames (0.000ms drift).

    Computes `duration_in_frames = max(1, ceil((samples.size / sr) * fps))` and
    `exact_samples = round((duration_in_frames / fps) * sr)`, padding trailing zeros or
    trimming <= 2 float-rounding samples so the WAV matches the Remotion shot frame count
    down to the single sample.
    """
    if fps <= 0:
        raise ValueError(f"fps must be positive, got {fps}")
    if sr <= 0:
        raise ValueError(f"sr must be positive, got {sr}")

    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    duration_in_frames = max(1, int(math.ceil((arr.size / float(sr)) * fps)))
    exact_samples = int(round((duration_in_frames / float(fps)) * sr))

    if arr.size < exact_samples:
        pad = np.zeros(exact_samples - arr.size, dtype=np.float32)
        aligned = np.concatenate([arr, pad])
    elif arr.size > exact_samples:
        if arr.size - exact_samples <= 2:
            aligned = arr[:exact_samples].copy()
        else:
            duration_in_frames += 1
            exact_samples = int(round((duration_in_frames / float(fps)) * sr))
            pad = np.zeros(max(0, exact_samples - arr.size), dtype=np.float32)
            aligned = np.concatenate([arr, pad]) if pad.size else arr[:exact_samples].copy()
    else:
        aligned = arr.copy()

    return aligned, duration_in_frames


def assemble_master_wav(
    shots: list[dict[str, Any]],
    audio_dir: Path,
    out_master_wav: Path,
    total_frames: int,
    fps: int,
    bgm_path: Path | None = None,
    bgm_duck_db: float = -28.0,
    bgm_idle_db: float = -18.0,
    chapter_sfx: str | None = None,
    target_lufs: float | None = -14.0,
) -> dict[str, Any]:
    """Assembles per-shot lossless WAVs into one frame-locked continuous master WAV (0ms cumulative drift).

    Each shot is placed at its exact `startFrame` sample slot rather than naively appended,
    eliminating cross-shot cumulative drift. A per-shot 1-frame guard fails fast if any shot
    WAV deviates from its video frame duration by more than 1 frame.
    """
    t0 = time.perf_counter()
    if not shots:
        raise ValueError("shots must be a non-empty list.")
    if fps <= 0:
        raise ValueError(f"fps must be positive, got {fps}")
    if total_frames < 0:
        raise ValueError(f"total_frames must be non-negative, got {total_frames}")

    shots_dir = audio_dir / "shots"
    first_sid = validate_shot_id(shots[0]["id"])
    first_wav = safe_child_path(shots_dir, f"{first_sid}.wav")
    if not first_wav.is_file():
        raise FileNotFoundError(f"Missing per-shot lossless WAV: {first_wav}")
    sr_ref = int(sf.info(str(first_wav)).samplerate)
    if sr_ref <= 0:
        raise ValueError(f"Invalid sample rate {sr_ref} in {first_wav}")

    expected_samples = int(round((total_frames / float(fps)) * sr_ref))
    master = np.zeros(expected_samples, dtype=np.float32)

    one_frame_tol = max(2, int(round(sr_ref / float(fps))))
    boundary_samples: list[int] = []
    frame_cursor = 0
    max_per_shot_drift_samples = 0
    prev_ch: str | None = None

    for shot in shots:
        sid = validate_shot_id(shot["id"])
        wav_path = safe_child_path(shots_dir, f"{sid}.wav")
        if not wav_path.is_file():
            raise FileNotFoundError(f"Missing per-shot lossless WAV: {wav_path}")
        data, sr = sf.read(str(wav_path), dtype="float32", always_2d=False)
        if data.ndim > 1:
            data = np.mean(data, axis=1, dtype=np.float32)
        if int(sr) != sr_ref:
            raise ValueError(f"Sample rate mismatch in {wav_path}: {sr} != {sr_ref}")

        raw_start_frame = shot.get("startFrame")
        shot_start_frame = int(raw_start_frame) if raw_start_frame is not None else frame_cursor
        raw_dur_frames = shot.get("durationInFrames")
        if raw_dur_frames is not None:
            shot_frames = int(raw_dur_frames)
        else:
            shot_frames = max(1, int(round((data.size / float(sr_ref)) * fps)))

        slot_start = int(round((shot_start_frame / float(fps)) * sr_ref))
        slot_end = int(round(((shot_start_frame + shot_frames) / float(fps)) * sr_ref))
        slot_len = slot_end - slot_start

        shot_drift_samples = abs(int(data.size) - slot_len)
        if shot_drift_samples > one_frame_tol:
            raise RuntimeError(
                f"Per-shot A/V drift guard triggered on '{sid}': "
                f"wav={data.size} samples ({data.size / sr_ref:.4f}s) vs "
                f"video slot={slot_len} samples ({shot_frames} frames @ {fps}fps, "
                f"drift={shot_drift_samples / sr_ref * 1000.0:.2f}ms > 1 frame)"
            )
        if shot_drift_samples > max_per_shot_drift_samples:
            max_per_shot_drift_samples = shot_drift_samples

        cid = str(shot.get("chapterId", "ch1"))
        if prev_ch is not None and cid != prev_ch:
            boundary_samples.append(slot_start)
        prev_ch = cid

        if 0 <= slot_start < expected_samples and slot_len > 0:
            copy_n = min(int(data.size), slot_len, expected_samples - slot_start)
            if copy_n > 0:
                master[slot_start : slot_start + copy_n] = data[:copy_n]

        frame_cursor = shot_start_frame + shot_frames

    end_samples = int(round((frame_cursor / float(fps)) * sr_ref))
    diff_samples = expected_samples - end_samples
    if abs(diff_samples) > int(0.05 * sr_ref):
        raise RuntimeError(
            f"Master audio duration drift exceeds 50ms before muxing: "
            f"actual={end_samples / sr_ref:.3f}s vs expected={expected_samples / sr_ref:.3f}s"
        )

    master, mix_info = mix_master_with_bgm_and_sfx(
        master,
        bgm_path=bgm_path,
        bgm_duck_db=bgm_duck_db,
        bgm_idle_db=bgm_idle_db,
        chapter_boundary_samples=boundary_samples,
        chapter_sfx=chapter_sfx,
        target_lufs=target_lufs,
        sr=sr_ref,
        in_place=True,
    )

    write_pcm16_wav(out_master_wav, master, sr=sr_ref)
    return {
        "masterWav": str(out_master_wav),
        "sampleRate": sr_ref,
        "totalSamples": int(master.size),
        "durationSec": round(master.size / float(sr_ref), 3),
        "maxPerShotDriftMs": round((max_per_shot_drift_samples / float(sr_ref)) * 1000.0, 3),
        "elapsedMs": round((time.perf_counter() - t0) * 1000.0, 1),
        **mix_info,
    }


def write_json_output(data: Any, output_path: Path) -> None:
    atomic_write_json(output_path, data)
    print(f"Success! Output written to: {output_path}")


def build_chapters_timeline(
    chapters_in: list[dict[str, Any]] | None,
    shots_out: list[dict[str, Any]],
    *,
    fallback_title: str = "Main",
) -> list[dict[str, Any]]:
    """Builds frame-accurate chapter timeline entries from chapter definitions and assembled shots."""
    source_chapters = chapters_in or [
        {"id": "ch1", "index": 1, "title": fallback_title, "color": "#3B82F6"}
    ]
    chapters_out: list[dict[str, Any]] = []
    for idx, ch in enumerate(source_chapters):
        ch_id = str(ch["id"])
        ch_shots = [s for s in shots_out if s["chapterId"] == ch_id]
        if not ch_shots:
            continue
        ch_start = int(ch_shots[0]["startFrame"])
        ch_dur = sum(int(s["durationInFrames"]) for s in ch_shots)
        chapters_out.append({
            **ch,
            "id": ch_id,
            "index": int(ch.get("index", idx + 1)),
            "title": str(ch.get("title", ch_id)),
            "color": str(ch.get("color", "#3B82F6")),
            "shotCount": len(ch_shots),
            "startFrame": ch_start,
            "durationInFrames": ch_dur,
            "endFrame": ch_start + ch_dur,
        })
    return chapters_out


def normalize_and_prepare_shot_specs(
    shots_in: list[dict[str, Any]],
    *,
    default_voice: str,
    default_rate: str,
    default_provider_name: str,
    rules: list[tuple[str, str]],
    seg_dir: Path,
) -> tuple[list[tuple[dict[str, Any], str, list[dict[str, Any]]]], list[dict[str, Any]]]:
    """Validates shot IDs, normalizes segment text & prosody, and prepares per-segment synthesis specs."""
    parsed_shots: list[tuple[dict[str, Any], str, list[dict[str, Any]]]] = []
    flat_specs: list[dict[str, Any]] = []

    for s_idx, shot in enumerate(shots_in):
        sid = validate_shot_id(shot.get("id") or f"shot-{s_idx + 1:02d}")
        shot_voice = str(shot.get("voice", default_voice))
        shot_rate = str(shot.get("rate", default_rate))
        shot_provider_name = str(shot.get("ttsProvider") or default_provider_name)
        visual_beats_arr = shot.get("visualBeats") or []
        segs_raw = shot.get("segments") or []
        if not segs_raw:
            raise ValueError(f"Shot {sid!r} has an empty 'segments' list.")

        seg_specs: list[dict[str, Any]] = []
        for idx, item in enumerate(segs_raw):
            if isinstance(item, str):
                disp_txt = item
                tts_override = None
                vbeat = visual_beats_arr[idx] if idx < len(visual_beats_arr) else ""
                seg_focus = None
            elif isinstance(item, dict):
                disp_txt = str(item["text"])
                tts_override = item.get("ttsText")
                vbeat = str(item.get("visualBeat", visual_beats_arr[idx] if idx < len(visual_beats_arr) else ""))
                seg_focus = item.get("focus")
            else:
                raise TypeError(f"Invalid segment entry at {sid}[{idx}]: {item!r}")

            tts_txt = str(tts_override) if tts_override else normalize_for_tts(disp_txt, rules)
            prosody = resolve_segment_prosody(item, shot_rate)
            raw_p = safe_child_path(seg_dir, f"{sid}_seg{idx:02d}_raw.mp3")
            meta_p = safe_child_path(seg_dir, f"{sid}_seg{idx:02d}_raw.meta")
            wav_p = safe_child_path(seg_dir, f"{sid}_seg{idx:02d}.wav")
            spec = {
                "flatIndex": len(flat_specs),
                "index": idx,
                "shotVoice": shot_voice,
                "providerName": shot_provider_name,
                "text": disp_txt,
                "ttsText": tts_txt,
                "visualBeat": vbeat,
                "focus": seg_focus,
                "emphasis": prosody["emphasis"],
                "targetRmsOffsetDb": prosody["targetRmsOffsetDb"],
                "pauseAfterSec": prosody["pauseAfterSec"],
                "rate": prosody["rate"],
                "rawPath": raw_p,
                "metaPath": meta_p,
                "wavPath": wav_p,
                "prefetchedSamples": None,
            }
            seg_specs.append(spec)
            flat_specs.append(spec)
        parsed_shots.append((shot, sid, seg_specs))

    return parsed_shots, flat_specs


_SHOT_RESERVED_KEYS = {
    "id", "index", "chapterId", "title", "segments", "visualBeats",
    "audioFile", "startFrame", "durationInFrames", "durationSec", "beatFrames",
}


def assemble_shot_from_mastered_segments(
    shot: dict[str, Any],
    sid: str,
    s_idx: int,
    seg_specs: list[dict[str, Any]],
    mastered_segments: list[tuple[np.ndarray, dict[str, float]]],
    *,
    fps: int,
    global_frame_cursor: int,
    audio_url_prefix: str,
    lead_in: float,
    inter_gap: float,
    tail_pad: float,
    extra_chapter_pad: float = 0.0,
    sr: int = SR,
) -> tuple[np.ndarray, dict[str, Any], dict[str, list[float]]]:
    """Assembles a single frame-locked shot PCM buffer and metadata dict from mastered segments."""
    lead_zeros = np.zeros(int(round(lead_in * sr)), dtype=np.float32)
    gap_zeros = np.zeros(int(round(inter_gap * sr)), dtype=np.float32)
    key_pre_zeros = np.zeros(int(round(KEY_EMPHASIS_PRE_PAUSE_SEC * sr)), dtype=np.float32)

    chunks: list[np.ndarray] = [lead_zeros]
    cursor_samples = lead_zeros.size
    segs_meta: list[dict[str, Any]] = []
    stats: dict[str, list[float]] = {"rms": [], "normRms": [], "swings": [], "peaks": []}

    for spec, (leveled, metrics) in zip(seg_specs, mastered_segments):
        offset_db = float(spec.get("targetRmsOffsetDb") or 0.0)
        stats["rms"].append(metrics["activeRmsDb"])
        if metrics["activeRmsDb"] > -90.0:
            stats["normRms"].append(metrics["activeRmsDb"] - offset_db)
        stats["swings"].append(metrics["halfSwingDb"])
        stats["peaks"].append(metrics["peakDb"])

        # Add subtle pre-pause before non-first 'key' emphasis segments for natural rhetorical lift
        if spec["emphasis"] == "key" and spec["index"] > 0 and key_pre_zeros.size > 0:
            chunks.append(key_pre_zeros)
            cursor_samples += key_pre_zeros.size

        start_sec = cursor_samples / sr
        chunks.append(leveled)
        cursor_samples += leveled.size
        end_sec = cursor_samples / sr
        dur = end_sec - start_sec
        start_frame = round(start_sec * fps)
        end_frame = max(start_frame + 1, round(end_sec * fps))

        seg_entry: dict[str, Any] = {
            "index": spec["index"],
            "startSec": round(start_sec, 3),
            "endSec": round(end_sec, 3),
            "durationSec": round(dur, 3),
            "startFrame": start_frame,
            "endFrame": end_frame,
            "text": spec["text"],
            "ttsText": spec["ttsText"],
            "visualBeat": spec["visualBeat"],
            "targetRmsOffsetDb": offset_db,
            "activeRmsDb": metrics["activeRmsDb"],
            "peakDb": metrics["peakDb"],
            "halfSwingDb": metrics["halfSwingDb"],
        }
        if spec.get("focus") is not None:
            seg_entry["focus"] = spec["focus"]
        if spec["emphasis"] != "normal":
            seg_entry["emphasis"] = spec["emphasis"]
        if spec["pauseAfterSec"] is not None:
            seg_entry["pauseAfterSec"] = spec["pauseAfterSec"]
        segs_meta.append(seg_entry)

        if spec["index"] < len(seg_specs) - 1:
            if spec["pauseAfterSec"] is not None:
                custom_gap = np.zeros(int(round(spec["pauseAfterSec"] * sr)), dtype=np.float32)
                if custom_gap.size > 0:
                    chunks.append(custom_gap)
                    cursor_samples += custom_gap.size
            else:
                chunks.append(gap_zeros)
                cursor_samples += gap_zeros.size

    min_tail_samples = int(round((tail_pad + extra_chapter_pad) * sr))
    if min_tail_samples > 0:
        chunks.append(np.zeros(min_tail_samples, dtype=np.float32))

    shot_samples, dur_frames = align_shot_audio_to_frames(np.concatenate(chunks), fps=fps, sr=sr)
    extra_fields = {k: v for k, v in shot.items() if k not in _SHOT_RESERVED_KEYS}
    audio_rel = f"{audio_url_prefix.rstrip('/')}/{sid}.wav"
    shot_meta = {
        "id": sid,
        "index": int(shot.get("index", s_idx + 1)),
        "chapterId": str(shot.get("chapterId", "ch1")),
        "title": str(shot.get("title", sid)),
        "audioFile": audio_rel,
        "startFrame": global_frame_cursor,
        "durationInFrames": dur_frames,
        "durationSec": round(dur_frames / fps, 3),
        "beatFrames": [sm["startFrame"] for sm in segs_meta],
        "segments": segs_meta,
        **extra_fields,
    }
    return shot_samples, shot_meta, stats


def write_remotion_ts(timeline_obj: dict[str, Any], ts_path: Path) -> None:
    """Atomically writes the Remotion TypeScript timeline module."""
    ts_content = (
        "// AUTO-GENERATED BY tech-video-production/scripts/voiceover_master.py — DO NOT EDIT MANUALLY\n"
        f"export const TIMELINE = {json.dumps(timeline_obj, ensure_ascii=False, indent=2)} as const;\n"
        "export type MasterTimeline = typeof TIMELINE;\n"
        "export type ShotTimeline = MasterTimeline['shots'][number];\n"
        "export type ChapterTimeline = MasterTimeline['chapters'][number];\n"
        "export type SegmentTiming = ShotTimeline['segments'][number];\n"
    )
    atomic_write_text(ts_path, ts_content)
    print(f"Success! Remotion TypeScript timeline written to: {ts_path}")


async def cmd_build(args: argparse.Namespace) -> None:
    t_start = time.perf_counter()
    manifest_path = Path(args.manifest)
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest JSON not found: {manifest_path}")

    board = json.loads(manifest_path.read_text("utf-8"))
    fps = int(board.get("fps", 30))
    if fps <= 0:
        raise ValueError(f"Manifest 'fps' must be positive, got {fps}")
    width = int(board.get("width", 1920))
    height = int(board.get("height", 1080))
    voice = str(board.get("voice", "zh-CN-YunxiNeural"))
    rate = str(board.get("rate", "+0%"))
    default_provider_name = str(args.tts_provider or board.get("ttsProvider") or "edge")
    chapter_gap = float(getattr(args, "chapter_gap", 0.0) or 0.0)

    shots_in = board.get("shots") or board.get("sections")
    if not shots_in or not isinstance(shots_in, list):
        raise ValueError("Manifest must contain a non-empty 'shots' (or 'sections') array.")

    rules = load_pronunciation_dict(args.pronunciation_dict, board.get("pronunciationDict"))

    audio_dir = Path(args.audio_dir)
    seg_dir = audio_dir / "segments"
    shot_dir = audio_dir / "shots"
    seg_dir.mkdir(parents=True, exist_ok=True)
    shot_dir.mkdir(parents=True, exist_ok=True)

    parsed_shots, flat_specs = normalize_and_prepare_shot_specs(
        shots_in,
        default_voice=voice,
        default_rate=rate,
        default_provider_name=default_provider_name,
        rules=rules,
        seg_dir=seg_dir,
    )

    provider_cache: dict[str, TTSProvider] = {}

    def _get_provider(name: str) -> TTSProvider:
        if name not in provider_cache:
            provider_cache[name] = create_tts_provider(name)
        return provider_cache[name]

    sem = asyncio.Semaphore(max(1, args.concurrency))
    synth_tasks = [
        ensure_raw_tts_with_pcm(
            sem=sem,
            voice=spec["shotVoice"],
            rate=spec["rate"],
            tts_text=spec["ttsText"],
            out_raw=spec["rawPath"],
            meta_path=spec["metaPath"],
            min_interval_sec=args.min_interval,
            provider=_get_provider(spec["providerName"]),
        )
        for spec in flat_specs
    ]

    synth_results = await asyncio.gather(*synth_tasks)
    newly_synthesized = 0
    for spec, (newly, pcm) in zip(flat_specs, synth_results):
        if newly:
            newly_synthesized += 1
        spec["prefetchedSamples"] = pcm

    t_dsp_start = time.perf_counter()

    def _master_one_segment(spec: dict[str, Any]) -> tuple[np.ndarray, dict[str, float]]:
        prefetched = spec.pop("prefetchedSamples", None)
        raw_samples = prefetched if prefetched is not None else decode_mono_f32(spec["rawPath"])
        leveled = level_and_trim_samples(
            raw_samples,
            target_rms_db=args.target_rms + float(spec.get("targetRmsOffsetDb") or 0.0),
            peak_ceiling_db=args.peak_ceiling,
        )
        write_pcm16_wav(spec["wavPath"], leveled)
        metrics = compute_clip_metrics(leveled)
        return leveled, metrics

    workers = max(1, args.workers)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        mastered_results: list[tuple[np.ndarray, dict[str, float]] | None] = list(
            pool.map(_master_one_segment, flat_specs)
        )

    shots_out: list[dict[str, Any]] = []
    global_frame_cursor = 0
    all_rms: list[float] = []
    all_norm_rms: list[float] = []
    all_swings: list[float] = []
    all_peaks: list[float] = []

    master_target = Path(args.master_wav) if args.master_wav else None
    master_tmp: Path | None = None
    master_sf: sf.SoundFile | None = None
    if master_target is not None:
        master_target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{master_target.name}.",
            suffix=".tmp.wav",
            dir=str(master_target.parent),
        )
        os.close(fd)
        master_tmp = Path(tmp_name)
        master_sf = sf.SoundFile(str(master_tmp), mode="w", samplerate=SR, channels=1, subtype="PCM_16", format="WAV")

    try:
        for s_idx, (shot, sid, seg_specs) in enumerate(parsed_shots):
            shot_mastered: list[tuple[np.ndarray, dict[str, float]]] = []
            for spec in seg_specs:
                fidx = spec["flatIndex"]
                item = mastered_results[fidx]
                assert item is not None
                shot_mastered.append(item)
                # Release intermediate segment PCM reference immediately as each shot is assembled
                mastered_results[fidx] = None

            is_chapter_end = (
                s_idx < len(parsed_shots) - 1
                and str(parsed_shots[s_idx + 1][0].get("chapterId", "ch1")) != str(shot.get("chapterId", "ch1"))
            )
            shot_samples, shot_meta, seg_stats = assemble_shot_from_mastered_segments(
                shot,
                sid,
                s_idx,
                seg_specs,
                shot_mastered,
                fps=fps,
                global_frame_cursor=global_frame_cursor,
                audio_url_prefix=args.audio_url_prefix,
                lead_in=args.lead_in,
                inter_gap=args.inter_gap,
                tail_pad=args.tail_pad,
                extra_chapter_pad=chapter_gap if is_chapter_end else 0.0,
                sr=SR,
            )
            del shot_mastered
            all_rms.extend(seg_stats["rms"])
            all_norm_rms.extend(seg_stats["normRms"])
            all_swings.extend(seg_stats["swings"])
            all_peaks.extend(seg_stats["peaks"])

            write_pcm16_wav(safe_child_path(shot_dir, f"{sid}.wav"), shot_samples)
            if master_sf is not None:
                master_sf.write(shot_samples)
            del shot_samples

            shots_out.append(shot_meta)
            global_frame_cursor += int(shot_meta["durationInFrames"])

        if master_sf is not None and master_tmp is not None and master_target is not None:
            master_sf.close()
            master_sf = None
            with open(master_tmp, "r+b") as sync_fh:
                os.fsync(sync_fh.fileno())
            os.replace(master_tmp, master_target)
            print(f"Success! Continuous zero-drift master WAV written to: {master_target}")
    except BaseException:
        if master_sf is not None:
            master_sf.close()
        if master_tmp is not None:
            master_tmp.unlink(missing_ok=True)
        raise

    dsp_elapsed_ms = round((time.perf_counter() - t_dsp_start) * 1000.0, 1)
    total_elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 1)

    chapters_out = build_chapters_timeline(
        board.get("chapters"),
        shots_out,
        fallback_title=str(board.get("title", "Main")),
    )

    valid_rms = [r for r in all_rms if r > -90.0]
    timeline_obj: dict[str, Any] = {
        "title": str(board.get("title", "Voiceover Master Timeline")),
        "fps": fps,
        "width": width,
        "height": height,
        **({"theme": board["theme"]} if board.get("theme") is not None else {}),
        **({"style": board["style"]} if board.get("style") is not None else {}),
        **({"styleProfile": board["styleProfile"]} if board.get("styleProfile") is not None else {}),
        **({"styleDimensions": board["styleDimensions"]} if board.get("styleDimensions") is not None else {}),
        "totalFrames": global_frame_cursor,
        "totalDurationSec": round(global_frame_cursor / fps, 2),
        "audioSummary": {
            "segmentCount": len(all_rms),
            "newlySynthesized": newly_synthesized,
            "cachedReused": len(all_rms) - newly_synthesized,
            "targetRmsDb": args.target_rms,
            "minActiveRmsDb": round(min(valid_rms), 2) if valid_rms else None,
            "maxActiveRmsDb": round(max(valid_rms), 2) if valid_rms else None,
            "rmsSpreadDb": round(max(all_norm_rms) - min(all_norm_rms), 2) if all_norm_rms else 0.0,
            "maxHalfSwingDb": round(max(all_swings), 2) if all_swings else 0.0,
            "maxPeakDb": round(max(all_peaks), 2) if all_peaks else -99.0,
            "dspElapsedMs": dsp_elapsed_ms,
            "totalElapsedMs": total_elapsed_ms,
        },
        "chapters": chapters_out,
        "shots": shots_out,
    }

    write_json_output(timeline_obj, Path(args.output))
    print(
        f"[tech-video-production] Mastered {len(all_rms)} segment(s) + {len(shots_out)} shot WAV(s) "
        f"in {dsp_elapsed_ms} ms (RMS spread {timeline_obj['audioSummary']['rmsSpreadDb']} dB)."
    )

    if args.remotion_ts:
        write_remotion_ts(timeline_obj, Path(args.remotion_ts))

    if args.run_audit:
        audit_out = args.audit_output or str(Path(args.output).with_name("audio_audit.json"))
        audit_ns = argparse.Namespace(
            timeline=args.output,
            audio_dir=args.audio_dir,
            max_rms_spread=args.max_rms_spread,
            max_half_swing=args.max_half_swing,
            workers=args.workers,
            output=audit_out,
        )
        cmd_audit(audit_ns)


def cmd_level(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    in_path = Path(args.input)
    out_wav_target = Path(args.output_wav)

    pairs: list[tuple[Path, Path]] = []
    if in_path.is_file():
        pairs.append((in_path, out_wav_target))
    elif in_path.is_dir():
        out_wav_target.mkdir(parents=True, exist_ok=True)
        for p in sorted(in_path.iterdir()):
            if p.suffix.lower() in {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}:
                pairs.append((p, out_wav_target / f"{p.stem}.wav"))
        if not pairs:
            raise ValueError(f"No supported audio files found in directory: {in_path}")
    else:
        raise FileNotFoundError(f"Input path not found: {in_path}")

    def _level_pair(pair: tuple[Path, Path]) -> dict[str, Any]:
        src_p, dst_p = pair
        raw_samples = decode_mono_f32(src_p)
        before = compute_clip_metrics(raw_samples)
        leveled = level_and_trim_samples(
            raw_samples,
            target_rms_db=args.target_rms,
            peak_ceiling_db=args.peak_ceiling,
        )
        write_pcm16_wav(dst_p, leveled)
        after = compute_clip_metrics(leveled)
        return {
            "input": str(src_p),
            "outputWav": str(dst_p),
            "before": before,
            "after": after,
        }

    workers = max(1, args.workers)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        items_report = list(pool.map(_level_pair, pairs))

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    after_rms = [it["after"]["activeRmsDb"] for it in items_report if it["after"]["activeRmsDb"] > -90]
    report = {
        "processedCount": len(items_report),
        "elapsedMs": elapsed_ms,
        "targetRmsDb": args.target_rms,
        "peakCeilingDb": args.peak_ceiling,
        "rmsSpreadDb": round(max(after_rms) - min(after_rms), 2) if after_rms else 0.0,
        "items": items_report,
    }
    write_json_output(report, Path(args.output))
    print(f"[tech-video-production] Leveled {len(items_report)} file(s) in {elapsed_ms} ms.")


def cmd_audit(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    tl_path = Path(args.timeline)
    if not tl_path.is_file():
        raise FileNotFoundError(f"Timeline JSON not found: {tl_path}")

    tl = json.loads(tl_path.read_text("utf-8"))
    audio_dir = Path(args.audio_dir)
    seg_dir = audio_dir / "segments"
    shot_dir = audio_dir / "shots"
    fps = int(tl.get("fps", 30))
    if fps <= 0:
        raise ValueError(f"Timeline 'fps' must be positive, got {fps}")

    violations: list[dict[str, Any]] = []
    shots = tl.get("shots", [])

    def _check_shot_duration(shot: dict[str, Any]) -> dict[str, Any] | None:
        sid = validate_shot_id(shot["id"])
        shot_wav = safe_child_path(shot_dir, f"{sid}.wav")
        if not shot_wav.is_file():
            return {"scope": sid, "issue": "missing_shot_wav", "detail": str(shot_wav)}
        info = sf.info(str(shot_wav))
        actual_sec = info.frames / float(info.samplerate)
        expected_sec = shot["durationInFrames"] / fps
        if abs(actual_sec - expected_sec) > 0.05:
            return {
                "scope": sid,
                "issue": "shot_duration_mismatch",
                "detail": f"wav={actual_sec:.3f}s vs expected={expected_sec:.3f}s",
            }
        return None

    seg_jobs: list[tuple[str, dict[str, Any], Path]] = []
    for shot in shots:
        sid = validate_shot_id(shot["id"])
        for seg in shot.get("segments", []):
            idx = seg["index"]
            seg_jobs.append((sid, seg, safe_child_path(seg_dir, f"{sid}_seg{idx:02d}.wav")))

    def _audit_seg(job: tuple[str, dict[str, Any], Path]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        sid, seg, seg_wav = job
        idx = seg["index"]
        scope = f"{sid}#seg{idx:02d}"
        if not seg_wav.is_file():
            return None, [{"scope": scope, "issue": "missing_segment_wav", "detail": str(seg_wav)}]

        samples = read_pcm16_wav(seg_wav)
        m = compute_clip_metrics(samples)
        ups, v_list = check_segment_gates(
            scope=scope,
            metrics=m,
            tts_text=seg.get("ttsText") or seg["text"],
            max_half_swing=args.max_half_swing,
        )
        rec = {
            "shotId": sid,
            "segmentIndex": idx,
            "text": seg["text"],
            "ttsText": seg.get("ttsText", seg["text"]),
            "targetRmsOffsetDb": float(seg.get("targetRmsOffsetDb") or 0.0),
            "unitsPerSec": ups,
            **m,
        }
        return rec, v_list

    workers = max(1, args.workers)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        shot_errs = list(pool.map(_check_shot_duration, shots))
        seg_outcomes = list(pool.map(_audit_seg, seg_jobs))

    for err in shot_errs:
        if err is not None:
            violations.append(err)

    seg_records: list[dict[str, Any]] = []
    rms_vals: list[float] = []
    norm_rms_vals: list[float] = []
    for rec, v_list in seg_outcomes:
        if rec is not None:
            seg_records.append(rec)
            if rec["activeRmsDb"] > -90.0:
                rms_vals.append(rec["activeRmsDb"])
                norm_rms_vals.append(rec["activeRmsDb"] - float(rec.get("targetRmsOffsetDb") or 0.0))
        violations.extend(v_list)

    spread_db = round(max(norm_rms_vals) - min(norm_rms_vals), 2) if norm_rms_vals else 0.0
    if spread_db > args.max_rms_spread:
        violations.append({
            "scope": "global",
            "issue": "excessive_cross_segment_rms_spread",
            "detail": f"rmsSpreadDb={spread_db}dB > {args.max_rms_spread}dB",
        })

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    passed = len(violations) == 0
    report = {
        "passed": passed,
        "elapsedMs": elapsed_ms,
        "checkedSegments": len(seg_records),
        "minActiveRmsDb": round(min(rms_vals), 2) if rms_vals else None,
        "maxActiveRmsDb": round(max(rms_vals), 2) if rms_vals else None,
        "rmsSpreadDb": spread_db,
        "maxHalfSwingDb": round(max((r["halfSwingDb"] for r in seg_records), default=0.0), 2),
        "violationCount": len(violations),
        "violations": violations,
        "segments": seg_records,
    }
    write_json_output(report, Path(args.output))
    print(f"[tech-video-production] Audited {len(seg_records)} segment(s) in {elapsed_ms} ms (passed={passed}).")
    if not passed:
        print(
            f"[tech-video-production] AUDIT FAILED with {len(violations)} violation(s). Inspect {args.output}.",
            file=sys.stderr,
        )
        sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Broadcast-grade Edge TTS synthesis, in-process decoding, vectorized loudness leveling & timeline CLI"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # --- build ---
    p_build = sub.add_parser("build", help="Synthesize, level in parallel, assemble per-shot WAVs, and emit timeline JSON/TS")
    p_build.add_argument("--manifest", required=True, help="Input storyboard/manifest JSON path")
    p_build.add_argument("--audio-dir", required=True, help="Directory for output segments/ and shots/ WAVs")
    p_build.add_argument("--output", required=True, help="Output timeline JSON path")
    p_build.add_argument("--remotion-ts", default=None, help="Optional Remotion TypeScript timeline output path")
    p_build.add_argument("--tts-provider", default=None, choices=["edge", "openai", "azure"], help="TTS provider (default: manifest ttsProvider or 'edge')")
    p_build.add_argument("--pronunciation-dict", default=None, help="Optional extra JSON pronunciation dictionary")
    p_build.add_argument("--audio-url-prefix", default="audio/shots", help="Prefix stored in shot.audioFile")
    p_build.add_argument("--target-rms", type=float, default=-18.5, help="Target gated active speech RMS in dBFS")
    p_build.add_argument("--peak-ceiling", type=float, default=-2.0, help="Lookahead soft limiter ceiling in dBFS")
    p_build.add_argument("--lead-in", type=float, default=0.25, help="Leading silence per shot in seconds")
    p_build.add_argument("--inter-gap", type=float, default=0.35, help="Silence gap between segments in seconds")
    p_build.add_argument("--tail-pad", type=float, default=0.65, help="Trailing settle silence per shot in seconds")
    p_build.add_argument("--chapter-gap", type=float, default=0.0, help="Extra breathing silence appended at chapter boundaries in seconds")
    p_build.add_argument("--min-interval", type=float, default=0.5, help="Cross-process min seconds between TTS calls")
    p_build.add_argument("--concurrency", type=int, default=4, help="Max concurrent TTS requests within rate limit")
    p_build.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Parallel in-process audio worker threads")
    p_build.add_argument("--master-wav", default=None, help="Optional path to write one continuous sample-exact master WAV (zero A/V drift for long courses)")
    p_build.add_argument("--run-audit", action="store_true", help="Run acoustic gate audit in-process immediately after build")
    p_build.add_argument("--audit-output", default=None, help="Audit JSON output path when --run-audit is enabled")
    p_build.add_argument("--max-rms-spread", type=float, default=0.8, help="Max allowed cross-segment RMS spread for --run-audit")
    p_build.add_argument("--max-half-swing", type=float, default=4.0, help="Max allowed intra-sentence swing for --run-audit")

    # --- level ---
    p_level = sub.add_parser("level", help="In-process zero-cutoff trim & broadcast-level an audio file or directory")
    p_level.add_argument("--input", required=True, help="Input audio file or directory of audio files")
    p_level.add_argument("--output-wav", required=True, help="Output WAV file path (or directory if --input is a dir)")
    p_level.add_argument("--target-rms", type=float, default=-18.5, help="Target gated active speech RMS in dBFS")
    p_level.add_argument("--peak-ceiling", type=float, default=-2.0, help="Lookahead soft limiter ceiling in dBFS")
    p_level.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Parallel in-process audio worker threads")
    p_level.add_argument("--output", required=True, help="Output JSON report file path")

    # --- audit ---
    p_audit = sub.add_parser("audit", help="Run parallel acoustic & cutoff integrity checks on generated timeline audio")
    p_audit.add_argument("--timeline", required=True, help="Path to generated timeline.json")
    p_audit.add_argument("--audio-dir", required=True, help="Audio directory containing segments/ and shots/")
    p_audit.add_argument("--max-rms-spread", type=float, default=0.8, help="Max allowed cross-segment RMS spread (dB)")
    p_audit.add_argument("--max-half-swing", type=float, default=4.0, help="Max allowed 1st-vs-2nd half swing (dB)")
    p_audit.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Parallel in-process audio worker threads")
    p_audit.add_argument("--output", required=True, help="Output audit report JSON path")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "build":
            asyncio.run(cmd_build(args))
        elif args.command == "level":
            cmd_level(args)
        elif args.command == "audit":
            cmd_audit(args)
        else:
            print(f"Unknown subcommand: {args.command}", file=sys.stderr)
            sys.exit(1)
    except Exception as exc:
        print(f"[tech-video-production] ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        if os.environ.get("DEBUG") == "1":
            import traceback

            traceback.print_exc(file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
