"""Project scaffolding (init), environment preflight (doctor), and pipeline state CLI commands."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .common import SKILL_ROOT, STARTER_DIR, pc, write_report
from .studio_http import load_style_profile


def cmd_state(args: argparse.Namespace) -> None:
    """Persists & updates cross-session pipeline_state.json for 4 stages + 3 HITL checkpoints."""
    state_path = Path(args.file)
    default_keys = [
        "stage1_knowledge", "checkpoint1_outline_approval",
        "stage2_storyboard", "checkpoint2_script_lock",
        "stage3_visual", "checkpoint3_lookdev_approval",
        "stage4_render", "checkpoint4_final_signoff",
    ]
    with pc.file_lock(state_path.with_suffix(".lock")):
        if state_path.is_file():
            state = json.loads(state_path.read_text("utf-8"))
            if not isinstance(state, dict) or not isinstance(state.get("steps"), dict):
                raise ValueError(
                    f"Malformed pipeline state file '{state_path}': expected JSON object with a 'steps' object"
                )
        else:
            state = {
                "schemaVersion": "1.0",
                "project": args.project or state_path.parent.parent.name,
                "mode": args.mode,
                "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "steps": {k: {"status": "PENDING", "note": "", "updatedAt": None} for k in default_keys},
            }
        if args.step:
            if args.step not in state["steps"]:
                raise ValueError(f"Unknown state step '{args.step}'. Allowed: {default_keys}")
            state["steps"][args.step] = {
                "status": args.status,
                "note": args.note or "",
                "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
            state["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        write_report(state, state_path)
    summary = ", ".join(
        f"{k}={v.get('status') if isinstance(v, dict) else v}"
        for k, v in state["steps"].items()
    )
    print(f"[stage_gate:state] {summary}")


def cmd_init(
    args: argparse.Namespace,
    *,
    starter_dir: Path | None = None,
    profile_loader: Callable[[str], dict[str, Any]] | None = None,
) -> None:
    """Bootstraps a new Tech Video Studio Remotion project from assets/remotion-starter."""
    src_starter = starter_dir if starter_dir is not None else STARTER_DIR
    if not src_starter.is_dir():
        raise FileNotFoundError(f"Starter scaffold not found at: {src_starter}")
    dst = Path(args.project_dir).resolve()
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src_starter, dst, dirs_exist_ok=True)
    (dst / "src" / "data").mkdir(parents=True, exist_ok=True)
    (dst / "public" / "audio").mkdir(parents=True, exist_ok=True)
    (dst / "out").mkdir(parents=True, exist_ok=True)

    sb_path = dst / "src" / "data" / "storyboard.json"
    if not sb_path.is_file():
        loader = profile_loader if profile_loader is not None else load_style_profile
        loaded_profile = loader(args.style_profile) if getattr(args, "style_profile", None) else None
        style_overrides = {
            k: getattr(args, arg_k)
            for k, arg_k in (
                ("hud", "hud"),
                ("subtitle", "subtitle"),
                ("surface", "surface"),
                ("typography", "typography"),
                ("motion", "motion"),
                ("background", "background"),
                ("accent", "accent"),
                ("density", "density"),
                ("transition", "transition"),
                ("chartStyle", "chart_style"),
            )
            if getattr(args, arg_k, None)
        }
        sample_sb = {
            "title": args.title or dst.name,
            "theme": args.theme,
            **({"styleProfile": loaded_profile["name"], "styleDimensions": loaded_profile.get("dimensions", {})} if loaded_profile else {}),
            **({"style": style_overrides} if style_overrides else {}),
            "fps": 30,
            "width": 1920,
            "height": 1080,
            "ttsProvider": "edge",
            "voice": "zh-CN-YunxiNeural",
            "rate": "+0%",
            "chapters": [{"id": "ch1", "index": 1, "title": "Introduction", "color": "#3B82F6"}],
            "shots": [
                {
                    "id": "shot-01",
                    "index": 1,
                    "chapterId": "ch1",
                    "title": "Course Opening",
                    "sourceBadge": "intro",
                    "template": "title-hero",
                    "templateProps": {
                        "headline": args.title or dst.name,
                        "subtitle": "Powered by Tech Video Studio",
                        "tags": ["1080p30", "80/20 Templates", "Broadcast Audio"],
                    },
                    "segments": [{"text": "欢迎来到本期技术科普课程。", "visualBeat": "Hero title entrance"}],
                }
            ],
        }
        pc.atomic_write_json(sb_path, sample_sb)

    installed = False
    if args.install:
        npm_bin = shutil.which("npm")
        if not npm_bin:
            raise RuntimeError("npm not found on PATH; run without --install or install Node.js first.")
        subprocess.run([npm_bin, "install"], cwd=str(dst), check=True, timeout=300)
        installed = True

    print(f"[stage_gate:init] Initialized project at {dst} (theme={args.theme}, npm_install={installed})")


def cmd_doctor(args: argparse.Namespace, *, skill_root: Path | None = None) -> None:
    """Preflight environment diagnostic for uv, Node, Remotion, ffmpeg/ffprobe, and GPU readiness."""
    proj = Path(args.project_dir).resolve() if args.project_dir else None
    s_root = skill_root if skill_root is not None else SKILL_ROOT

    def _find_any(name: str) -> str | None:
        is_win = sys.platform == "win32"
        names = (f"{name}.exe", f"{name}.cmd", f"{name}.bat", name) if is_win else (name,)
        if proj and name not in {"ffmpeg", "ffprobe"}:
            for bname in names:
                cand_local = proj / "node_modules" / ".bin" / bname
                if cand_local.is_file():
                    return str(cand_local)
        for bname in names:
            hit = shutil.which(bname)
            if hit and Path(hit).is_file():
                return hit
        if not is_win:
            for d in ("/opt/homebrew/bin", "/usr/local/bin"):
                cand_sys = Path(d) / name
                if cand_sys.is_file():
                    return str(cand_sys)
        if proj and name in {"ffmpeg", "ffprobe"}:
            comp = proj / "node_modules" / "@remotion"
            if comp.is_dir():
                comp_names = (f"{name}.exe", name) if is_win else (name,)
                for sub in sorted(comp.glob("compositor-*")):
                    for cname in comp_names:
                        if (sub / cname).is_file():
                            return str(sub / cname)
        return None

    checks = {
        "platform": f"{platform.system()} {platform.machine()}",
        "appleSiliconGpu": platform.system() == "Darwin" and platform.machine() == "arm64",
        "cpuCount": os.cpu_count() or 1,
        "uv": _find_any("uv"),
        "node": _find_any("node"),
        "npx": _find_any("npx"),
        "ffmpeg": _find_any("ffmpeg"),
        "ffprobe": _find_any("ffprobe"),
        "persistentWorkerReady": bool(proj and (proj / "node_modules" / "@remotion" / "renderer").is_dir() and _find_any("node")),
        "skillRoot": str(s_root),
    }
    missing = [k for k in ("uv", "node", "ffmpeg", "ffprobe") if not checks[k]]
    report = {"passed": len(missing) == 0, "missingRequired": missing, "checks": checks}
    if args.output:
        write_report(report, Path(args.output))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    if missing:
        print(f"[stage_gate:doctor] Missing tools: {', '.join(missing)}", file=sys.stderr)
        sys.exit(1)
