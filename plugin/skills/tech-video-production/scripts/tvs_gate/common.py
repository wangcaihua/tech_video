"""Shared constants, schema loading, and helpers for stage_gate CLI."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SKILL_ROOT = SCRIPTS_DIR.parent
PLUGIN_ROOT = SKILL_ROOT.parent.parent
STARTER_DIR = SKILL_ROOT / "assets" / "remotion-starter"
MCP_DIR = PLUGIN_ROOT / "mcp"
STYLE_STUDIO_HTML = MCP_DIR / "style_studio_app.html"
SCHEMA_PATH = PLUGIN_ROOT / "schema" / "style_dimensions.json"
DEFAULT_DICT_PATH = SKILL_ROOT / "references" / "pronunciation-dict.json"

if str(SCRIPTS_DIR) not in sys.path:  # pragma: no cover
    sys.path.insert(0, str(SCRIPTS_DIR))
import pipeline_common as pc  # noqa: E402

_EMBEDDED_STYLE_DIMENSIONS: dict[str, set[str]] = {
    "canvas": {
        "obsidian",
        "slate-dark",
        "warm-paper",
        "pure-white",
        "terminal-dark",
        "blueprint-navy",
    },
    "accent": {
        "electric-blue",
        "chalk-cyan",
        "editorial-red",
        "warm-amber",
        "terminal-green",
        "monochrome",
    },
    "backdrop": {"solid", "dots", "grid", "spotlight"},
    "typography": {"geometric", "editorial", "mono-tech"},
    "surface": {"borderless", "glass", "brutalist"},
    "hud": {"clean", "minimal", "full"},
    "subtitle": {"cinema", "pill", "broadcast", "none"},
    "density": {"airy", "balanced", "compact"},
    "diagramLine": {"bezier-glow", "ortho-solid", "minimal-thin"},
    "chartStyle": {"curved-area", "sharp-bar", "tufte-minimal"},
    "chartPalette": {"categorical", "sequential", "diverging"},
    "motion": {"snappy", "cinematic", "restrained"},
    "audioMood": {"pure-voice", "bgm-duck", "bgm-duck-sfx"},
}

ALLOWED_THEMES = {
    "dark-tech",
    "chalkboard",
    "light-paper",
    "apple-keynote",
    "swiss-editorial",
    "cyber-terminal",
}
ALLOWED_STYLE_OPTIONS: dict[str, set[str]] = {
    "hud": {"clean", "minimal", "full"},
    "subtitle": {"cinema", "pill", "broadcast"},
    "surface": {"borderless", "glass", "brutalist"},
    "typography": {"geometric", "editorial", "mono-tech"},
    "motion": {"snappy", "smooth", "minimal"},
    "background": {"solid", "dots", "spotlight"},
    "accent": {"theme", "cool", "warm"},
    "density": {"airy", "balanced", "compact"},
    "transition": {"cut", "fade", "slide"},
    "chartStyle": {"sharp", "curved", "minimal"},
}
ALLOWED_TTS_PROVIDERS = {"edge", "openai", "azure"}

# 9 reusable 1080p-safe visual templates + explicit `custom` escape hatch
TEMPLATE_REQUIRED_PROPS: dict[str, list[str]] = {
    "title-hero": ["headline", "subtitle"],
    "architecture-flow": ["nodes", "edges"],
    "code-walkthrough": ["filename", "codeLines"],
    "comparison-split": ["leftTitle", "rightTitle", "rows"],
    "timeline-sequence": ["actors", "steps"],
    "metric-dashboard": ["metrics"],
    "summary-takeaways": ["points"],
    "formula-derivation": ["steps"],
    "data-chart": ["chartType", "categories", "series"],
}
ALLOWED_TEMPLATES = set(TEMPLATE_REQUIRED_PROPS.keys()) | {"custom"}
ALLOWED_NARRATIVE_ROLES = {"hook", "problem", "mechanism", "demo", "payoff", "recap", "transition"}
HIGH_VISUAL_VARIATION_TEMPLATES = {
    "comparison-split",
    "metric-dashboard",
    "data-chart",
    "formula-derivation",
    "summary-takeaways",
    "custom",
}

INTERACTIVE_SYNC_TEMPLATE_ITEM_KEY: dict[str, str] = {
    "architecture-flow": "nodes",
    "timeline-sequence": "steps",
    "comparison-split": "rows",
    "metric-dashboard": "metrics",
    "summary-takeaways": "points",
    "formula-derivation": "steps",
    "code-walkthrough": "highlightRanges",
    "data-chart": "categories",
}

ALWAYS_EXPLICIT_FOCUS_TEMPLATES: set[str] = {
    "architecture-flow",
    "timeline-sequence",
}

# High-risk Mandarin polyphones / segmentation traps to pre-flag if unmapped
POLYPHONE_WATCHLIST = [
    ("调用", "tiáo vs diào"),
    ("托管子", "管子 guǎn zi segmentation trap"),
    ("五行", "wǔ xíng vs wǔ háng"),
    ("塞进", "sè vs sāi"),
    ("硬塞", "sè vs sāi"),
    ("重复", "chóng vs zhòng"),
    ("重新", "chóng vs zhòng"),
    ("并行", "xíng vs háng"),
    ("执行", "xíng vs háng"),
]


def _import_style_store(mcp_dir: Path | None = None) -> Any | None:
    """Safely lazy-load mcp/style_store.py when running inside the plugin tree."""
    target_mcp = mcp_dir if mcp_dir is not None else MCP_DIR
    store_py = target_mcp / "style_store.py"
    if not store_py.is_file():
        return None
    if str(target_mcp) not in sys.path:
        sys.path.insert(0, str(target_mcp))
    try:
        import style_store as _ss  # type: ignore[import-not-found]
        return _ss
    except Exception as exc:
        print(f"[WARN] Failed to import style_store: {exc}", file=sys.stderr)
        return None


def _require_style_store(mcp_dir: Path | None = None) -> Any:
    target_mcp = mcp_dir if mcp_dir is not None else MCP_DIR
    ss = _import_style_store(target_mcp)
    if ss is None:
        raise RuntimeError(
            f"Style Studio requires mcp/style_store.py under {target_mcp}, which is unavailable in detached mode."
        )
    return ss


def _import_render_worker_client() -> Any | None:
    """Directly import pure-stdlib sibling render_worker_client (no numpy/scipy)."""
    try:
        import render_worker_client as rwc  # type: ignore[import-not-found]
        return rwc
    except Exception as exc:
        print(f"[WARN] Failed to import render_worker_client: {exc}", file=sys.stderr)
        return None


def load_allowed_style_dimensions(
    style_store_mod: Any | None = None,
    schema_path: Path | None = None,
) -> dict[str, set[str]]:
    """Load authoritative 13-dimension schema: style_store -> schema JSON -> embedded defaults."""
    if style_store_mod is not None and getattr(style_store_mod, "VALID_DIMENSIONS", None):
        return {k: set(v) for k, v in style_store_mod.VALID_DIMENSIONS.items()}

    cand = schema_path if schema_path is not None else SCHEMA_PATH
    if cand.is_file():
        try:
            raw = json.loads(cand.read_text("utf-8"))
            raw_dims = raw.get("validDimensions")
            if isinstance(raw_dims, dict) and raw_dims:
                return {
                    str(k): {str(item) for item in v}
                    for k, v in raw_dims.items()
                    if isinstance(k, str) and isinstance(v, list)
                }
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[WARN] Failed to load style dimensions schema {cand}: {exc}", file=sys.stderr)

    return {k: set(v) for k, v in _EMBEDDED_STYLE_DIMENSIONS.items()}


_STYLE_STORE_MOD = _import_style_store()
USER_STYLES_DIR: Path = (
    _STYLE_STORE_MOD.USER_STYLES_DIR
    if _STYLE_STORE_MOD is not None
    else Path.home() / ".config" / "tech-video-studio" / "styles"
)
MAX_STYLE_FILE_BYTES: int = (
    _STYLE_STORE_MOD.MAX_STYLE_FILE_BYTES
    if _STYLE_STORE_MOD is not None
    else 1024 * 1024
)
ALLOWED_STYLE_DIMENSIONS: dict[str, set[str]] = load_allowed_style_dimensions(_STYLE_STORE_MOD)


def count_spoken_units(text: str) -> float:
    return pc.count_spoken_units(text)


def write_report(report: dict[str, Any], out_path: Path) -> None:
    pc.atomic_write_json(out_path, report)
    print(f"Success! Gate report written to: {out_path}")


def load_dict_keys(extra_dict: str | None, inline_dict: dict[str, Any] | None) -> set[str]:
    keys: set[str] = set(pc.load_pronunciation_dict(DEFAULT_DICT_PATH).keys())
    if extra_dict:
        keys.update(pc.load_pronunciation_dict(Path(extra_dict)).keys())
    if inline_dict:
        for k in inline_dict:
            if not k.startswith("_"):
                keys.add(k)
    return keys
