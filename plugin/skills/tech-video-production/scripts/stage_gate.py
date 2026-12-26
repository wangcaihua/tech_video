#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = []
# ///
"""Deterministic Stage-Gate Validator for the Explainer & Course Video Production Pipeline.

Enforces strict file-format contracts and automated quality gates before each stage hands
off to the next (exits code 1 on any error, writes structured JSON report to --output):

Subcommands:
  - init       : Bootstraps a new Remotion project from assets/remotion-starter.
  - doctor     : Preflight environment diagnostic for uv, Node, Remotion, ffmpeg/ffprobe, and GPU.
  - studio     : Launches a local WYSIWYG Style Studio HTTP server with 13-dimension persistence & apply.
  - state      : Initializes or updates cross-session pipeline_state.json (4 stages + 3 HITL checkpoints).
  - knowledge  : Validates Stage 1 `verified_knowledge.json` (provenance, verification flags,
                 optional local source-file existence check).
  - storyboard : Validates Stage 2 `storyboard.json` (chapter/shot integrity, subtitle length
                 safe bounds, template whitelist & templateProps schema, custom-shot ratio cap,
                 and Mandarin polyphone / hyphenated-identifier pronunciation pre-scan).
  - visual     : Validates Stage 3 Remotion project (`remotion.config.ts` GPU config, `tsc --noEmit`,
                 ShotRenderer/registry completeness, and optional parallel keyframe `remotion still`
                 extraction for independent Visual QA subagents).
"""

from __future__ import annotations

import argparse
import http.server
import os
import sys
import traceback
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:  # pragma: no cover
    sys.path.insert(0, str(SCRIPTS_DIR))

import pipeline_common as pc  # noqa: E402
from tvs_gate import common as _common  # noqa: E402
from tvs_gate import scaffold as _scaffold  # noqa: E402
from tvs_gate import studio_http as _studio_http  # noqa: E402
from tvs_gate import validators as _validators  # noqa: E402
from tvs_gate import visual as _visual  # noqa: E402
from tvs_gate.common import (  # noqa: E402
    ALLOWED_NARRATIVE_ROLES,
    ALLOWED_STYLE_DIMENSIONS,
    ALLOWED_STYLE_OPTIONS,
    ALLOWED_TEMPLATES,
    ALLOWED_THEMES,
    ALLOWED_TTS_PROVIDERS,
    ALWAYS_EXPLICIT_FOCUS_TEMPLATES,
    DEFAULT_DICT_PATH,
    HIGH_VISUAL_VARIATION_TEMPLATES,
    INTERACTIVE_SYNC_TEMPLATE_ITEM_KEY,
    MAX_STYLE_FILE_BYTES,
    MCP_DIR,
    PLUGIN_ROOT,
    POLYPHONE_WATCHLIST,
    SCHEMA_PATH,
    SKILL_ROOT,
    STARTER_DIR,
    STYLE_STUDIO_HTML,
    TEMPLATE_REQUIRED_PROPS,
    USER_STYLES_DIR,
    _import_render_worker_client,
    count_spoken_units,
    load_allowed_style_dimensions,
    load_dict_keys,
    write_report,
)
from tvs_gate.scaffold import cmd_state  # noqa: E402
from tvs_gate.studio_http import _fallback_validate_style_name, _inject_studio_token  # noqa: E402
from tvs_gate.validators import (  # noqa: E402
    _parse_glossary_rules,
    _validate_single_focus_target,
    cmd_knowledge,
)


def _import_style_store() -> Any | None:
    return _common._import_style_store(MCP_DIR)


def _require_style_store() -> Any:
    return _common._require_style_store(MCP_DIR)


def cmd_storyboard(args: argparse.Namespace) -> None:
    _validators.cmd_storyboard(args, allowed_style_dimensions=ALLOWED_STYLE_DIMENSIONS)


def cmd_visual(args: argparse.Namespace) -> None:
    _visual.cmd_visual(args, rwc_loader=_import_render_worker_client)


def load_style_profile(profile_ref: str, styles_dir: Path | None = None) -> dict[str, Any]:
    return _studio_http.load_style_profile(
        profile_ref,
        styles_dir=styles_dir,
        user_styles_dir=USER_STYLES_DIR,
        max_style_file_bytes=MAX_STYLE_FILE_BYTES,
        import_style_store=_import_style_store,
    )


def create_studio_server(
    styles_dir: Path,
    html_path: Path | None = None,
    port: int = 8765,
) -> tuple[http.server.ThreadingHTTPServer, str]:
    target_html = html_path if html_path is not None else STYLE_STUDIO_HTML
    return _studio_http.create_studio_server(
        styles_dir=styles_dir,
        html_path=target_html,
        port=port,
        max_style_file_bytes=MAX_STYLE_FILE_BYTES,
        inject_fn=_inject_studio_token,
        require_style_store=_require_style_store,
    )


def cmd_studio(args: argparse.Namespace) -> None:
    _studio_http.cmd_studio(
        args,
        user_styles_dir=USER_STYLES_DIR,
        style_studio_html=STYLE_STUDIO_HTML,
        server_factory=create_studio_server,
    )


def cmd_init(args: argparse.Namespace) -> None:
    _scaffold.cmd_init(
        args,
        starter_dir=STARTER_DIR,
        profile_loader=load_style_profile,
    )


def cmd_doctor(args: argparse.Namespace) -> None:
    _scaffold.cmd_doctor(args, skill_root=SKILL_ROOT)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Programmatic Stage-Gate & Studio CLI for Explainer/Course Video Production")
    sub = parser.add_subparsers(dest="command", required=True)

    p_studio = sub.add_parser("studio", help="Launch local WYSIWYG Style Studio UI with disk persistence (~/.config/tech-video-studio/styles)")
    p_studio.add_argument("--port", type=int, default=8765, help="Local port (default: 8765, 0 for auto)")
    p_studio.add_argument("--styles-dir", default=None, help="Optional custom directory for saved *.json style profiles")
    p_studio.add_argument("--no-open", action="store_true", help="Do not auto-open system browser")

    p_init = sub.add_parser("init", help="Bootstrap a new Remotion project from assets/remotion-starter")
    p_init.add_argument("--project-dir", required=True, help="Target directory for the new project")
    p_init.add_argument("--title", default=None, help="Initial course/video title")
    p_init.add_argument("--style-profile", default=None, help="Saved 13-dimension style profile name or .json path")
    p_init.add_argument("--theme", default="dark-tech", choices=sorted(ALLOWED_THEMES), help="Visual theme preset (6 presets)")
    p_init.add_argument("--hud", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["hud"]), help="Optional HUD override")
    p_init.add_argument("--subtitle", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["subtitle"]), help="Optional subtitle style override")
    p_init.add_argument("--surface", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["surface"]), help="Optional surface/card style override")
    p_init.add_argument("--typography", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["typography"]), help="Optional display typography override")
    p_init.add_argument("--motion", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["motion"]), help="Optional animation personality override")
    p_init.add_argument("--background", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["background"]), help="Optional canvas texture override")
    p_init.add_argument("--accent", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["accent"]), help="Optional accent palette mood override")
    p_init.add_argument("--density", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["density"]), help="Optional layout density override")
    p_init.add_argument("--transition", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["transition"]), help="Optional shot transition style override")
    p_init.add_argument("--chart-style", default=None, choices=sorted(ALLOWED_STYLE_OPTIONS["chartStyle"]), help="Optional chart & connector curve style override")
    p_init.add_argument("--install", action="store_true", help="Run npm install immediately after copying starter")

    p_doc = sub.add_parser("doctor", help="Preflight environment diagnostic (uv, node, ffmpeg, GPU, Remotion)")
    p_doc.add_argument("--project-dir", default=None, help="Optional Remotion project directory to check local node_modules")
    p_doc.add_argument("--output", default=None, help="Optional JSON report output path")

    p1 = sub.add_parser("knowledge", help="Validate Stage 1 verified_knowledge.json")
    p1.add_argument("--input", required=True, help="Path to verified_knowledge.json")
    p1.add_argument("--repo-root", default=None, help="Optional repository root to verify local sourcePath files exist")
    p1.add_argument("--output", required=True, help="Output JSON gate report path")

    p2 = sub.add_parser("storyboard", help="Validate Stage 2 storyboard.json & visual templateProps")
    p2.add_argument("--input", required=True, help="Path to storyboard.json")
    p2.add_argument("--pronunciation-dict", default=None, help="Optional extra pronunciation dictionary JSON")
    p2.add_argument("--require-templates", action="store_true", help="Require explicit 'template' and 'templateProps' on every shot")
    p2.add_argument("--max-seg-units", type=float, default=50.0, help="Max spoken units per subtitle segment (default: 50, 1080p safe)")
    p2.add_argument("--max-custom-ratio", type=float, default=0.25, help="Recommended max fraction of custom-coded shots (default: 0.25)")
    p2.add_argument("--output", required=True, help="Output JSON gate report path")

    p3 = sub.add_parser("visual", help="Validate Stage 3 Remotion project (GPU config, tsc, custom registry, bundled Look-Dev stills)")
    p3.add_argument("--project-dir", required=True, help="Remotion project directory")
    p3.add_argument("--storyboard", default=None, help="Storyboard JSON for custom-shot registry check & zero-TTS Look-Dev stills")
    p3.add_argument("--composition", default="ShotRenderer", help="Fallback composition ID when using timeline.json")
    p3.add_argument("--timeline", default="src/data/timeline.json", help="Optional timeline JSON for still capture")
    p3.add_argument("--use-shot-renderer", action="store_true", help="Force ShotRenderer mock-props still capture even if timeline.json exists")
    p3.add_argument("--capture-stills-dir", default=None, help="Optional directory to capture 1080p keyframe PNGs in parallel")
    p3.add_argument("--still-sample-step", type=int, default=3, help="Sample 1 still every N template shots (all custom shots + 1 per template always captured)")
    p3.add_argument("--output", required=True, help="Output JSON gate report path")

    p4 = sub.add_parser("state", help="Initialize or update cross-session pipeline_state.json (4 stages + 3 HITL checkpoints)")
    p4.add_argument("--file", required=True, help="Path to pipeline_state.json")
    p4.add_argument("--project", default=None, help="Project name on init")
    p4.add_argument("--mode", default="hitl", choices=["hitl", "autonomous"], help="Approval mode (default: hitl)")
    p4.add_argument("--step", default=None, help="Stage or checkpoint key to update")
    p4.add_argument("--status", default="APPROVED", choices=["PENDING", "IN_PROGRESS", "APPROVED", "NEEDS_REVISION", "SKIPPED"], help="Status value")
    p4.add_argument("--note", default="", help="Optional reviewer/user note")

    args = parser.parse_args(argv)
    try:
        if args.command == "studio":
            cmd_studio(args)
        elif args.command == "init":
            cmd_init(args)
        elif args.command == "doctor":
            cmd_doctor(args)
        elif args.command == "knowledge":
            cmd_knowledge(args)
        elif args.command == "storyboard":
            cmd_storyboard(args)
        elif args.command == "visual":
            cmd_visual(args)
        elif args.command == "state":
            cmd_state(args)
    except Exception as exc:
        print(f"[stage_gate] ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        if os.environ.get("DEBUG") == "1":
            traceback.print_exc(file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
