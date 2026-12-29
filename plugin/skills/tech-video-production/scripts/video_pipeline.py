#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = [
#   "edge-tts>=7.0.0,<8",
#   "miniaudio>=1.60,<2",
#   "numpy>=2.0.0,<3",
#   "scipy>=1.14.0,<2",
#   "soundfile>=0.12.1,<1",
# ]
# ///
"""Unified Video & Full Concurrent Course Production CLI (tech-video-production).

Directly reuses `voiceover_master.py` (co-located in `scripts/`) for all TTS synthesis,
pronunciation normalization, rate limiting, in-process C/NumPy mastering, 5-gate acoustic
auditing, and zero-drift master WAV assembly — zero duplicated audio logic.

Subcommands:
  - concurrent   : True Producer-Consumer pipeline (Webpack bundle + shot-by-shot TTS/DSP
                   + 6x GPU ShotRenderer --props pool + zero-drift mux + full A/V gates).
  - render-shots : Video-only shot-level parallel GPU renderer & zero-drift muxer for any
                   existing Remotion project + timeline.json + shots/*.wav (crash-resumable,
                   content-addressed per-shot cache, 0.0ms A/V drift at 45+ min scale).
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import hashlib
import json
import os
import platform
import queue
import random
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable

import numpy as np

# Import sibling shared utilities & audio engine (single source of truth)
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:  # pragma: no cover
    sys.path.insert(0, str(SCRIPTS_DIR))
import pipeline_common as pc  # noqa: E402
from render_worker_client import (  # noqa: E402
    WORKER_HANDSHAKE_TIMEOUT_SEC,
    WORKER_JOB_TIMEOUT_SEC,
    PersistentRenderWorker,
    can_use_persistent_worker,
    find_remotion_cmd,
)
import voiceover_master as vm  # noqa: E402

FFPROBE_TIMEOUT_SEC = 30
FFMPEG_TIMEOUT_SEC = 300
REMOTION_BUNDLE_TIMEOUT_SEC = 300
REMOTION_RENDER_TIMEOUT_SEC = 300


def find_bin(name: str, extra_dirs: list[Path] | None = None, project_dir: Path | None = None) -> str:
    extra: list[str] = [str(d) for d in (extra_dirs or [])]
    if project_dir is not None and name not in {"ffmpeg", "ffprobe"}:
        extra.append(str(project_dir / "node_modules" / ".bin"))
    try:
        return pc.find_bin(name, extra_dirs=extra, project_dir=project_dir)
    except FileNotFoundError as exc:
        raise RuntimeError(str(exc)) from exc


def detect_default_pool() -> tuple[int, int]:
    cpus = os.cpu_count() or 4
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        return min(8, max(2, cpus // 2)), 2
    return min(6, max(1, cpus // 3)), 2


def hash_bundle_dir(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if rel.startswith("public/audio") and p.suffix.lower() in {".wav", ".mp3"}:
            continue
        h.update(rel.encode("utf-8"))
        st = p.stat()
        h.update(f"|{st.st_size}|".encode("utf-8"))
        if st.st_size <= 2 * 1024 * 1024:
            h.update(p.read_bytes())
        else:
            with p.open("rb") as f:
                h.update(f.read(65536))
                f.seek(max(0, st.st_size - 65536))
                h.update(f.read(65536))
    return h.hexdigest()[:20]


def ffprobe_json(ffprobe_bin: str, media_path: Path) -> dict[str, Any]:
    out = subprocess.check_output(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration,size,bit_rate:stream=codec_type,codec_name,width,height,nb_frames,duration,r_frame_rate",
            "-of",
            "json",
            str(media_path),
        ],
        text=True,
        timeout=FFPROBE_TIMEOUT_SEC,
    )
    return json.loads(out)


def _parse_frame_rate(rate_str: Any) -> float | None:
    if rate_str is None:
        return None
    s = str(rate_str).strip()
    if not s:
        return None
    if "/" in s:
        num_s, den_s = s.split("/", 1)
        num, den = float(num_s), float(den_s)
        if den == 0.0:
            return None
        return num / den
    return float(s)


def verify_shot_mp4(
    ffprobe_bin: str,
    mp4_path: Path,
    expected_frames: int,
    expected_fps: int | None = None,
) -> bool:
    if not mp4_path.is_file() or mp4_path.stat().st_size < 1024:
        return False
    try:
        info = ffprobe_json(ffprobe_bin, mp4_path)
        vstreams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
        if not vstreams or int(vstreams[0].get("nb_frames") or 0) != expected_frames:
            return False
        if expected_fps is not None:
            actual_fps = _parse_frame_rate(vstreams[0].get("r_frame_rate"))
            if actual_fps is None or abs(actual_fps - float(expected_fps)) > 0.05:
                return False
        return True
    except Exception as exc:
        print(f"[WARN] verify_shot_mp4 failed for {mp4_path}: {exc}", file=sys.stderr)
        return False


def _fmt_srt_time(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000.0)))
    h, rem = divmod(ms_total, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _fmt_chapter_clock(sec: float) -> str:
    s_total = max(0, int(round(sec)))
    h, rem = divmod(s_total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def emit_srt_and_chapters(
    shots: list[dict[str, Any]],
    chapters: list[dict[str, Any]],
    fps: int,
    out_mp4: Path,
    ffmeta_path: Path,
) -> dict[str, str]:
    """Exports soft subtitles (.srt), platform chapter timestamps (.chapters.txt),
    and FFMETADATA1 file for native MP4 embedded chapter markers."""
    srt_path = out_mp4.with_suffix(".srt")
    chapters_txt_path = out_mp4.with_suffix(".chapters.txt")

    # 1. Soft subtitles (.srt)
    srt_lines: list[str] = []
    cue = 1
    for shot in shots:
        base_sec = float(shot["startFrame"]) / float(fps)
        for seg in shot.get("segments", []):
            t0 = base_sec + float(seg["startSec"])
            t1 = max(t0 + 0.1, base_sec + float(seg["endSec"]))
            srt_lines.append(f"{cue}\n{_fmt_srt_time(t0)} --> {_fmt_srt_time(t1)}\n{seg['text']}\n")
            cue += 1
    pc.atomic_write_text(srt_path, "\n".join(srt_lines))

    # 2. Chapter timestamps + FFMETADATA1 embedded MP4 chapters
    ch_map = {c["id"]: c for c in chapters}
    ch_spans: list[tuple[str, float, float]] = []
    for shot in shots:
        cid = str(shot.get("chapterId", "ch1"))
        s0 = float(shot["startFrame"]) / float(fps)
        s1 = float(shot["startFrame"] + shot["durationInFrames"]) / float(fps)
        title = str(ch_map.get(cid, {}).get("title") or cid)
        idx = ch_map.get(cid, {}).get("index")
        label = f"CH.{idx} {title}" if idx is not None else title
        if ch_spans and ch_spans[-1][0] == label:
            ch_spans[-1] = (label, ch_spans[-1][1], s1)
        else:
            ch_spans.append((label, s0, s1))

    txt_lines = [f"{_fmt_chapter_clock(s0)} {label}" for label, s0, _ in ch_spans]
    pc.atomic_write_text(chapters_txt_path, "\n".join(txt_lines) + "\n")

    ff_lines = [";FFMETADATA1"]
    for label, s0, s1 in ch_spans:
        # Escape backslash FIRST so subsequent escapes (=, ;, #) are not double-escaped
        safe_title = (
            label.replace("\\", "\\\\")
            .replace("=", "\\=")
            .replace(";", "\\;")
            .replace("#", "\\#")
            .replace("\n", " ")
        )
        ff_lines.extend([
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={int(round(s0 * 1000))}",
            f"END={int(round(s1 * 1000))}",
            f"title={safe_title}",
        ])
    pc.atomic_write_text(ffmeta_path, "\n".join(ff_lines) + "\n")
    return {"srt": str(srt_path), "chaptersTxt": str(chapters_txt_path), "ffmeta": str(ffmeta_path)}


def _escape_ffmpeg_concat_path(path_str: str) -> str:
    if "\n" in path_str or "\r" in path_str:
        raise ValueError(f"Unsafe newline character in ffmpeg concat path: {path_str!r}")
    return path_str.replace("'", "'\\''")


def mux_and_verify(
    ffmpeg_bin: str,
    ffprobe_bin: str,
    shot_mp4s: list[str],
    master_wav: Path,
    concat_txt: Path,
    out_mp4: Path,
    audio_bitrate: str,
    expected_frames: int,
    expected_width: int,
    expected_height: int,
    ffmeta_path: Path | None = None,
    bgm_path: Path | None = None,
    bgm_db: float = -28.0,
    max_av_drift_ms: float = 50.0,
) -> dict[str, Any]:
    """Single-pass zero-reencode video concat + AAC audio mux (+ embedded chapters) + ffprobe gate."""
    _ = (bgm_path, bgm_db)  # BGM mixing is performed in-process by voiceover_master.assemble_master_wav
    t_mux_0 = time.perf_counter()
    concat_payload = "\n".join(f"file '{_escape_ffmpeg_concat_path(p)}'" for p in shot_mp4s) + "\n"
    pc.atomic_write_text(concat_txt, concat_payload)
    tmp_final = out_mp4.with_name(f"{out_mp4.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.mp4")
    tmp_final.unlink(missing_ok=True)

    cmd = [
        ffmpeg_bin, "-v", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_txt),
        "-i", str(master_wav),
    ]
    meta_idx: int | None = None
    if ffmeta_path and ffmeta_path.is_file():
        cmd.extend(["-i", str(ffmeta_path)])
        meta_idx = 2

    cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])
    if meta_idx is not None:
        cmd.extend(["-map_metadata", str(meta_idx)])

    cmd.extend([
        "-c:v", "copy", "-c:a", "aac", "-b:a", audio_bitrate,
        "-movflags", "+faststart", str(tmp_final),
    ])
    try:
        subprocess.run(cmd, check=True, timeout=FFMPEG_TIMEOUT_SEC)
        tmp_final.replace(out_mp4)
    except BaseException:
        tmp_final.unlink(missing_ok=True)
        raise
    mux_ms = round((time.perf_counter() - t_mux_0) * 1000.0, 1)

    t_v0 = time.perf_counter()
    probe = ffprobe_json(ffprobe_bin, out_mp4)
    vstream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), None)
    astream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not vstream or not astream:
        raise RuntimeError(f"Output MP4 missing video or audio stream: {out_mp4}")

    actual_frames = int(vstream.get("nb_frames") or 0)
    v_dur = float(vstream.get("duration") or 0.0)
    a_dur = float(astream.get("duration") or 0.0)
    av_drift_ms = round(abs(v_dur - a_dur) * 1000.0, 1)
    verify_ms = round((time.perf_counter() - t_v0) * 1000.0, 1)

    violations: list[dict[str, Any]] = []
    if actual_frames != expected_frames:
        violations.append({"scope": "video", "issue": "frame_count_mismatch", "detail": f"{actual_frames} != {expected_frames}"})
    if av_drift_ms > max_av_drift_ms:
        violations.append({"scope": "av_sync", "issue": "av_drift_exceeded", "detail": f"{av_drift_ms}ms > {max_av_drift_ms}ms"})
    if int(vstream.get("width") or 0) != expected_width or int(vstream.get("height") or 0) != expected_height:
        violations.append({
            "scope": "video",
            "issue": "resolution_mismatch",
            "detail": f"{vstream.get('width')}x{vstream.get('height')} != {expected_width}x{expected_height}",
        })

    return {
        "muxMs": mux_ms,
        "verifyMs": verify_ms,
        "actualFrames": actual_frames,
        "videoDurationSec": round(v_dur, 3),
        "audioDurationSec": round(a_dur, 3),
        "avDriftMs": av_drift_ms,
        "maxAvDriftMs": max_av_drift_ms,
        "sizeMB": round(out_mp4.stat().st_size / (1024 * 1024), 2),
        "violations": violations,
    }


def _validate_fps_and_shots(
    fps: int, shots: Any, *, allow_default_id: bool = False
) -> list[str]:
    """Validate positive fps, non-empty shots list, safe shot IDs, and uniqueness."""
    if fps <= 0:
        raise ValueError(f"Invalid fps ({fps}): must be a positive integer.")
    if not shots or not isinstance(shots, list):
        raise ValueError("Manifest/timeline must contain a non-empty 'shots' array.")
    seen: set[str] = set()
    validated: list[str] = []
    for idx, shot in enumerate(shots):
        if not isinstance(shot, dict):
            raise ValueError(f"Shot at index {idx} must be a JSON object.")
        raw_id = shot.get("id")
        if raw_id is None and allow_default_id:
            raw_id = f"shot-{idx + 1:02d}"
        sid = pc.validate_shot_id(raw_id)
        if sid in seen:
            raise ValueError(f"Duplicate shot id detected: {sid!r}")
        seen.add(sid)
        validated.append(sid)
    return validated


def _open_persistent_worker_or_fallback(
    node_bin: str | None,
    project_dir: Path,
    bundle_dir: Path,
    env: dict[str, str],
    recycle_every: int,
) -> PersistentRenderWorker | None:
    if not node_bin:
        return None
    try:
        return PersistentRenderWorker(node_bin, project_dir, bundle_dir, env, recycle_every=recycle_every)
    except Exception as exc:
        print(f"[WARN] PersistentRenderWorker init failed, falling back to CLI render: {exc}", file=sys.stderr)
        return None


def _safe_close_worker(worker_inst: Any, *, force: bool = False) -> None:
    """Close a PersistentRenderWorker (or test double), tolerating fakes without a `force` kwarg."""
    try:
        worker_inst.close(force=force)
    except TypeError:
        worker_inst.close()


def _render_shot_with_retry(
    *,
    sid: str,
    dur_f: int,
    sig: str,
    shots_cache_dir: Path,
    force_all: bool,
    force_set: set[str],
    ffprobe_bin: str,
    retries: int,
    worker_inst: PersistentRenderWorker | None,
    worker_payload_base: dict[str, Any],
    cli_cmd_builder: Any,
    project_dir: Path,
    env: dict[str, str],
    expected_fps: int | None = None,
    worker_factory: Callable[[], PersistentRenderWorker | None] | None = None,
    on_worker_closed: Callable[[PersistentRenderWorker], None] | None = None,
    max_worker_restarts: int = 2,
    retry_backoff_base: float = 1.0,
    abort_event: threading.Event | None = None,
) -> tuple[dict[str, Any], PersistentRenderWorker | None]:
    """Check per-shot content-addressed cache or render with retries (persistent worker or CLI)."""
    dst_mp4 = pc.safe_child_path(shots_cache_dir, f"{sid}.mp4")
    meta_file = pc.safe_child_path(shots_cache_dir, f"{sid}.meta")

    t_s0 = time.perf_counter()
    if not force_all and sid not in force_set:
        if meta_file.is_file() and meta_file.read_text("utf-8").strip() == sig and verify_shot_mp4(ffprobe_bin, dst_mp4, dur_f, expected_fps=expected_fps):
            return {
                "shotId": sid,
                "frames": dur_f,
                "cached": True,
                "elapsedMs": round((time.perf_counter() - t_s0) * 1000.0, 1),
                "mp4": str(dst_mp4),
            }, worker_inst

    tmp_mp4 = pc.safe_child_path(shots_cache_dir, f"{sid}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.mp4")
    last_err = ""
    worker_restarts = 0
    total_attempts = retries + 1
    for attempt in range(1, total_attempts + 1):
        if abort_event is not None and abort_event.is_set():
            raise RuntimeError(f"Shot {sid} aborted before attempt {attempt}")
        tmp_mp4.unlink(missing_ok=True)
        if worker_inst is not None:
            try:
                payload = {**worker_payload_base, "output": str(tmp_mp4)}
                resp = worker_inst.run_job(payload, timeout_sec=REMOTION_RENDER_TIMEOUT_SEC)
                rc = 0 if resp.get("ok") else 1
                err_txt = str(resp.get("error") or "")
            except Exception as exc:
                print(f"[WARN] PersistentRenderWorker failed on {sid} (attempt {attempt}): {exc}", file=sys.stderr)
                rc, err_txt = 1, str(exc)
                failed_worker = worker_inst
                worker_inst = None
                _safe_close_worker(failed_worker, force=True)
                if on_worker_closed is not None:
                    on_worker_closed(failed_worker)
                if (
                    worker_factory is not None
                    and worker_restarts < max_worker_restarts
                    and attempt < total_attempts
                    and (abort_event is None or not abort_event.is_set())
                ):
                    worker_restarts += 1
                    worker_inst = worker_factory()
        else:
            try:
                proc = subprocess.run(
                    cli_cmd_builder(tmp_mp4),
                    cwd=str(project_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=REMOTION_RENDER_TIMEOUT_SEC,
                )
                rc = proc.returncode
                err_txt = (proc.stderr or proc.stdout or f"exit={rc}").strip()[-400:]
            except subprocess.TimeoutExpired as exc:
                rc = 124
                err_txt = f"remotion render timed out after {exc.timeout}s"

        if rc == 0 and verify_shot_mp4(ffprobe_bin, tmp_mp4, dur_f, expected_fps=expected_fps):
            tmp_mp4.replace(dst_mp4)
            pc.atomic_write_text(meta_file, sig)
            dt_ms = round((time.perf_counter() - t_s0) * 1000.0, 1)
            eff = round(dur_f / max(0.001, dt_ms / 1000.0), 1)
            return {
                "shotId": sid,
                "frames": dur_f,
                "cached": False,
                "attempts": attempt,
                "elapsedMs": dt_ms,
                "effectiveFps": eff,
                "mp4": str(dst_mp4),
            }, worker_inst
        last_err = err_txt
        tmp_mp4.unlink(missing_ok=True)
        if attempt < total_attempts and retry_backoff_base > 0:
            delay = min(15.0, retry_backoff_base * (2 ** (attempt - 1))) + random.uniform(0.0, 0.25 * retry_backoff_base)
            if abort_event is not None:
                if abort_event.wait(delay):
                    raise RuntimeError(f"Shot {sid} aborted during retry backoff: {last_err}")
            else:
                time.sleep(delay)

    raise RuntimeError(f"Shot {sid} failed after {total_attempts} attempts: {last_err}")


def _build_chapters_meta(
    board: dict[str, Any], shots_in: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[int]]:
    """Build chapter metadata table, lookup map, and per-shot chapter position indices."""
    chapters_in = board.get("chapters") or [
        {"id": "ch1", "index": 1, "title": str(board.get("title", "Main")), "color": "#3B82F6"}
    ]
    chapters_meta = [
        {
            "id": ch["id"],
            "index": int(ch.get("index", idx + 1)),
            "title": str(ch["title"]),
            "color": str(ch.get("color", "#3B82F6")),
            "shotCount": sum(1 for s in shots_in if s.get("chapterId", "ch1") == ch["id"]),
        }
        for idx, ch in enumerate(chapters_in)
    ]
    chapter_map = {c["id"]: c for c in chapters_meta}
    ch_seen: dict[str, int] = {}
    shot_pos_in_chapter: list[int] = []
    for s in shots_in:
        cid = str(s.get("chapterId", "ch1"))
        pos = ch_seen.get(cid, 0)
        shot_pos_in_chapter.append(pos)
        ch_seen[cid] = pos + 1
    return chapters_meta, chapter_map, shot_pos_in_chapter


def _validate_concurrent_chapters(
    validated_ids: list[str],
    shots_in: list[dict[str, Any]],
    chapter_map: dict[str, dict[str, Any]],
) -> None:
    """Fail-fast check that every shot references an existing chapter before TTS/rendering."""
    for sid, shot in zip(validated_ids, shots_in):
        cid = str(shot.get("chapterId", "ch1"))
        if cid not in chapter_map:
            raise ValueError(
                f"Shot {sid!r} references unknown chapterId {cid!r}; "
                f"available chapters: {sorted(chapter_map)}"
            )


def _validate_concurrent_segments(
    validated_ids: list[str],
    shots_in: list[dict[str, Any]],
) -> None:
    """Fail-fast check that every shot has a non-empty segments list of str or dict."""
    for sid, shot in zip(validated_ids, shots_in):
        segs = shot.get("segments")
        if not isinstance(segs, list) or len(segs) == 0:
            raise ValueError(f"Shot {sid!r} must contain a non-empty 'segments' array.")
        for idx, item in enumerate(segs):
            if not isinstance(item, (str, dict)):
                raise ValueError(
                    f"Shot {sid!r} segment[{idx}] must be a str or dict, got {type(item).__name__}."
                )
            if isinstance(item, dict) and "text" not in item:
                raise ValueError(
                    f"Shot {sid!r} segment[{idx}] object is missing required 'text' field."
                )


def _build_timeline_output(
    *,
    board: dict[str, Any],
    fps: int,
    width: int,
    height: int,
    theme_name: str,
    style_cfg: dict[str, Any] | None,
    style_profile: str | None,
    style_dims: dict[str, Any] | None,
    chapters_meta: list[dict[str, Any]],
    audio_meta: dict[str, Any],
    shots_out: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble timeline.json contract aligned with voiceover_master.cmd_build (includes chapters)."""
    chapters_out = (
        vm.build_chapters_timeline(
            chapters_meta,
            shots_out,
            fallback_title=str(board.get("title", "Main")),
        )
        if hasattr(vm, "build_chapters_timeline")
        and shots_out
        and all("chapterId" in s and "startFrame" in s for s in shots_out)
        else chapters_meta
    )
    return {
        "title": str(board.get("title", "Course")),
        "fps": fps,
        "width": width,
        "height": height,
        "theme": theme_name,
        **({"style": style_cfg} if style_cfg else {}),
        **({"styleProfile": style_profile} if style_profile else {}),
        **({"styleDimensions": style_dims} if style_dims else {}),
        "chapters": chapters_out,
        "totalFrames": audio_meta["totalFrames"],
        "totalDurationSec": audio_meta["totalDurationSec"],
        "audioSummary": {k: v for k, v in audio_meta.items() if k != "audioViolations"},
        "shots": shots_out,
    }


def cmd_render_shots(args: argparse.Namespace) -> None:
    """Video-only shot-level parallel GPU renderer & zero-drift muxer."""
    t_all_0 = time.perf_counter()
    project_dir = Path(args.project_dir).resolve()
    timeline_path = (project_dir / args.timeline) if not Path(args.timeline).is_absolute() else Path(args.timeline)
    audio_dir = (project_dir / args.audio_dir) if not Path(args.audio_dir).is_absolute() else Path(args.audio_dir)
    cache_dir = (project_dir / args.cache_dir) if not Path(args.cache_dir).is_absolute() else Path(args.cache_dir)
    out_mp4 = (project_dir / args.output) if not Path(args.output).is_absolute() else Path(args.output)
    report_path = (project_dir / args.report) if not Path(args.report).is_absolute() else Path(args.report)

    if not timeline_path.is_file():
        raise FileNotFoundError(f"Timeline JSON not found: {timeline_path}")

    tl = json.loads(timeline_path.read_text("utf-8"))
    fps = int(tl["fps"])
    width = int(tl.get("width", 1920))
    height = int(tl.get("height", 1080))
    total_frames = int(tl["totalFrames"])
    total_dur_sec = float(tl["totalDurationSec"])
    shots = tl.get("shots")
    validated_ids = _validate_fps_and_shots(fps, shots, allow_default_id=False)
    for sid, shot in zip(validated_ids, shots):
        raw_start = shot.get("startFrame")
        raw_dur = shot.get("durationInFrames")
        if isinstance(raw_start, bool) or not isinstance(raw_start, int) or raw_start < 0:
            raise ValueError(
                f"Shot {sid!r} has invalid startFrame {raw_start!r}: must be an integer >= 0."
            )
        if isinstance(raw_dur, bool) or not isinstance(raw_dur, int) or raw_dur <= 0:
            raise ValueError(
                f"Shot {sid!r} has invalid durationInFrames {raw_dur!r}: must be an integer > 0."
            )

    t_pre_0 = time.perf_counter()
    extra_bins = [project_dir / "bin"]
    remotion_cmd = find_remotion_cmd(project_dir, extra_bins)
    ffmpeg_bin = find_bin("ffmpeg", extra_bins, project_dir=project_dir)
    ffprobe_bin = find_bin("ffprobe", extra_bins, project_dir=project_dir)
    node_bin = None if args.no_persistent_browser else can_use_persistent_worker(project_dir, extra_bins)

    free_bytes = shutil.disk_usage(out_mp4.parent if out_mp4.parent.exists() else project_dir).free
    min_required = max(1_000_000_000, int((total_dur_sec * 6_500_000) / 8) * 2)
    if free_bytes < min_required:
        raise RuntimeError(f"Insufficient free disk space: {free_bytes / 1e9:.2f} GB free, need >= {min_required / 1e9:.2f} GB.")

    shots_cache_dir = cache_dir / "shots"
    bundle_dir = cache_dir / "bundle"
    shots_cache_dir.mkdir(parents=True, exist_ok=True)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    env = pc.build_tool_env(project_dir)
    preflight_ms = round((time.perf_counter() - t_pre_0) * 1000.0, 1)

    t_bun_0 = time.perf_counter()
    if not (args.skip_bundle and bundle_dir.is_dir()):
        subprocess.run(
            [*remotion_cmd, "bundle", args.entry, "--out-dir", str(bundle_dir), "--log=error"],
            cwd=str(project_dir), env=env, check=True, timeout=REMOTION_BUNDLE_TIMEOUT_SEC,
        )
    bundle_hash = hash_bundle_dir(bundle_dir)
    bundle_ms = round((time.perf_counter() - t_bun_0) * 1000.0, 1)

    t_ren_0 = time.perf_counter()
    force_set = {s.strip() for s in args.force_shots.split(",") if s.strip()}
    force_all = "all" in force_set
    progress_lock = threading.Lock()
    done_count = 0
    total_shots = len(shots)

    def _log_progress(sid: str, cached: bool, eff_fps: float | None) -> None:
        nonlocal done_count
        with progress_lock:
            done_count += 1
            elapsed = time.perf_counter() - t_ren_0
            eta = (elapsed / done_count) * (total_shots - done_count) if done_count > 0 else 0.0
            tag = "cached" if cached else f"{eff_fps} fps"
            print(
                f"[video_pipeline:render-shots] [{done_count}/{total_shots}] {sid} ({tag}) | "
                f"elapsed={elapsed:.1f}s | ETA={eta:.1f}s",
                flush=True,
            )

    shot_queue: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
    for sid, sh in zip(validated_ids, shots):
        shot_queue.put((sid, sh))
    abort_event = threading.Event()
    by_id: dict[str, dict[str, Any]] = {}
    results_lock = threading.Lock()
    workers_lock = threading.Lock()
    active_workers: set[Any] = set()

    def _open_tracked_worker() -> PersistentRenderWorker | None:
        if abort_event.is_set():
            return None
        w = _open_persistent_worker_or_fallback(
            node_bin, project_dir, bundle_dir, env, args.recycle_browser_every
        )
        if w is not None:
            should_close = False
            with workers_lock:
                if abort_event.is_set():
                    should_close = True
                else:
                    active_workers.add(w)
            if should_close:
                _safe_close_worker(w, force=True)
                return None
        return w

    def _unregister_worker(w: Any) -> None:
        with workers_lock:
            active_workers.discard(w)

    def _force_close_all_active_workers() -> None:
        with workers_lock:
            to_close = list(active_workers)
            active_workers.clear()
        for w in to_close:
            try:
                _safe_close_worker(w, force=True)
            except Exception as exc:  # pragma: no cover
                print(f"[WARN] Failed to force-close worker: {exc}", file=sys.stderr)

    def _render_worker() -> None:
        worker_inst = _open_tracked_worker()
        try:
            while not abort_event.is_set():
                try:
                    sid, shot = shot_queue.get_nowait()
                except queue.Empty:
                    break
                f0 = int(shot["startFrame"])
                dur_f = int(shot["durationInFrames"])
                f1 = f0 + dur_f - 1
                sig = hashlib.sha256(
                    f"{bundle_hash}|{args.composition}|{sid}|{f0}|{dur_f}|{fps}|{width}x{height}|{args.video_bitrate}".encode()
                ).hexdigest()[:20]

                def _cli_cmd(tmp_mp4: Path, _f0: int = f0, _f1: int = f1) -> list[str]:
                    return [
                        *remotion_cmd, "render", str(bundle_dir), args.composition, str(tmp_mp4),
                        f"--frames={_f0}-{_f1}", "--muted", f"--concurrency={args.concurrency_per_worker}",
                        f"--video-bitrate={args.video_bitrate}", "--log=error",
                    ]

                try:
                    res, worker_inst = _render_shot_with_retry(
                        sid=sid,
                        dur_f=dur_f,
                        sig=sig,
                        shots_cache_dir=shots_cache_dir,
                        force_all=force_all,
                        force_set=force_set,
                        ffprobe_bin=ffprobe_bin,
                        retries=args.retries,
                        worker_inst=worker_inst,
                        worker_payload_base={
                            "type": "render",
                            "id": sid,
                            "composition": args.composition,
                            "frameRange": [f0, f1],
                            "concurrency": args.concurrency_per_worker,
                            "videoBitrate": args.video_bitrate,
                        },
                        cli_cmd_builder=_cli_cmd,
                        project_dir=project_dir,
                        env=env,
                        expected_fps=fps,
                        worker_factory=_open_tracked_worker,
                        on_worker_closed=_unregister_worker,
                        abort_event=abort_event,
                    )
                except BaseException:
                    abort_event.set()
                    _force_close_all_active_workers()
                    raise
                _log_progress(sid, bool(res["cached"]), res.get("effectiveFps"))
                with results_lock:
                    by_id[sid] = res
        finally:
            if worker_inst is not None:
                should_close = False
                with workers_lock:
                    if worker_inst in active_workers:
                        active_workers.discard(worker_inst)
                        should_close = True
                if should_close:
                    _safe_close_worker(worker_inst)

    workers = max(1, min(args.workers, len(shots)))
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_render_worker) for _ in range(workers)]
            for fut in concurrent.futures.as_completed(futs):
                fut.result()
    except BaseException:
        abort_event.set()
        _force_close_all_active_workers()
        raise
    finally:
        _force_close_all_active_workers()
    shot_results = [by_id[sid] for sid in validated_ids]

    render_wall_ms = round((time.perf_counter() - t_ren_0) * 1000.0, 1)
    cached_shots = sum(1 for r in shot_results if r["cached"])
    rendered_frames = sum(r["frames"] for r in shot_results if not r["cached"])

    bgm_p = Path(args.bgm).resolve() if args.bgm else None
    target_lufs = None if args.target_lufs >= 0 else args.target_lufs
    style_dims = tl.get("styleDimensions") if isinstance(tl.get("styleDimensions"), dict) else None
    if style_dims is None:
        sb_fallback = project_dir / "src" / "data" / "storyboard.json"
        if sb_fallback.is_file():
            try:
                sb_data = json.loads(sb_fallback.read_text("utf-8"))
                if isinstance(sb_data.get("styleDimensions"), dict):
                    style_dims = sb_data["styleDimensions"]
            except Exception as exc:
                print(f"[WARN] Failed to read fallback storyboard {sb_fallback}: {exc}", file=sys.stderr)
                style_dims = None
    effective_chapter_sfx = resolve_chapter_sfx(args.chapter_sfx, style_dims)
    if args.master_wav and Path(args.master_wav).is_file() and not bgm_p and not effective_chapter_sfx and target_lufs is None:
        master_wav_path = Path(args.master_wav).resolve()
        audio_info = {"masterWav": str(master_wav_path), "elapsedMs": 0.0}
    else:
        master_wav_path = cache_dir / "master_audio.wav"
        audio_info = vm.assemble_master_wav(
            shots, audio_dir, master_wav_path, total_frames, fps,
            bgm_path=bgm_p, bgm_duck_db=args.bgm_db, bgm_idle_db=args.bgm_idle_db,
            chapter_sfx=effective_chapter_sfx, target_lufs=target_lufs,
        )

    deliverables = emit_srt_and_chapters(shots, tl.get("chapters", []), fps, out_mp4, cache_dir / "chapters.ffmeta")
    mv = mux_and_verify(
        ffmpeg_bin, ffprobe_bin, [r["mp4"] for r in shot_results], master_wav_path,
        cache_dir / "concat_video.txt", out_mp4, args.audio_bitrate, total_frames, width, height,
        ffmeta_path=Path(deliverables["ffmeta"]),
    )
    total_wall_ms = round((time.perf_counter() - t_all_0) * 1000.0, 1)

    report = {
        "mode": "render-shots",
        "passed": len(mv["violations"]) == 0,
        "violations": mv["violations"],
        "output": str(out_mp4),
        "deliverables": {"mp4": str(out_mp4), "srt": deliverables["srt"], "chaptersTxt": deliverables["chaptersTxt"]},
        "sizeMB": mv["sizeMB"],
        "totalFrames": total_frames,
        "actualFrames": mv["actualFrames"],
        "videoDurationSec": mv["videoDurationSec"],
        "audioDurationSec": mv["audioDurationSec"],
        "avDriftMs": mv["avDriftMs"],
        "workers": workers,
        "concurrencyPerWorker": args.concurrency_per_worker,
        "shotSummary": {
            "totalShots": len(shots),
            "renderedShots": len(shots) - cached_shots,
            "cachedShots": cached_shots,
            "renderedFrames": rendered_frames,
            "aggregateRenderFps": round(rendered_frames / max(0.001, render_wall_ms / 1000.0), 1) if rendered_frames > 0 else None,
        },
        "timingsMs": {
            "preflight": preflight_ms,
            "bundle": bundle_ms,
            "shotRenderPool": render_wall_ms,
            "masterAudioAssembly": audio_info["elapsedMs"],
            "concatAndMux": mv["muxMs"],
            "postflightVerify": mv["verifyMs"],
            "totalWall": total_wall_ms,
        },
        "shots": shot_results,
    }
    vm.write_json_output(report, report_path)
    print(
        f"[video_pipeline:render-shots] {len(shots)} shots ({len(shots) - cached_shots} rendered / {cached_shots} cached) | "
        f"render={render_wall_ms/1000:.2f}s | mux={mv['muxMs']/1000:.2f}s | total={total_wall_ms/1000:.2f}s | "
        f"frames={mv['actualFrames']}/{total_frames} | A/V drift={mv['avDriftMs']}ms | passed={report['passed']}"
    )
    if mv["violations"]:
        sys.exit(1)


def resolve_chapter_sfx(explicit_sfx: str | None, style_dimensions: dict[str, Any] | None) -> str | None:
    """Defaults chapter_sfx to 'chime' when audioMood is 'bgm-duck-sfx' and --chapter-sfx is not set."""
    if explicit_sfx:
        return explicit_sfx
    if isinstance(style_dimensions, dict) and style_dimensions.get("audioMood") == "bgm-duck-sfx":
        return "chime"
    return None


def _prepare_concurrent_context(args: argparse.Namespace) -> dict[str, Any]:
    """Validate manifest, resolve binaries/paths, check disk space, and pre-validate chapters."""
    project_dir = Path(args.project_dir).resolve()
    manifest_path = (project_dir / args.manifest) if not Path(args.manifest).is_absolute() else Path(args.manifest)
    audio_dir = (project_dir / args.audio_dir) if not Path(args.audio_dir).is_absolute() else Path(args.audio_dir)
    cache_dir = (project_dir / args.cache_dir) if not Path(args.cache_dir).is_absolute() else Path(args.cache_dir)
    out_mp4 = (project_dir / args.output) if not Path(args.output).is_absolute() else Path(args.output)
    report_path = (project_dir / args.report) if not Path(args.report).is_absolute() else Path(args.report)

    seg_dir = audio_dir / "segments"
    shot_wav_dir = audio_dir / "shots"
    shots_mp4_dir = cache_dir / "shots"
    props_dir = cache_dir / "props"
    bundle_dir = cache_dir / "bundle"
    for d in (seg_dir, shot_wav_dir, shots_mp4_dir, props_dir, out_mp4.parent):
        d.mkdir(parents=True, exist_ok=True)

    extra_bins = [project_dir / "bin"]
    remotion_cmd = find_remotion_cmd(project_dir, extra_bins)
    ffmpeg_bin = find_bin("ffmpeg", extra_bins, project_dir=project_dir)
    ffprobe_bin = find_bin("ffprobe", extra_bins, project_dir=project_dir)
    node_bin = None if args.no_persistent_browser else can_use_persistent_worker(project_dir, extra_bins)

    env = pc.build_tool_env(project_dir)

    board = json.loads(manifest_path.read_text("utf-8"))
    fps = int(board.get("fps", 30))
    width = int(board.get("width", 1920))
    height = int(board.get("height", 1080))
    theme_name = str(board.get("theme", "dark-tech"))
    style_cfg = board.get("style") if isinstance(board.get("style"), dict) else None
    style_profile = str(board["styleProfile"]) if isinstance(board.get("styleProfile"), str) and board.get("styleProfile") else None
    style_dims = board.get("styleDimensions") if isinstance(board.get("styleDimensions"), dict) else None
    voice = str(board.get("voice", "zh-CN-YunxiNeural"))
    rate = str(board.get("rate", "+0%"))
    default_provider_name = str(args.tts_provider or board.get("ttsProvider") or "edge")
    shots_in = board.get("shots") or board.get("sections")
    validated_ids = _validate_fps_and_shots(fps, shots_in, allow_default_id=True)

    est_dur_sec = max(60.0, len(shots_in) * 45.0)
    free_bytes = shutil.disk_usage(out_mp4.parent).free
    min_required = max(1_000_000_000, int((est_dur_sec * 6_500_000) / 8) * 2)
    if free_bytes < min_required:
        raise RuntimeError(
            f"Insufficient free disk space: {free_bytes / 1e9:.2f} GB free, need >= {min_required / 1e9:.2f} GB."
        )

    chapters_meta, chapter_map, shot_pos_in_chapter = _build_chapters_meta(board, shots_in)
    _validate_concurrent_chapters(validated_ids, shots_in, chapter_map)
    _validate_concurrent_segments(validated_ids, shots_in)

    rules = vm.load_pronunciation_dict(args.pronunciation_dict, board.get("pronunciationDict"))
    force_set = {s.strip() for s in args.force_shots.split(",") if s.strip()}
    force_all = "all" in force_set

    return {
        "project_dir": project_dir,
        "audio_dir": audio_dir,
        "cache_dir": cache_dir,
        "out_mp4": out_mp4,
        "report_path": report_path,
        "seg_dir": seg_dir,
        "shot_wav_dir": shot_wav_dir,
        "shots_mp4_dir": shots_mp4_dir,
        "props_dir": props_dir,
        "bundle_dir": bundle_dir,
        "remotion_cmd": remotion_cmd,
        "ffmpeg_bin": ffmpeg_bin,
        "ffprobe_bin": ffprobe_bin,
        "node_bin": node_bin,
        "env": env,
        "board": board,
        "fps": fps,
        "width": width,
        "height": height,
        "theme_name": theme_name,
        "style_cfg": style_cfg,
        "style_profile": style_profile,
        "style_dims": style_dims,
        "voice": voice,
        "rate": rate,
        "default_provider_name": default_provider_name,
        "shots_in": shots_in,
        "validated_ids": validated_ids,
        "chapters_meta": chapters_meta,
        "chapter_map": chapter_map,
        "shot_pos_in_chapter": shot_pos_in_chapter,
        "rules": rules,
        "force_set": force_set,
        "force_all": force_all,
    }


def _run_concurrent_pipeline(
    ctx: dict[str, Any], args: argparse.Namespace, since_t0: Callable[[], float]
) -> dict[str, Any]:
    """Execute concurrent Webpack bundler + async TTS/DSP producer + GPU consumer pool."""
    project_dir: Path = ctx["project_dir"]
    bundle_dir: Path = ctx["bundle_dir"]
    seg_dir: Path = ctx["seg_dir"]
    shot_wav_dir: Path = ctx["shot_wav_dir"]
    shots_mp4_dir: Path = ctx["shots_mp4_dir"]
    props_dir: Path = ctx["props_dir"]
    remotion_cmd: list[str] = ctx["remotion_cmd"]
    ffprobe_bin: str = ctx["ffprobe_bin"]
    node_bin: str | None = ctx["node_bin"]
    env: dict[str, str] = ctx["env"]
    fps: int = ctx["fps"]
    width: int = ctx["width"]
    height: int = ctx["height"]
    shots_in: list[dict[str, Any]] = ctx["shots_in"]
    validated_ids: list[str] = ctx["validated_ids"]
    chapters_meta: list[dict[str, Any]] = ctx["chapters_meta"]
    chapter_map: dict[str, dict[str, Any]] = ctx["chapter_map"]
    shot_pos_in_chapter: list[int] = ctx["shot_pos_in_chapter"]

    bundle_ready = threading.Event()
    abort_event = threading.Event()
    bundle_info: dict[str, Any] = {"hash": None, "error": None, "doneAtS": None, "elapsedMs": None}
    work_q: queue.Queue[dict[str, Any] | None] = queue.Queue()
    milestones: dict[str, Any] = {
        "tBundleStartS": 0.0,
        "tBundleDoneS": None,
        "tFirstShotAudioReadyS": None,
        "tFirstShotRenderStartS": None,
        "tAllAudioDoneS": None,
        "tAllRenderDoneS": None,
        "tMuxDoneS": None,
    }
    milestones_lock = threading.Lock()
    results_lock = threading.Lock()
    workers_lock = threading.Lock()
    active_workers: set[Any] = set()
    render_results: dict[str, dict[str, Any]] = {}
    render_errors: list[str] = []
    completed_renders = 0
    total_shots = len(shots_in)

    def _first_abort_reason() -> str:
        with results_lock:
            first_render_err = render_errors[0] if render_errors else None
        return bundle_info["error"] or first_render_err or "consumer failure"

    def _open_tracked_worker() -> PersistentRenderWorker | None:
        if abort_event.is_set():
            return None
        w = _open_persistent_worker_or_fallback(
            node_bin, project_dir, bundle_dir, env, args.recycle_browser_every
        )
        if w is not None:
            should_close = False
            with workers_lock:
                if abort_event.is_set():
                    should_close = True
                else:
                    active_workers.add(w)
            if should_close:
                _safe_close_worker(w, force=True)
                return None
        return w

    def _unregister_worker(w: Any) -> None:
        with workers_lock:
            active_workers.discard(w)

    def _force_close_all_active_workers() -> None:
        with workers_lock:
            to_close = list(active_workers)
            active_workers.clear()
        for w in to_close:
            try:
                _safe_close_worker(w, force=True)
            except Exception as exc:  # pragma: no cover
                print(f"[WARN] Failed to force-close worker: {exc}", file=sys.stderr)

    def _bundler() -> None:
        tb0 = time.perf_counter()
        try:
            if not (args.skip_bundle and bundle_dir.is_dir()):
                subprocess.run(
                    [*remotion_cmd, "bundle", args.entry, "--out-dir", str(bundle_dir), "--log=error"],
                    cwd=str(project_dir), env=env, check=True, timeout=REMOTION_BUNDLE_TIMEOUT_SEC,
                )
            bundle_info["hash"] = hash_bundle_dir(bundle_dir)
            bundle_info["elapsedMs"] = round((time.perf_counter() - tb0) * 1000.0, 1)
            bundle_info["doneAtS"] = since_t0()
            with milestones_lock:
                milestones["tBundleDoneS"] = bundle_info["doneAtS"]
            print(f"[video_pipeline:concurrent] Webpack bundle ready in {bundle_info['doneAtS']}s (persistent_browser={bool(node_bin)})", flush=True)
        except Exception as exc:
            bundle_info["error"] = str(exc)
            abort_event.set()
        finally:
            bundle_ready.set()

    bundler = threading.Thread(target=_bundler, name="webpack-bundler", daemon=True)
    bundler.start()

    def _consumer(worker_id: int) -> None:
        nonlocal completed_renders
        bundle_ready.wait()
        if bundle_info["error"] or abort_event.is_set():
            return
        bhash = bundle_info["hash"]
        worker_inst = _open_tracked_worker()
        try:
            while True:
                item = work_q.get()
                if item is None:
                    work_q.task_done()
                    break
                if abort_event.is_set():
                    work_q.task_done()
                    continue
                sid = item["shotId"]
                dur_f = item["durationInFrames"]
                props_file = Path(item["propsFile"])
                props_hash = item["propsHash"]

                t_start_rel = since_t0()
                with milestones_lock:
                    if milestones["tFirstShotRenderStartS"] is None:
                        milestones["tFirstShotRenderStartS"] = t_start_rel

                sig = hashlib.sha256(f"{bhash}|{args.shot_composition}|{props_hash}|{args.video_bitrate}".encode()).hexdigest()[:20]

                def _cli_cmd(tmp_mp4: Path, _props: Path = props_file) -> list[str]:
                    return [
                        *remotion_cmd, "render", str(bundle_dir), args.shot_composition, str(tmp_mp4),
                        f"--props={_props}", "--muted", f"--concurrency={args.concurrency_per_worker}",
                        f"--video-bitrate={args.video_bitrate}", "--log=error",
                    ]

                try:
                    res, worker_inst = _render_shot_with_retry(
                        sid=sid,
                        dur_f=dur_f,
                        sig=sig,
                        shots_cache_dir=shots_mp4_dir,
                        force_all=ctx["force_all"],
                        force_set=ctx["force_set"],
                        ffprobe_bin=ffprobe_bin,
                        retries=args.retries,
                        worker_inst=worker_inst,
                        worker_payload_base={
                            "type": "render",
                            "id": sid,
                            "composition": args.shot_composition,
                            "propsFile": str(props_file),
                            "concurrency": args.concurrency_per_worker,
                            "videoBitrate": args.video_bitrate,
                        },
                        cli_cmd_builder=_cli_cmd,
                        project_dir=project_dir,
                        env=env,
                        expected_fps=fps,
                        worker_factory=_open_tracked_worker,
                        on_worker_closed=_unregister_worker,
                        abort_event=abort_event,
                    )
                    res.update({"worker": worker_id, "startAtS": t_start_rel, "endAtS": since_t0()})
                    with results_lock:
                        render_results[sid] = res
                        completed_renders += 1
                        cur_done = completed_renders
                    elapsed_s = since_t0()
                    if res["cached"]:
                        print(f"[video_pipeline:concurrent] [{cur_done}/{total_shots}] {sid} (cached) | t={elapsed_s:.1f}s", flush=True)
                    else:
                        eta_s = (elapsed_s / cur_done) * (total_shots - cur_done) if cur_done > 0 else 0.0
                        print(
                            f"[video_pipeline:concurrent] [{cur_done}/{total_shots}] {sid} ({res['effectiveFps']} fps, w{worker_id}) | "
                            f"t={elapsed_s:.1f}s | ETA={eta_s:.1f}s",
                            flush=True,
                        )
                except Exception as exc:
                    with results_lock:
                        render_errors.append(f"{sid}: {exc}")
                    abort_event.set()
                finally:
                    work_q.task_done()
        finally:
            if worker_inst is not None:
                should_close = False
                with workers_lock:
                    if worker_inst in active_workers:
                        active_workers.discard(worker_inst)
                        should_close = True
                if should_close:
                    _safe_close_worker(worker_inst)

    num_workers = max(1, min(args.workers, len(shots_in)))
    consumers = [threading.Thread(target=_consumer, args=(wid,), daemon=True) for wid in range(num_workers)]
    for t in consumers:
        t.start()

    lead_zeros = np.zeros(int(round(args.lead_in * vm.SR)), dtype=np.float32)
    gap_zeros = np.zeros(int(round(args.inter_gap * vm.SR)), dtype=np.float32)
    key_pre_zeros = np.zeros(int(round(vm.KEY_EMPHASIS_PRE_PAUSE_SEC * vm.SR)), dtype=np.float32)
    reserved_keys = {
        "id", "index", "chapterId", "title", "segments", "visualBeats",
        "audioFile", "startFrame", "durationInFrames", "durationSec", "beatFrames",
    }

    async def _producer() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        # Avoid remotion bundle copyDir ENOENT race on transient .tmp.wav files when audio_dir is inside project_dir/public
        try:
            if not args.skip_bundle and seg_dir.resolve().is_relative_to((project_dir / "public").resolve()):
                await asyncio.to_thread(bundle_ready.wait)
                if bundle_info["error"] or abort_event.is_set():
                    raise RuntimeError(f"Aborted audio producer early: {_first_abort_reason()}")
        except OSError:
            pass
        sem = asyncio.Semaphore(max(1, args.tts_concurrency))
        provider_cache: dict[str, vm.TTSProvider] = {}
        shots_out: list[dict[str, Any]] = []
        all_rms: list[float] = []
        all_norm_rms: list[float] = []
        all_swings: list[float] = []
        all_peaks: list[float] = []
        audio_violations: list[dict[str, Any]] = []
        newly_synth = 0
        global_frame_cursor = 0
        dsp_accum_ms = 0.0

        def _get_provider(name: str) -> vm.TTSProvider:
            if name not in provider_cache:
                provider_cache[name] = vm.create_tts_provider(name)
            return provider_cache[name]

        def _master_seg(spec: dict[str, Any], pre_decoded: np.ndarray | None) -> tuple[np.ndarray, dict[str, float]]:
            raw_s = pre_decoded if pre_decoded is not None else vm.decode_mono_f32(spec["rawPath"])
            lev_s = vm.level_and_trim_samples(
                raw_s,
                args.target_rms + float(spec.get("targetRmsOffsetDb") or 0.0),
                args.peak_ceiling,
            )
            vm.write_pcm16_wav(spec["wavPath"], lev_s)
            return lev_s, vm.compute_clip_metrics(lev_s)

        with concurrent.futures.ThreadPoolExecutor(max_workers=vm.DEFAULT_WORKERS) as dsp_pool:
            for s_idx, (sid, shot) in enumerate(zip(validated_ids, shots_in)):
                if abort_event.is_set():
                    raise RuntimeError(f"Aborted audio producer early: {_first_abort_reason()}")
                shot_voice = str(shot.get("voice", ctx["voice"]))
                shot_rate = str(shot.get("rate", ctx["rate"]))
                shot_provider = _get_provider(str(shot.get("ttsProvider") or ctx["default_provider_name"]))
                visual_beats_arr = shot.get("visualBeats") or []
                segs_raw = shot.get("segments") or []

                seg_specs = []
                synth_coros = []
                for idx, item in enumerate(segs_raw):
                    if isinstance(item, str):
                        disp_txt, tts_override = item, None
                        vbeat = visual_beats_arr[idx] if idx < len(visual_beats_arr) else ""
                        seg_focus = None
                    else:
                        disp_txt = str(item["text"])
                        tts_override = item.get("ttsText")
                        vbeat = str(item.get("visualBeat", visual_beats_arr[idx] if idx < len(visual_beats_arr) else ""))
                        seg_focus = item.get("focus")
                    tts_txt = str(tts_override) if tts_override else vm.normalize_for_tts(disp_txt, ctx["rules"])
                    prosody = vm.resolve_segment_prosody(item, shot_rate)
                    raw_p = pc.safe_child_path(seg_dir, f"{sid}_seg{idx:02d}_raw.mp3")
                    meta_p = pc.safe_child_path(seg_dir, f"{sid}_seg{idx:02d}_raw.meta")
                    wav_p = pc.safe_child_path(seg_dir, f"{sid}_seg{idx:02d}.wav")
                    seg_specs.append({
                        "index": idx, "text": disp_txt, "ttsText": tts_txt,
                        "visualBeat": vbeat,
                        "focus": seg_focus,
                        "emphasis": prosody["emphasis"],
                        "targetRmsOffsetDb": prosody["targetRmsOffsetDb"],
                        "pauseAfterSec": prosody["pauseAfterSec"],
                        "rate": prosody["rate"],
                        "rawPath": raw_p, "wavPath": wav_p,
                    })
                    synth_coros.append(
                        vm.ensure_raw_tts_with_pcm(
                            sem=sem, voice=shot_voice, rate=prosody["rate"],
                            tts_text=tts_txt, out_raw=raw_p, meta_path=meta_p,
                            min_interval_sec=args.min_interval, provider=shot_provider,
                        )
                    )

                synth_res = await asyncio.gather(*synth_coros)
                newly_synth += sum(1 for newly, _ in synth_res if newly)
                if abort_event.is_set():
                    raise RuntimeError(f"Aborted audio producer early: {_first_abort_reason()}")

                t_d0 = time.perf_counter()
                loop = asyncio.get_running_loop()
                dsp_results = await asyncio.gather(*[
                    loop.run_in_executor(dsp_pool, _master_seg, sp, pcm)
                    for sp, (_, pcm) in zip(seg_specs, synth_res)
                ])

                chunks: list[np.ndarray] = [lead_zeros]
                cursor_samples = lead_zeros.size
                segs_meta = []
                for spec, (lev_s, m) in zip(seg_specs, dsp_results):
                    offset_db = float(spec.get("targetRmsOffsetDb") or 0.0)
                    all_rms.append(m["activeRmsDb"])
                    if m["activeRmsDb"] > -90.0:
                        all_norm_rms.append(m["activeRmsDb"] - offset_db)
                    all_swings.append(m["halfSwingDb"])
                    all_peaks.append(m["peakDb"])

                    _, v_list = vm.check_segment_gates(
                        scope=f"{sid}#seg{spec['index']:02d}",
                        metrics=m,
                        tts_text=spec["ttsText"],
                        max_half_swing=args.max_half_swing,
                    )
                    audio_violations.extend(v_list)

                    if spec["emphasis"] == "key" and spec["index"] > 0 and key_pre_zeros.size > 0:
                        chunks.append(key_pre_zeros)
                        cursor_samples += key_pre_zeros.size

                    start_sec = cursor_samples / vm.SR
                    chunks.append(lev_s)
                    cursor_samples += lev_s.size
                    end_sec = cursor_samples / vm.SR
                    start_f = round(start_sec * fps)
                    end_f = max(start_f + 1, round(end_sec * fps))
                    seg_entry: dict[str, Any] = {
                        "index": spec["index"], "startSec": round(start_sec, 3), "endSec": round(end_sec, 3),
                        "durationSec": round(end_sec - start_sec, 3), "startFrame": start_f, "endFrame": end_f,
                        "text": spec["text"], "ttsText": spec["ttsText"], "visualBeat": spec["visualBeat"],
                        "targetRmsOffsetDb": offset_db,
                        "activeRmsDb": m["activeRmsDb"], "peakDb": m["peakDb"], "halfSwingDb": m["halfSwingDb"],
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
                            custom_gap = np.zeros(int(round(spec["pauseAfterSec"] * vm.SR)), dtype=np.float32)
                            if custom_gap.size > 0:
                                chunks.append(custom_gap)
                                cursor_samples += custom_gap.size
                        else:
                            chunks.append(gap_zeros)
                            cursor_samples += gap_zeros.size

                is_chapter_end = (
                    s_idx < len(shots_in) - 1
                    and str(shots_in[s_idx + 1].get("chapterId", "ch1")) != str(shot.get("chapterId", "ch1"))
                )
                extra_ch_pad = args.chapter_gap if is_chapter_end else 0.0
                min_tail_samples = int(round((args.tail_pad + extra_ch_pad) * vm.SR))
                if min_tail_samples > 0:
                    chunks.append(np.zeros(min_tail_samples, dtype=np.float32))
                shot_samples, dur_frames = vm.align_shot_audio_to_frames(np.concatenate(chunks), fps=fps, sr=vm.SR)
                vm.write_pcm16_wav(pc.safe_child_path(shot_wav_dir, f"{sid}.wav"), shot_samples)
                dsp_accum_ms += (time.perf_counter() - t_d0) * 1000.0

                extra_fields = {k: v for k, v in shot.items() if k not in reserved_keys}
                shot_obj = {
                    "id": sid, "index": int(shot.get("index", s_idx + 1)),
                    "chapterId": str(shot.get("chapterId", "ch1")), "title": str(shot.get("title", sid)),
                    "audioFile": f"audio/shots/{sid}.wav", "startFrame": global_frame_cursor,
                    "durationInFrames": dur_frames, "durationSec": round(dur_frames / fps, 3),
                    "beatFrames": [sm["startFrame"] for sm in segs_meta], "segments": segs_meta, **extra_fields,
                }
                shots_out.append(shot_obj)
                global_frame_cursor += dur_frames

                props_payload = {
                    "shot": {**shot_obj, "startFrame": 0},
                    "chapter": chapter_map[shot_obj["chapterId"]],
                    "streamContext": {
                        "fps": fps, "totalShots": len(shots_in), "theme": ctx["theme_name"],
                        **({"style": ctx["style_cfg"]} if ctx["style_cfg"] else {}),
                        **({"styleDimensions": ctx["style_dims"]} if ctx["style_dims"] else {}),
                        "chaptersMeta": chapters_meta, "shotPosInChapter": shot_pos_in_chapter[s_idx],
                    },
                    "width": width, "height": height,
                }
                props_str = json.dumps(props_payload, ensure_ascii=False, sort_keys=True)
                props_file = pc.safe_child_path(props_dir, f"{sid}_props.json")
                pc.atomic_write_text(props_file, props_str)
                props_hash = hashlib.sha256(props_str.encode("utf-8")).hexdigest()[:20]

                with milestones_lock:
                    if milestones["tFirstShotAudioReadyS"] is None:
                        milestones["tFirstShotAudioReadyS"] = since_t0()

                work_q.put({"shotId": sid, "durationInFrames": dur_frames, "propsFile": str(props_file), "propsHash": props_hash})

        with milestones_lock:
            milestones["tAllAudioDoneS"] = since_t0()

        spread_db = round(max(all_norm_rms) - min(all_norm_rms), 2) if all_norm_rms else 0.0
        if spread_db > args.max_rms_spread:
            audio_violations.append({"scope": "global", "issue": "excessive_cross_segment_rms_spread", "detail": f"{spread_db}dB > {args.max_rms_spread}dB"})

        return shots_out, {
            "totalFrames": global_frame_cursor, "totalDurationSec": round(global_frame_cursor / fps, 2),
            "segmentCount": len(all_rms), "newlySynthesized": newly_synth, "cachedReused": len(all_rms) - newly_synth,
            "rmsSpreadDb": spread_db,
            "maxHalfSwingDb": round(max(all_swings, default=0.0), 2),
            "maxPeakDb": round(max(all_peaks, default=-99.0), 2),
            "dspAccumMs": round(dsp_accum_ms, 1), "audioViolations": audio_violations,
        }

    consumers_joined = False
    try:
        shots_out, audio_meta = asyncio.run(_producer())
        for _ in range(num_workers):
            work_q.put(None)
        bundler.join()
        for t in consumers:
            t.join()
        consumers_joined = True
    except BaseException:
        abort_event.set()
        bundle_ready.set()
        raise
    finally:
        if not consumers_joined:
            abort_event.set()
            bundle_ready.set()
            for _ in range(num_workers):
                work_q.put(None)
            _force_close_all_active_workers()
            bundler.join(timeout=15)
            for t in consumers:
                t.join(timeout=15)
        _force_close_all_active_workers()

    if bundle_info["error"]:
        raise RuntimeError(f"Webpack bundle failed: {bundle_info['error']}")
    with results_lock:
        errors_snapshot = list(render_errors)
    if errors_snapshot:
        raise RuntimeError(f"One or more shots failed to render: {errors_snapshot}")
    milestones["tAllRenderDoneS"] = since_t0()

    return {
        "shots_out": shots_out,
        "audio_meta": audio_meta,
        "render_results": render_results,
        "milestones": milestones,
        "bundle_info": bundle_info,
        "num_workers": num_workers,
    }


def _finalize_concurrent_outputs(
    ctx: dict[str, Any],
    args: argparse.Namespace,
    run_state: dict[str, Any],
    since_t0: Callable[[], float],
) -> None:
    """Assemble master WAV, emit SRT/chapters, mux MP4, write timeline.json and report."""
    shots_out: list[dict[str, Any]] = run_state["shots_out"]
    audio_meta: dict[str, Any] = run_state["audio_meta"]
    render_results: dict[str, dict[str, Any]] = run_state["render_results"]
    milestones: dict[str, Any] = run_state["milestones"]
    bundle_info: dict[str, Any] = run_state["bundle_info"]
    num_workers: int = run_state["num_workers"]

    cache_dir: Path = ctx["cache_dir"]
    out_mp4: Path = ctx["out_mp4"]
    fps: int = ctx["fps"]

    bgm_p = Path(args.bgm).resolve() if args.bgm else None
    target_lufs = None if args.target_lufs >= 0 else args.target_lufs
    effective_chapter_sfx = resolve_chapter_sfx(args.chapter_sfx, ctx["style_dims"])
    master_wav = cache_dir / "master_audio.wav"
    master_info = vm.assemble_master_wav(
        shots_out, ctx["audio_dir"], master_wav, audio_meta["totalFrames"], fps,
        bgm_path=bgm_p, bgm_duck_db=args.bgm_db, bgm_idle_db=args.bgm_idle_db,
        chapter_sfx=effective_chapter_sfx, target_lufs=target_lufs,
    )
    master_wav_ms = master_info["elapsedMs"]

    ordered_results = [render_results[s["id"]] for s in shots_out]
    deliverables = emit_srt_and_chapters(shots_out, ctx["chapters_meta"], fps, out_mp4, cache_dir / "chapters.ffmeta")
    mv = mux_and_verify(
        ctx["ffmpeg_bin"], ctx["ffprobe_bin"], [r["mp4"] for r in ordered_results], master_wav,
        cache_dir / "concat_video.txt", out_mp4, args.audio_bitrate, audio_meta["totalFrames"],
        ctx["width"], ctx["height"], ffmeta_path=Path(deliverables["ffmeta"]),
    )
    milestones["tMuxDoneS"] = since_t0()

    violations = list(audio_meta["audioViolations"]) + mv["violations"]
    if args.timeline_out:
        tl_obj = _build_timeline_output(
            board=ctx["board"],
            fps=fps,
            width=ctx["width"],
            height=ctx["height"],
            theme_name=ctx["theme_name"],
            style_cfg=ctx["style_cfg"],
            style_profile=ctx["style_profile"],
            style_dims=ctx["style_dims"],
            chapters_meta=ctx["chapters_meta"],
            audio_meta=audio_meta,
            shots_out=shots_out,
        )
        pc.atomic_write_json(Path(args.timeline_out), tl_obj)

    total_wall_s = since_t0()
    report = {
        "mode": "concurrent",
        "passed": len(violations) == 0,
        "violations": violations,
        "output": str(out_mp4),
        "deliverables": {"mp4": str(out_mp4), "srt": deliverables["srt"], "chaptersTxt": deliverables["chaptersTxt"]},
        "sizeMB": mv["sizeMB"],
        "totalFrames": audio_meta["totalFrames"],
        "actualFrames": mv["actualFrames"],
        "videoDurationSec": mv["videoDurationSec"],
        "audioDurationSec": mv["audioDurationSec"],
        "avDriftMs": mv["avDriftMs"],
        "audioSummary": {k: v for k, v in audio_meta.items() if k != "audioViolations"},
        "workers": num_workers,
        "concurrencyPerWorker": args.concurrency_per_worker,
        "milestonesSec": milestones,
        "timingsSec": {
            "bundle": round((bundle_info["elapsedMs"] or 0.0) / 1000.0, 2),
            "audioProducerTotal": milestones["tAllAudioDoneS"],
            "gpuRenderSpan": round((milestones["tAllRenderDoneS"] or 0.0) - (milestones["tFirstShotRenderStartS"] or 0.0), 2),
            "masterWavConcat": round(master_wav_ms / 1000.0, 2),
            "ffmpegMux": round(mv["muxMs"] / 1000.0, 2),
            "ffprobeGate": round(mv["verifyMs"] / 1000.0, 3),
            "totalWall": total_wall_s,
        },
        "effectiveEndToEndFps": round(audio_meta["totalFrames"] / max(0.001, total_wall_s), 1),
        "renderResults": ordered_results,
    }
    vm.write_json_output(report, ctx["report_path"])
    print(
        f"[video_pipeline:concurrent] total={total_wall_s:.2f}s | bundle@{milestones['tBundleDoneS']}s | "
        f"shot1_audio@{milestones['tFirstShotAudioReadyS']}s | shot1_gpu@{milestones['tFirstShotRenderStartS']}s | "
        f"all_audio@{milestones['tAllAudioDoneS']}s | all_gpu@{milestones['tAllRenderDoneS']}s | "
        f"frames={mv['actualFrames']}/{audio_meta['totalFrames']} | A/V drift={mv['avDriftMs']}ms | passed={report['passed']}"
    )
    if violations:
        sys.exit(1)


def cmd_concurrent(args: argparse.Namespace) -> None:
    """True Concurrent Producer-Consumer Pipeline: Bundle + Audio Producer + 6x GPU Render Pool."""
    t0_wall = time.perf_counter()

    def since_t0() -> float:
        return round(time.perf_counter() - t0_wall, 3)

    ctx = _prepare_concurrent_context(args)
    run_state = _run_concurrent_pipeline(ctx, args, since_t0)
    _finalize_concurrent_outputs(ctx, args, run_state, since_t0)


def _build_common_render_parser(default_workers: int, default_per_c: int) -> argparse.ArgumentParser:
    """Shared CLI options inherited by both `concurrent` and `render-shots` subcommands."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--project-dir", default=".", help="Remotion project directory")
    common.add_argument("--entry", default="src/index.ts", help="Remotion entry file")
    common.add_argument("--audio-dir", default="public/audio", help="Audio directory")
    common.add_argument("--output", required=True, help="Final output MP4 path")
    common.add_argument("--report", required=True, help="Output JSON profiling & integrity report path")
    common.add_argument("--workers", type=int, default=default_workers, help=f"Parallel GPU render workers (default: {default_workers})")
    common.add_argument("--concurrency-per-worker", type=int, default=default_per_c, help=f"Remotion --concurrency per worker (default: {default_per_c})")
    common.add_argument("--target-lufs", type=float, default=-14.0, help="Final EBU R128 integrated loudness in LUFS (0 to disable; default: -14.0)")
    common.add_argument("--bgm", default=None, help="Optional background music audio file mixed in-process with sidechain ducking")
    common.add_argument("--bgm-db", type=float, default=-28.0, help="BGM volume under active speech in dB (default: -28)")
    common.add_argument("--bgm-idle-db", type=float, default=-18.0, help="BGM volume during chapter pauses/intros in dB (default: -18)")
    common.add_argument("--chapter-sfx", default=None, help="Optional chapter boundary SFX: 'chime' (built-in) or path to audio file")
    common.add_argument("--video-bitrate", default="6M", help="Video bitrate for hardware encoder")
    common.add_argument("--audio-bitrate", default="192k", help="Final AAC audio bitrate")
    common.add_argument("--retries", type=int, default=2, help="Per-shot render retry count")
    common.add_argument("--force-shots", default="", help="Comma-separated shot IDs to force re-render (or 'all')")
    common.add_argument("--skip-bundle", action="store_true", help="Reuse existing bundle in cache-dir/bundle")
    common.add_argument("--recycle-browser-every", type=int, default=12, help="Recycle persistent Chromium worker every N shots")
    common.add_argument("--no-persistent-browser", action="store_true", help="Disable persistent @remotion/renderer worker pool")
    return common


def build_parser() -> argparse.ArgumentParser:
    default_workers, default_per_c = detect_default_pool()
    common = _build_common_render_parser(default_workers, default_per_c)
    parser = argparse.ArgumentParser(description="Unified Remotion GPU Video & Concurrent Course Production CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    # --- concurrent ---
    p_c = sub.add_parser(
        "concurrent",
        parents=[common],
        help="True concurrent pipeline: Bundle + Audio Producer + 6x GPU Render Pool",
    )
    p_c.add_argument("--shot-composition", default="ShotRenderer", help="Single-shot Remotion composition ID")
    p_c.add_argument("--manifest", default="src/data/storyboard.json", help="Storyboard manifest JSON")
    p_c.add_argument("--pronunciation-dict", default=None, help="Optional extra JSON pronunciation dictionary")
    p_c.add_argument("--cache-dir", default="out/.stream_cache", help="Persistent per-shot cache directory")
    p_c.add_argument("--timeline-out", default=None, help="Optional timeline.json output path")
    p_c.add_argument("--tts-provider", default=None, choices=["edge", "openai", "azure"], help="TTS provider (default: manifest ttsProvider or 'edge')")
    p_c.add_argument("--tts-concurrency", type=int, default=4, help="Max concurrent TTS calls")
    p_c.add_argument("--min-interval", type=float, default=0.5, help="Cross-process min seconds between TTS calls")
    p_c.add_argument("--target-rms", type=float, default=-18.5, help="Target gated active speech RMS (dBFS)")
    p_c.add_argument("--peak-ceiling", type=float, default=-2.0, help="Lookahead soft limiter ceiling (dBFS)")
    p_c.add_argument("--max-rms-spread", type=float, default=0.8, help="Max allowed cross-segment RMS spread (dB)")
    p_c.add_argument("--max-half-swing", type=float, default=4.0, help="Max allowed intra-sentence swing (dB)")
    p_c.add_argument("--lead-in", type=float, default=0.25, help="Leading silence per shot (s)")
    p_c.add_argument("--inter-gap", type=float, default=0.35, help="Silence gap between segments (s)")
    p_c.add_argument("--tail-pad", type=float, default=0.65, help="Trailing settle silence per shot (s)")
    p_c.add_argument("--chapter-gap", type=float, default=0.8, help="Extra breathing silence at chapter boundaries (s)")

    # --- render-shots ---
    p_r = sub.add_parser(
        "render-shots",
        parents=[common],
        help="Video-only shot-level parallel GPU renderer & zero-drift muxer",
    )
    p_r.add_argument("--composition", required=True, help="Remotion composition ID")
    p_r.add_argument("--timeline", default="src/data/timeline.json", help="Timeline JSON path")
    p_r.add_argument("--master-wav", default=None, help="Optional pre-built continuous master WAV path")
    p_r.add_argument("--cache-dir", default="out/.render_cache", help="Persistent per-shot cache directory")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "concurrent":
            cmd_concurrent(args)
        elif args.command == "render-shots":
            cmd_render_shots(args)
        else:
            sys.exit(1)
    except Exception as exc:
        print(f"[tech-video-production] ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        if os.environ.get("DEBUG") == "1":
            traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
