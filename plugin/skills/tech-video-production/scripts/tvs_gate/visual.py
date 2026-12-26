"""Stage 3 (visual) gate validator & parallel keyframe still capture."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from .common import (
    _import_render_worker_client,
    count_spoken_units,
    pc,
    write_report,
)

_OFFLINE_VIOLATION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"https?://(?:fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com)[^\s'\"`)]*",
            re.IGNORECASE,
        ),
        "external CDN font/stylesheet URL",
    ),
    (
        re.compile(r"katex(?:\.min)?\.css", re.IGNORECASE),
        "remote KaTeX stylesheet reference",
    ),
    (
        re.compile(r"""(?:import\s+['"]katex|from\s+['"]katex)""", re.IGNORECASE),
        "KaTeX runtime import (use native MathML instead)",
    ),
]


def _strip_js_comments(raw_src: str) -> str:
    stripped = re.sub(r"/\*[\s\S]*?\*/", "", raw_src)
    return re.sub(r"(?<!:)//.*", "", stripped)


def _check_remotion_project_config(
    proj: Path,
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]],
) -> None:
    cfg_path = proj / "remotion.config.ts"
    if not cfg_path.is_file():
        errors.append({"scope": "remotion.config.ts", "issue": "missing_gpu_config", "detail": "Missing remotion.config.ts in project root"})
    else:
        cfg_txt = cfg_path.read_text("utf-8")
        if "setChromiumOpenGlRenderer" not in cfg_txt:
            warnings.append({"scope": "remotion.config.ts", "issue": "missing_angle_gl", "detail": "setChromiumOpenGlRenderer('angle') not found"})
        if "setHardwareAcceleration" not in cfg_txt:
            warnings.append({"scope": "remotion.config.ts", "issue": "missing_hwaccel", "detail": "setHardwareAcceleration(...) not found"})

    root_tsx = proj / "src" / "Root.tsx"
    if not root_tsx.is_file() or "ShotRenderer" not in root_tsx.read_text("utf-8"):
        warnings.append({"scope": "src/Root.tsx", "issue": "missing_shot_renderer", "detail": "Composition 'ShotRenderer' not found (required for concurrent mode)"})


def _check_offline_assets(
    proj: Path,
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]] | None = None,
) -> None:
    """Reject runtime external CDN font/stylesheet URLs and remote KaTeX dependencies in src/."""
    src_dir = proj / "src"
    if not src_dir.is_dir():
        return
    for ext in ("*.ts", "*.tsx", "*.css", "*.html"):
        for fpath in sorted(src_dir.rglob(ext)):
            if not fpath.is_file():
                continue
            rel = str(fpath.relative_to(proj))
            try:
                content = _strip_js_comments(fpath.read_text("utf-8"))
            except (UnicodeDecodeError, OSError) as exc:
                if warnings is not None:
                    warnings.append({
                        "scope": rel,
                        "issue": "unreadable_source_file",
                        "detail": f"Skipped offline asset scan ({type(exc).__name__}): {exc}",
                    })
                continue
            for pat, desc in _OFFLINE_VIOLATION_PATTERNS:
                m = pat.search(content)
                if m:
                    errors.append({
                        "scope": rel,
                        "issue": "offline_asset_violation",
                        "detail": f"Detected {desc}: {m.group(0)}",
                    })
                    break


def _check_custom_shot_registry(
    proj: Path,
    storyboard_arg: str | None,
    errors: list[dict[str, str]],
) -> dict[str, Any] | None:
    if not storyboard_arg:
        return None
    sb_path = (proj / storyboard_arg) if not Path(storyboard_arg).is_absolute() else Path(storyboard_arg)
    if not sb_path.is_file():
        errors.append({"scope": "storyboard", "issue": "missing_storyboard", "detail": f"Storyboard not found: {sb_path}"})
        return None

    storyboard_data = json.loads(sb_path.read_text("utf-8"))
    reg_sources = ""
    for cand in (proj / "src" / "scenes" / "custom" / "index.ts", proj / "src" / "MainVideo.tsx", proj / "src" / "Root.tsx"):
        if cand.is_file():
            reg_sources += "\n" + _strip_js_comments(cand.read_text("utf-8"))

    for s_idx, shot in enumerate(storyboard_data.get("shots", [])):
        try:
            sid = pc.validate_shot_id(shot.get("id"))
        except ValueError as exc:
            errors.append({"scope": str(shot.get("id") or f"shot[{s_idx}]"), "issue": "invalid_shot_id", "detail": str(exc)})
            continue
        if shot.get("template") == "custom":
            esc = re.escape(sid)
            pat = rf"""(?:['"]{esc}['"]\s*:|case\s+['"]{esc}['"]\s*:|\[\s*['"]{esc}['"]\s*\])"""
            if not re.search(pat, reg_sources):
                errors.append({
                    "scope": f"custom:{sid}",
                    "issue": "unregistered_custom_shot",
                    "detail": f"Shot '{sid}' declares template='custom' but is not actively registered in CUSTOM_SHOT_COMPONENTS / MainVideo.tsx",
                })
    return storyboard_data


def _resolve_local_bin(base_dir: Path, name: str) -> Path | None:
    names = (f"{name}.cmd", f"{name}.exe", name) if sys.platform == "win32" else (name,)
    for cand_name in names:
        cand = base_dir / cand_name
        if cand.is_file():
            return cand
    return None


def _run_tsc_typecheck(
    proj: Path,
    env: dict[str, str],
    errors: list[dict[str, str]],
) -> list[str] | None:
    """Run `tsc --noEmit` and return discovered remotion CLI command."""
    bin_dir = proj / "node_modules" / ".bin"
    local_tsc = _resolve_local_bin(bin_dir, "tsc")
    local_remotion = _resolve_local_bin(bin_dir, "remotion")
    local_npx = _resolve_local_bin(proj / "bin", "npx")
    if local_npx is not None:
        npx_bin: str | None = str(local_npx)
    elif sys.platform == "win32":
        npx_bin = shutil.which("npx.cmd") or shutil.which("npx.exe") or shutil.which("npx")
    else:
        npx_bin = shutil.which("npx")
    tsc_cmd = [str(local_tsc), "--noEmit"] if local_tsc is not None else ([npx_bin, "tsc", "--noEmit"] if npx_bin else None)
    remotion_cmd = [str(local_remotion)] if local_remotion is not None else ([npx_bin, "remotion"] if npx_bin else None)

    if not tsc_cmd:
        errors.append({"scope": "env", "issue": "tsc_not_found", "detail": "Neither node_modules/.bin/tsc nor npx found"})
    else:
        try:
            tsc_proc = subprocess.run(tsc_cmd, cwd=str(proj), env=env, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            errors.append({"scope": "typecheck", "issue": "tsc_timeout", "detail": "tsc --noEmit timed out after 120s"})
        else:
            if tsc_proc.returncode != 0:
                errors.append({
                    "scope": "typecheck",
                    "issue": "tsc_failed",
                    "detail": (tsc_proc.stdout + "\n" + tsc_proc.stderr).strip()[-1000:],
                })
    return remotion_cmd


def _capture_still_jobs(
    jobs: list[tuple[str, str, Path | None, int, Path]],
    bundle_dir: Path,
    proj: Path,
    env: dict[str, str],
    remotion_cmd: list[str],
    stills_captured: list[str],
    errors: list[dict[str, str]],
    *,
    rwc_loader: Callable[[], Any | None] | None = None,
) -> None:
    """Capture still frames via pure-stdlib PersistentRenderWorker with CLI fallback."""
    if not jobs:
        return

    def _capture_cli(job: tuple[str, str, Path | None, int, Path]) -> tuple[str, str | None]:
        tag, comp_id, pf, frame_no, out_png = job
        cmd = [*remotion_cmd, "still", str(bundle_dir), comp_id, str(out_png)]
        if pf is not None:
            cmd.append(f"--props={pf}")
        cmd.extend([f"--frame={frame_no}", "--log=error"])
        try:
            proc = subprocess.run(cmd, cwd=str(proj), env=env, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            return tag, "remotion still timed out after 120s"
        if proc.returncode != 0 or not out_png.is_file():
            return tag, (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip()[-300:]
        return str(out_png), None

    fallback_jobs: list[tuple[str, str, Path | None, int, Path]] = []
    loader = rwc_loader if rwc_loader is not None else _import_render_worker_client
    rwc = loader()
    node_bin = rwc.can_use_persistent_worker(proj, [proj / "bin"]) if rwc is not None else None
    if rwc is not None and node_bin:
        worker_inst = None
        try:
            worker_inst = rwc.PersistentRenderWorker(node_bin, proj, bundle_dir, env)
            for idx_j, job in enumerate(jobs):
                tag, comp_id, pf, frame_no, out_png = job
                payload: dict[str, Any] = {
                    "type": "still",
                    "id": tag,
                    "composition": comp_id,
                    "output": str(out_png),
                    "frame": frame_no,
                }
                if pf is not None:
                    payload["propsFile"] = str(pf)
                try:
                    resp = worker_inst.run_job(payload)
                    if resp.get("ok") and out_png.is_file():
                        stills_captured.append(str(out_png))
                    else:
                        print(
                            f"[WARN] PersistentRenderWorker still failed for {tag}: {resp.get('error')}; falling back to remotion still CLI",
                            file=sys.stderr,
                        )
                        fallback_jobs.append(job)
                except Exception as exc:
                    print(
                        f"[WARN] PersistentRenderWorker crashed on {tag}: {exc}; falling back to remotion still CLI",
                        file=sys.stderr,
                    )
                    fallback_jobs.extend(jobs[idx_j:])
                    break
        except Exception as exc:
            print(
                f"[WARN] PersistentRenderWorker unavailable ({exc}); falling back to remotion still CLI",
                file=sys.stderr,
            )
            fallback_jobs = list(jobs)
        finally:
            if worker_inst is not None:
                worker_inst.close()
    else:
        fallback_jobs = list(jobs)

    if fallback_jobs:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(fallback_jobs)))) as pool:
            for res, err in pool.map(_capture_cli, fallback_jobs):
                if err:
                    errors.append({"scope": f"still:{res}", "issue": "still_capture_failed", "detail": err})
                else:
                    stills_captured.append(res)


def _build_lookdev_still_jobs(
    storyboard_data: dict[str, Any],
    sample_step: int,
    tmp_root: Path,
    stills_dir: Path,
    errors: list[dict[str, str]],
) -> list[tuple[str, str, Path | None, int, Path]]:
    """Build ShotRenderer mock-props still jobs directly from storyboard.json."""
    raw_fps = storyboard_data.get("fps", 30)
    try:
        fps = int(raw_fps)
    except (TypeError, ValueError):
        fps = 0
    if fps <= 0:
        errors.append({
            "scope": "storyboard",
            "issue": "invalid_fps",
            "detail": f"storyboard fps must be a positive integer, got {raw_fps!r}",
        })
        return []

    width = int(storyboard_data.get("width", 1920))
    height = int(storyboard_data.get("height", 1080))
    theme_name = str(storyboard_data.get("theme", "dark-tech"))
    style_cfg = storyboard_data.get("style") if isinstance(storyboard_data.get("style"), dict) else None
    style_dims = storyboard_data.get("styleDimensions") if isinstance(storyboard_data.get("styleDimensions"), dict) else None
    shots = storyboard_data.get("shots", [])

    raw_chapters = storyboard_data.get("chapters")
    chapters_in = raw_chapters if isinstance(raw_chapters, list) and raw_chapters else [{"id": "ch1", "index": 1, "title": "Main", "color": "#3B82F6"}]
    chapters_meta: list[dict[str, Any]] = []
    for c_idx, c in enumerate(chapters_in):
        if not isinstance(c, dict):
            continue
        cid_val = str(c.get("id") or f"ch{c_idx + 1}")
        try:
            idx_val = int(c.get("index", c_idx + 1))
        except (TypeError, ValueError):
            idx_val = c_idx + 1
        chapters_meta.append({
            "id": cid_val,
            "index": idx_val,
            "title": str(c.get("title") or f"Chapter {idx_val}"),
            "color": str(c.get("color") or "#3B82F6"),
            "shotCount": sum(1 for s in shots if isinstance(s, dict) and str(s.get("chapterId") or "ch1") == cid_val),
        })
    if not chapters_meta:
        chapters_meta = [{"id": "ch1", "index": 1, "title": "Main", "color": "#3B82F6", "shotCount": len(shots)}]

    ch_map = {c["id"]: c for c in chapters_meta}
    ch_seen: dict[str, int] = {}
    shot_pos: dict[str, int] = {}
    for s in shots:
        if not isinstance(s, dict):
            continue
        cid = str(s.get("chapterId") or chapters_meta[0]["id"])
        s_key = str(s.get("id") or "")
        shot_pos[s_key] = ch_seen.get(cid, 0)
        ch_seen[cid] = shot_pos[s_key] + 1

    seen_tpls: set[str] = set()
    selected: list[dict[str, Any]] = []
    for i, s in enumerate(shots):
        if not isinstance(s, dict):
            continue
        tpl = str(s.get("template") or "custom")
        if tpl == "custom" or tpl not in seen_tpls or i % sample_step == 0:
            seen_tpls.add(tpl)
            selected.append(s)

    props_tmp_dir = tmp_root / "_mock_props"
    props_tmp_dir.mkdir(parents=True, exist_ok=True)
    still_jobs: list[tuple[str, str, Path | None, int, Path]] = []

    for shot in selected:
        try:
            sid = pc.validate_shot_id(shot.get("id"))
        except ValueError as exc:
            errors.append({"scope": str(shot.get("id")), "issue": "invalid_shot_id", "detail": str(exc)})
            continue
        segs_raw = shot.get("segments") or [{"text": shot.get("title", sid)}]
        dur_f = 300
        step_f = max(1, (dur_f - 20) // max(1, len(segs_raw)))
        mock_segs = []
        longest_idx = 0
        longest_units = -1.0
        for idx, item in enumerate(segs_raw):
            txt = item if isinstance(item, str) else str(item.get("text", ""))
            u = count_spoken_units(txt)
            if u > longest_units:
                longest_units = u
                longest_idx = idx
            sf = 10 + idx * step_f
            ef = min(dur_f - 10, sf + step_f)
            mock_seg: dict[str, Any] = {
                "index": idx,
                "startSec": round(sf / fps, 3),
                "endSec": round(ef / fps, 3),
                "durationSec": round((ef - sf) / fps, 3),
                "startFrame": sf,
                "endFrame": ef,
                "text": txt,
            }
            if isinstance(item, dict) and item.get("focus") is not None:
                mock_seg["focus"] = item["focus"]
            mock_segs.append(mock_seg)

        mock_shot = {
            **shot,
            "id": sid,
            "startFrame": 0,
            "durationInFrames": dur_f,
            "durationSec": round(dur_f / fps, 3),
            "audioFile": f"audio/shots/{sid}.wav",
            "beatFrames": [m["startFrame"] for m in mock_segs],
            "segments": mock_segs,
        }
        cid = str(shot.get("chapterId") or chapters_meta[0]["id"])
        props_obj = {
            "shot": mock_shot,
            "chapter": ch_map.get(cid, chapters_meta[0]),
            "streamContext": {
                "fps": fps,
                "totalShots": len(shots),
                "theme": theme_name,
                **({"style": style_cfg} if style_cfg else {}),
                **({"styleDimensions": style_dims} if style_dims else {}),
                "chaptersMeta": chapters_meta,
                "shotPosInChapter": shot_pos.get(sid, 0),
            },
            "width": width,
            "height": height,
        }
        pf = pc.safe_child_path(props_tmp_dir, f"{sid}_mock_props.json")
        pf.write_text(json.dumps(props_obj, ensure_ascii=False), "utf-8")

        f_early = min(dur_f - 15, mock_segs[0]["startFrame"] + max(15, step_f // 2))
        f_long = min(dur_f - 15, mock_segs[longest_idx]["startFrame"] + max(15, step_f // 2))
        still_jobs.append((f"{sid}:open", "ShotRenderer", pf, f_early, pc.safe_child_path(stills_dir, f"{sid}_open_f{f_early}.png")))
        if abs(f_long - f_early) >= 20:
            still_jobs.append((f"{sid}:longest", "ShotRenderer", pf, f_long, pc.safe_child_path(stills_dir, f"{sid}_long_f{f_long}.png")))

    return still_jobs


def _build_timeline_still_jobs(
    tl_path: Path,
    composition: str,
    sample_step: int,
    stills_dir: Path,
    errors: list[dict[str, str]],
) -> list[tuple[str, str, Path | None, int, Path]]:
    tl = json.loads(tl_path.read_text("utf-8"))
    shots = tl.get("shots", [])
    selected = [s for i, s in enumerate(shots) if i % sample_step == 0 or s.get("template") == "custom"]
    tl_jobs: list[tuple[str, str, Path | None, int, Path]] = []
    for shot in selected:
        try:
            sid = pc.validate_shot_id(shot.get("id"))
        except ValueError as exc:
            errors.append({"scope": str(shot.get("id")), "issue": "invalid_shot_id", "detail": str(exc)})
            continue
        mid_frame = int(shot["startFrame"]) + int(shot["durationInFrames"]) // 2
        out_png = pc.safe_child_path(stills_dir, f"{sid}_f{mid_frame}.png")
        tl_jobs.append((sid, composition, None, mid_frame, out_png))
    return tl_jobs


def cmd_visual(
    args: argparse.Namespace,
    *,
    rwc_loader: Callable[[], Any | None] | None = None,
) -> None:
    t0 = time.perf_counter()
    proj = Path(args.project_dir).resolve()
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    env = pc.build_tool_env(proj)

    _check_remotion_project_config(proj, errors, warnings)
    _check_offline_assets(proj, errors, warnings)
    storyboard_data = _check_custom_shot_registry(proj, args.storyboard, errors)
    remotion_cmd = _run_tsc_typecheck(proj, env, errors)

    stills_captured: list[str] = []
    if args.capture_stills_dir and not errors and remotion_cmd:
        tl_path = (proj / args.timeline) if not Path(args.timeline).is_absolute() else Path(args.timeline)
        stills_dir = Path(args.capture_stills_dir).resolve()
        stills_dir.mkdir(parents=True, exist_ok=True)
        sample_step = max(1, args.still_sample_step)

        with tempfile.TemporaryDirectory(prefix="tvs_lookdev_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            bundle_dir = tmp_root / "_lookdev_bundle"
            try:
                bun_proc = subprocess.run(
                    [*remotion_cmd, "bundle", "src/index.ts", "--out-dir", str(bundle_dir), "--log=error"],
                    cwd=str(proj), env=env, capture_output=True, text=True, timeout=300,
                )
            except subprocess.TimeoutExpired:
                errors.append({"scope": "bundle", "issue": "still_bundle_timeout", "detail": "remotion bundle timed out after 300s"})
                bun_proc = None

            if bun_proc is not None and bun_proc.returncode != 0:
                errors.append({
                    "scope": "bundle",
                    "issue": "still_bundle_failed",
                    "detail": (bun_proc.stderr or bun_proc.stdout or f"exit={bun_proc.returncode}").strip()[-600:],
                })
            elif bun_proc is not None and storyboard_data is not None and (args.use_shot_renderer or not tl_path.is_file()):
                still_jobs = _build_lookdev_still_jobs(storyboard_data, sample_step, tmp_root, stills_dir, errors)
                _capture_still_jobs(still_jobs, bundle_dir, proj, env, remotion_cmd, stills_captured, errors, rwc_loader=rwc_loader)
            elif bun_proc is not None and not tl_path.is_file():
                errors.append({
                    "scope": "stills",
                    "issue": "missing_timeline_or_storyboard",
                    "detail": f"Pass --storyboard for zero-TTS Look-Dev stills, or ensure timeline exists: {tl_path}",
                })
            elif bun_proc is not None:
                tl_jobs = _build_timeline_still_jobs(tl_path, args.composition, sample_step, stills_dir, errors)
                _capture_still_jobs(tl_jobs, bundle_dir, proj, env, remotion_cmd, stills_captured, errors, rwc_loader=rwc_loader)

    passed = len(errors) == 0
    report = {
        "stage": "stage3_visual",
        "passed": passed,
        "projectDir": str(proj),
        "elapsedMs": round((time.perf_counter() - t0) * 1000.0, 1),
        "stillsCaptured": stills_captured,
        "errorCount": len(errors),
        "warningCount": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }
    write_report(report, Path(args.output))
    print(f"[stage_gate:visual] stills={len(stills_captured)} errors={len(errors)} warnings={len(warnings)} passed={passed}")
    if not passed:
        sys.exit(1)
