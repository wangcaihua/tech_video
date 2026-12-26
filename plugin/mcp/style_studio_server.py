#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = [
#   "mcp>=1.8.0,<2",
# ]
# ///
"""Tech Video Studio — Native Antigravity MCP App Server for Style Studio.

Exposes:
  - Resource `ui://style-studio/app.html` (text/html;profile=mcp-app)
  - Tool `open_style_studio` (aux_pane + global entrypoints, opens WYSIWYG Style Studio)
  - Tool `get_active_style` (lets agents read the user's selected/active 13-dimension style)
  - App-only tools `app_save_style`, `app_delete_style`, `app_apply_style` (zero-CLI persistence & apply)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any

# Ensure sibling `style_store.py` is importable when launched via `uv run --script`.
_MCP_DIR = Path(__file__).resolve().parent
if str(_MCP_DIR) not in sys.path:  # pragma: no cover
    sys.path.insert(0, str(_MCP_DIR))

from mcp.server.fastmcp import FastMCP  # noqa: E402
from mcp.types import CallToolResult, TextContent  # noqa: E402

from style_store import (  # noqa: E402
    BUILTIN_PRESET_NAMES,
    MAX_STYLE_FILE_BYTES,
    MAX_STYLE_NAME_LENGTH,
    RESERVED_STYLE_NAMES,
    USER_STYLES_DIR,
    VALID_DIMENSIONS,
    StyleStore,
    logger,
    sanitize_dimensions,
    validate_dimensions,
    validate_project_dir,
    validate_style_name,
)

__all__ = [
    "APP_HTML_PATH",
    "APP_ONLY_META",
    "APP_URI",
    "BUILTIN_PRESET_NAMES",
    "MAX_STYLE_FILE_BYTES",
    "MAX_STYLE_NAME_LENGTH",
    "PANE_META",
    "PLUGIN_ROOT",
    "RESERVED_STYLE_NAMES",
    "StyleStore",
    "USER_STYLES_DIR",
    "VALID_DIMENSIONS",
    "configure_logging",
    "create_mcp_server",
    "logger",
    "main",
    "resolve_app_html_path",
    "resolve_styles_dir",
    "sanitize_dimensions",
    "validate_dimensions",
    "validate_project_dir",
    "validate_style_name",
]

PLUGIN_ROOT = _MCP_DIR.parent


def resolve_app_html_path(override: str | Path | None = None) -> Path:
    """Resolve Style Studio HTML path dynamically (supports test injection and env override)."""
    if override:
        return Path(override)
    env_val = os.environ.get("STYLE_STUDIO_APP_HTML")
    if env_val:
        return Path(env_val)
    return PLUGIN_ROOT / "mcp" / "style_studio_app.html"


APP_HTML_PATH = resolve_app_html_path()
APP_URI = "ui://style-studio/app.html"

PANE_META = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "Style Studio", "hideFloatingComposer": True},
            {"type": "global", "title": "Style Studio"},
        ]
    },
}

APP_ONLY_META = {"ui": {"visibility": ["app"]}}


def configure_logging() -> None:
    """Configure logging strictly to sys.stderr so stdout remains clean for MCP stdio."""
    if not any(isinstance(h, logging.StreamHandler) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def _error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], isError=True)


def create_mcp_server(store: StyleStore | None = None) -> FastMCP:
    """Create a FastMCP server bound to the provided StyleStore (or dynamically resolved default)."""
    if store is None:
        styles_dir = resolve_styles_dir(None, None)
        styles_dir.mkdir(parents=True, exist_ok=True)
        store = StyleStore(styles_dir=styles_dir, app_html_path=resolve_app_html_path())
    server = FastMCP("tech-video-studio-style-studio")

    @server.resource(
        APP_URI,
        name="Tech Video Style Studio",
        mime_type="text/html;profile=mcp-app",
        meta={
            "ui": {
                "prefersBorder": False,
                "csp": {
                    "resourceDomains": ["https://www.gstatic.com"],
                },
            }
        },
    )
    async def style_studio_html() -> str:
        return await asyncio.to_thread(store.read_app_html)

    @server.tool(name="open_style_studio", title="Style Studio", meta=PANE_META)
    async def open_style_studio(project_dir: str = "") -> CallToolResult:
        """Open the interactive WYSIWYG Style Studio to browse 12 presets, customize 13 dimensions, save reusable styles, and apply directly to a project."""
        custom_styles = await asyncio.to_thread(store.list_custom_styles)
        active = await asyncio.to_thread(store.read_active_style, project_dir)
        payload = {
            "projectDir": project_dir,
            "stylesDir": str(store.styles_dir),
            "activeStyle": active,
            "customStyles": custom_styles,
        }
        active_name = (active.get("name") or "unnamed") if active else None
        summary = (
            f"Opened Style Studio ({len(custom_styles)} custom style(s) saved in {store.styles_dir}). "
            + (f"Active style: {active_name}." if active_name else "No active style selected yet.")
        )
        return CallToolResult(
            content=[TextContent(type="text", text=summary)],
            structuredContent=payload,
        )

    @server.tool(name="get_active_style", title="Get Active Video Style")
    async def get_active_style(project_dir: str = "") -> CallToolResult:
        """Read the currently active 13-dimension video style profile (from project storyboard.json or global active_style.json)."""
        active = await asyncio.to_thread(store.read_active_style, project_dir)
        custom_styles = await asyncio.to_thread(store.list_custom_styles)
        payload = {
            "activeStyle": active,
            "availableCustomStyles": [s["name"] for s in custom_styles],
            "stylesDir": str(store.styles_dir),
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        return CallToolResult(
            content=[TextContent(type="text", text=text)],
            structuredContent=payload,
        )

    @server.tool(name="app_save_style", meta=APP_ONLY_META)
    async def app_save_style(name: str, dimensions: dict[str, Any]) -> CallToolResult:
        """App-only tool: save or update a custom 13-dimension style profile to disk."""
        safe, name_err = validate_style_name(name, allow_builtin=False)
        if name_err is not None or safe is None:
            logger.warning("app_save_style rejected name %r: %s", name, name_err)
            return _error_result(name_err or "Invalid style name")
        cleaned_dims, dims_err = validate_dimensions(dimensions)
        if dims_err is not None or cleaned_dims is None:
            logger.warning("app_save_style rejected dimensions: %s", dims_err)
            return _error_result(dims_err or "Invalid dimensions")
        try:
            dst, profile = await asyncio.to_thread(store.save_style, safe, cleaned_dims)
        except OSError as exc:
            logger.warning("app_save_style failed for '%s': %s", safe, exc)
            return _error_result(f"Failed to save style '{safe}': {exc}")
        custom_styles = await asyncio.to_thread(store.list_custom_styles)
        return CallToolResult(
            content=[TextContent(type="text", text=f"Saved style '{safe}' to {dst}")],
            structuredContent={
                "ok": True,
                "path": str(dst),
                "profile": profile,
                "customStyles": custom_styles,
            },
        )

    @server.tool(name="app_delete_style", meta=APP_ONLY_META)
    async def app_delete_style(name: str) -> CallToolResult:
        """App-only tool: delete a saved custom style profile from disk."""
        safe, name_err = validate_style_name(name, allow_builtin=False)
        if name_err is not None or safe is None:
            logger.warning("app_delete_style rejected name %r: %s", name, name_err)
            return _error_result(name_err or "Invalid style name")
        try:
            await asyncio.to_thread(store.delete_style, safe)
        except OSError as exc:
            logger.warning("app_delete_style failed for '%s': %s", safe, exc)
            return _error_result(f"Failed to delete style '{safe}': {exc}")
        custom_styles = await asyncio.to_thread(store.list_custom_styles)
        return CallToolResult(
            content=[TextContent(type="text", text=f"Deleted style '{safe}'")],
            structuredContent={
                "ok": True,
                "deleted": safe,
                "customStyles": custom_styles,
            },
        )

    @server.tool(name="app_apply_style", meta=APP_ONLY_META)
    async def app_apply_style(
        name: str, dimensions: dict[str, Any], project_dir: str = ""
    ) -> CallToolResult:
        """App-only tool: apply a 13-dimension style profile immediately as the global active style and (when project_dir is provided) patch src/data/storyboard.json directly."""
        safe, name_err = validate_style_name(name, allow_builtin=True)
        if name_err is not None or safe is None:
            logger.warning("app_apply_style rejected name %r: %s", name, name_err)
            return _error_result(name_err or "Invalid style name")
        cleaned_dims, dims_err = validate_dimensions(dimensions)
        if dims_err is not None or cleaned_dims is None:
            logger.warning("app_apply_style rejected dimensions: %s", dims_err)
            return _error_result(dims_err or "Invalid dimensions")
        try:
            result, apply_err = await asyncio.to_thread(
                store.apply_style, safe, cleaned_dims, project_dir=project_dir
            )
        except OSError as exc:
            logger.warning("app_apply_style failed for '%s': %s", safe, exc)
            return _error_result(f"Failed to apply style '{safe}': {exc}")
        if apply_err is not None or result is None:
            return _error_result(apply_err or "Failed to apply style")
        patched = result["patchedProjectFile"]
        msg = f"Applied style '{safe}' globally ({result['activePath']})" + (
            f" and updated {patched}" if patched else ""
        )
        return CallToolResult(
            content=[TextContent(type="text", text=msg)],
            structuredContent=result,
        )

    return server


def resolve_styles_dir(styles_dir_arg: str | None, data_dir_arg: str | None) -> Path:
    """Resolve styles storage directory with --styles-dir > env > USER_STYLES_DIR > --data-dir fallback."""
    if styles_dir_arg:
        return Path(styles_dir_arg).expanduser()
    env_dir = os.environ.get("STYLE_STUDIO_STYLES_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    try:
        USER_STYLES_DIR.mkdir(parents=True, exist_ok=True)
        return USER_STYLES_DIR
    except OSError as exc:
        if data_dir_arg:
            fallback = Path(data_dir_arg).expanduser() / "styles"
            logger.warning(
                "Could not use %s (%s); falling back to %s", USER_STYLES_DIR, exc, fallback
            )
            return fallback
        raise


def main(argv: list[str] | None = None) -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Tech Video Studio Style Studio MCP Server")
    parser.add_argument(
        "--styles-dir",
        default=None,
        help="Explicit directory for storing custom and active style profiles",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Optional plugin data dir (fallback if ~/.config/tech-video-studio/styles is unavailable)",
    )
    args, _ = parser.parse_known_args(argv)
    styles_dir = resolve_styles_dir(args.styles_dir, args.data_dir)
    styles_dir.mkdir(parents=True, exist_ok=True)
    store = StyleStore(styles_dir=styles_dir, app_html_path=resolve_app_html_path())
    server = create_mcp_server(store)
    server.run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
