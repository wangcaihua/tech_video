"""Unit and MCP stdio E2E tests for style_studio_server.py and bin/style-studio-mcp."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PLUGIN_ROOT / "mcp"
LAUNCHER_PATH = PLUGIN_ROOT / "bin" / "style-studio-mcp"
SERVER_SCRIPT = MCP_DIR / "style_studio_server.py"

if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

import style_store  # noqa: E402
import style_studio_server as srv  # noqa: E402


VALID_DIMS: dict[str, str] = {
    "canvas": "blueprint-navy",
    "accent": "chalk-cyan",
    "backdrop": "grid",
    "typography": "mono-tech",
    "surface": "brutalist",
    "hud": "full",
    "subtitle": "none",
    "density": "balanced",
    "diagramLine": "ortho-solid",
    "chartStyle": "sharp-bar",
    "chartPalette": "sequential",
    "motion": "snappy",
    "audioMood": "pure-voice",
}


# ---------------------------------------------------------------------------
# Launcher (CR-03)
# ---------------------------------------------------------------------------


def test_launcher_no_hardcoded_homebrew_python() -> None:
    content = LAUNCHER_PATH.read_text("utf-8")
    assert "/opt/homebrew/bin/python3.12" not in content
    assert "STYLE_STUDIO_PYTHON" in content
    assert "UV_PROJECT_ENVIRONMENT" in content
    assert 'exec uv run --project "$PLUGIN_ROOT" --no-dev --frozen python "$PLUGIN_ROOT/mcp/style_studio_server.py" "$@"' in content


def test_launcher_bash_syntax_valid() -> None:
    proc = subprocess.run(["bash", "-n", str(LAUNCHER_PATH)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


# ---------------------------------------------------------------------------
# Dimension & Name Validation (CR-02, CR-09)
# ---------------------------------------------------------------------------


def test_valid_dimensions_has_all_13_keys() -> None:
    expected_keys = {
        "canvas",
        "accent",
        "backdrop",
        "typography",
        "surface",
        "hud",
        "subtitle",
        "density",
        "diagramLine",
        "chartStyle",
        "chartPalette",
        "motion",
        "audioMood",
    }
    assert set(srv.VALID_DIMENSIONS.keys()) == expected_keys
    assert "blueprint-navy" in srv.VALID_DIMENSIONS["canvas"]
    assert "grid" in srv.VALID_DIMENSIONS["backdrop"]
    assert "none" in srv.VALID_DIMENSIONS["subtitle"]


def test_validate_dimensions_accepts_valid_and_rejects_invalid() -> None:
    cleaned, err = srv.validate_dimensions(VALID_DIMS)
    assert err is None
    assert cleaned == VALID_DIMS
    assert cleaned is not VALID_DIMS

    # Non-dict or empty
    assert srv.validate_dimensions("not-a-dict")[1] is not None  # type: ignore[arg-type]
    assert srv.validate_dimensions({})[1] is not None

    # Unknown key
    bad_key = dict(VALID_DIMS, unknownDim="foo")
    assert srv.validate_dimensions(bad_key)[1] is not None

    # Non-string value
    bad_type = dict(VALID_DIMS, canvas=123)  # type: ignore[dict-item]
    assert srv.validate_dimensions(bad_type)[1] is not None

    # Invalid enum value
    bad_val = dict(VALID_DIMS, canvas="neon-pink")
    assert srv.validate_dimensions(bad_val)[1] is not None


def test_sanitize_dimensions_filters_unknown_and_invalid() -> None:
    raw: dict[str, Any] = {
        "canvas": "obsidian",
        "accent": "not-real",
        "unknown": "x",
        "subtitle": "none",
        "hud": 42,
    }
    sanitized = srv.sanitize_dimensions(raw)
    assert sanitized == {"canvas": "obsidian", "subtitle": "none"}
    assert srv.sanitize_dimensions("bad") == {}  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        "----",
        "____",
        "!@#$%",
        "a" * 65,
        "active_style",
        "ACTIVE_STYLE",
        "3b1b-theater",
        "linear-dark",
        "economist-paper",
        "apple-keynote",
        "swiss-magazine",
        "cyber-kernel",
        "anthropic-warm",
        "fireship-fast",
        "stripe-docs",
        "blueprint-cad",
        "minimal-mono",
        "bloomberg-data",
    ],
)
def test_validate_style_name_rejects_invalid_and_reserved(bad_name: str) -> None:
    safe, err = srv.validate_style_name(bad_name, allow_builtin=False)
    assert safe is None
    assert err is not None


def test_validate_style_name_allows_builtin_when_requested() -> None:
    safe, err = srv.validate_style_name("3b1b-theater", allow_builtin=True)
    assert err is None
    assert safe == "3b1b-theater"

    # Still rejects active_style even when allow_builtin=True
    safe2, err2 = srv.validate_style_name("active_style", allow_builtin=True)
    assert safe2 is None
    assert err2 is not None


# ---------------------------------------------------------------------------
# StyleStore, Caching, Atomic Writes, File Locking, Logging (CR-05, CR-07, CR-15)
# ---------------------------------------------------------------------------


def _make_store(tmp_path: Path, html_content: str | None = "<html>ok</html>") -> srv.StyleStore:
    tmp_path.mkdir(parents=True, exist_ok=True)
    styles_dir = tmp_path / "styles"
    html_path = tmp_path / "app.html"
    if html_content is not None:
        html_path.write_text(html_content, "utf-8")
    return srv.StyleStore(styles_dir=styles_dir, app_html_path=html_path)


def test_style_store_read_html_and_mtime_cache(tmp_path: Path) -> None:
    store = _make_store(tmp_path, "<html>v1</html>")
    assert store.read_app_html() == "<html>v1</html>"
    # Second call hits cache
    assert store.read_app_html() == "<html>v1</html>"

    # Update file with a new mtime
    html_path = tmp_path / "app.html"
    html_path.write_text("<html>v2-longer</html>", "utf-8")
    st = html_path.stat()
    os.utime(html_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert store.read_app_html() == "<html>v2-longer</html>"

    # Missing file returns fallback
    html_path.unlink()
    assert "not found" in store.read_app_html()


def test_style_store_list_custom_styles_caching_oversize_and_corrupt(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = _make_store(tmp_path)
    store.styles_dir.mkdir(parents=True, exist_ok=True)

    # Valid custom style with an extra bogus dimension key (should be sanitized on read)
    valid_file = store.styles_dir / "my-theme.json"
    valid_file.write_text(
        json.dumps(
            {
                "schemaVersion": "2.0",
                "name": "my-theme",
                "dimensions": {**VALID_DIMS, "bogus": "evil"},
            }
        ),
        "utf-8",
    )

    # active_style.json should be excluded
    (store.styles_dir / "active_style.json").write_text(
        json.dumps({"name": "active_style", "dimensions": VALID_DIMS}), "utf-8"
    )

    # Corrupt JSON should be skipped and logged
    (store.styles_dir / "broken.json").write_text("{not valid json", "utf-8")

    # Oversized (>1 MB) file should be skipped and logged
    oversized = store.styles_dir / "huge.json"
    oversized.write_text(" " * (1024 * 1024 + 64), "utf-8")

    # Non-dict dimensions should be skipped
    (store.styles_dir / "bad-shape.json").write_text(
        json.dumps({"name": "bad-shape", "dimensions": "nope"}), "utf-8"
    )

    with caplog.at_level(logging.WARNING, logger=srv.logger.name):
        styles = store.list_custom_styles()

    assert len(styles) == 1
    assert styles[0]["name"] == "my-theme"
    assert "bogus" not in styles[0]["dimensions"]
    assert styles[0]["dimensions"] == VALID_DIMS

    # Mutating returned dict must not pollute cache
    styles[0]["dimensions"]["canvas"] = "mutated"
    styles_again = store.list_custom_styles()
    assert styles_again[0]["dimensions"]["canvas"] == "blueprint-navy"

    # Deleting file prunes cache cleanly
    valid_file.unlink()
    assert store.list_custom_styles() == []


def test_style_store_list_handles_vanished_file_during_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _make_store(tmp_path)
    store.styles_dir.mkdir(parents=True, exist_ok=True)
    ghost = store.styles_dir / "ghost.json"
    ghost.write_text(json.dumps({"name": "ghost", "dimensions": VALID_DIMS}), "utf-8")

    real_stat = Path.stat

    def flaky_stat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if self == ghost:
            raise FileNotFoundError("vanished")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", flaky_stat)
    assert store.list_custom_styles() == []


def test_atomic_write_json_cleans_up_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "sub" / "file.json"
    style_store._atomic_write_json(target, {"ok": True})
    assert json.loads(target.read_text("utf-8")) == {"ok": True}

    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        style_store._atomic_write_json(target, {"ok": False})

    # No leftover .tmp files
    leftovers = list(target.parent.glob("*.tmp"))
    assert leftovers == []
    # Original file remains intact
    assert json.loads(target.read_text("utf-8")) == {"ok": True}


def test_logging_targets_stderr_never_stdout() -> None:
    srv.configure_logging()
    handlers = srv.logger.handlers
    assert handlers, "Expected at least one StreamHandler on logger"
    for h in handlers:
        if isinstance(h, logging.StreamHandler):
            assert h.stream is sys.stderr


# ---------------------------------------------------------------------------
# Tool Behavior via create_mcp_server(store) (CR-02, CR-05, CR-09, CR-10)
# ---------------------------------------------------------------------------


def _get_tool_fn(server: Any, tool_name: str) -> Any:
    def _call(**kwargs: Any) -> Any:
        return asyncio.run(server.call_tool(tool_name, kwargs))

    return _call


def test_tools_save_open_get_apply_delete_happy_path(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    server = srv.create_mcp_server(store)

    open_fn = _get_tool_fn(server, "open_style_studio")
    save_fn = _get_tool_fn(server, "app_save_style")
    get_fn = _get_tool_fn(server, "get_active_style")
    apply_fn = _get_tool_fn(server, "app_apply_style")
    delete_fn = _get_tool_fn(server, "app_delete_style")

    # Initially empty
    res_open = open_fn()
    assert not res_open.isError
    assert res_open.structuredContent["customStyles"] == []
    assert res_open.structuredContent["activeStyle"] is None

    # Save custom style
    res_save = save_fn(name="My Custom Style", dimensions=VALID_DIMS)
    assert not res_save.isError
    assert res_save.structuredContent["profile"]["name"] == "My-Custom-Style"
    assert len(res_save.structuredContent["customStyles"]) == 1

    # Apply globally (no project_dir)
    res_apply = apply_fn(name="My-Custom-Style", dimensions=VALID_DIMS)
    assert not res_apply.isError
    assert res_apply.structuredContent["patchedProjectFile"] is None

    # Read active style
    res_get = get_fn()
    assert not res_get.isError
    assert res_get.structuredContent["activeStyle"]["name"] == "My-Custom-Style"
    assert res_get.structuredContent["availableCustomStyles"] == ["My-Custom-Style"]

    # Delete custom style
    res_del = delete_fn(name="My-Custom-Style")
    assert not res_del.isError
    assert res_del.structuredContent["customStyles"] == []


def test_save_and_delete_reject_invalid_names_and_dims(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    server = srv.create_mcp_server(store)
    save_fn = _get_tool_fn(server, "app_save_style")
    delete_fn = _get_tool_fn(server, "app_delete_style")
    apply_fn = _get_tool_fn(server, "app_apply_style")

    assert save_fn(name="----", dimensions=VALID_DIMS).isError is True
    assert save_fn(name="active_style", dimensions=VALID_DIMS).isError is True
    assert save_fn(name="3b1b-theater", dimensions=VALID_DIMS).isError is True
    assert save_fn(name="ok-name", dimensions={"canvas": "invalid"}).isError is True

    assert delete_fn(name="----").isError is True
    assert delete_fn(name="active_style").isError is True
    assert delete_fn(name="3b1b-theater").isError is True

    assert apply_fn(name="active_style", dimensions=VALID_DIMS).isError is True
    assert apply_fn(name="ok-name", dimensions={"bad": "val"}).isError is True


def test_apply_style_project_dir_validation_and_storyboard_patching(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    server = srv.create_mcp_server(store)
    apply_fn = _get_tool_fn(server, "app_apply_style")
    get_fn = _get_tool_fn(server, "get_active_style")

    # Reject root, home, nonexistent, and plain directory without storyboard.json or package.json
    assert apply_fn(name="3b1b-theater", dimensions=VALID_DIMS, project_dir="/").isError is True
    assert (
        apply_fn(name="3b1b-theater", dimensions=VALID_DIMS, project_dir=str(Path.home())).isError
        is True
    )
    assert (
        apply_fn(
            name="3b1b-theater", dimensions=VALID_DIMS, project_dir=str(tmp_path / "missing")
        ).isError
        is True
    )
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    assert (
        apply_fn(name="3b1b-theater", dimensions=VALID_DIMS, project_dir=str(plain_dir)).isError
        is True
    )

    # Valid project with package.json (no storyboard.json) -> writes style_profile.json
    pkg_proj = tmp_path / "pkg-proj"
    pkg_proj.mkdir()
    (pkg_proj / "package.json").write_text('{"name": "demo"}', "utf-8")
    res_pkg = apply_fn(name="3b1b-theater", dimensions=VALID_DIMS, project_dir=str(pkg_proj))
    assert not res_pkg.isError
    assert (pkg_proj / "style_profile.json").is_file()

    # Valid project with src/data/storyboard.json -> patches storyboard.json
    sb_proj = tmp_path / "sb-proj"
    sb_path = sb_proj / "src" / "data" / "storyboard.json"
    sb_path.parent.mkdir(parents=True)
    sb_path.write_text(json.dumps({"title": "Demo"}), "utf-8")

    res_sb = apply_fn(name="blueprint-cad", dimensions=VALID_DIMS, project_dir=str(sb_proj))
    assert not res_sb.isError
    patched = json.loads(sb_path.read_text("utf-8"))
    assert patched["title"] == "Demo"
    assert patched["styleProfile"] == "blueprint-cad"
    assert patched["styleDimensions"] == VALID_DIMS

    # get_active_style reads from project storyboard.json when project_dir provided
    res_get = get_fn(project_dir=str(sb_proj))
    assert res_get.structuredContent["activeStyle"]["name"] == "blueprint-cad"
    assert res_get.structuredContent["activeStyle"]["source"] == str(sb_path)


def test_apply_style_corrupt_or_non_dict_storyboard_returns_error(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    server = srv.create_mcp_server(store)
    apply_fn = _get_tool_fn(server, "app_apply_style")

    # Corrupt JSON storyboard
    bad_proj = tmp_path / "bad-sb"
    sb_path = bad_proj / "src" / "data" / "storyboard.json"
    sb_path.parent.mkdir(parents=True)
    sb_path.write_text("{corrupt", "utf-8")
    res_corrupt = apply_fn(name="3b1b-theater", dimensions=VALID_DIMS, project_dir=str(bad_proj))
    assert res_corrupt.isError is True

    # Non-dict JSON storyboard (e.g. list)
    sb_path.write_text("[1, 2, 3]", "utf-8")
    res_list = apply_fn(name="3b1b-theater", dimensions=VALID_DIMS, project_dir=str(bad_proj))
    assert res_list.isError is True


def test_resolve_styles_dir_precedence_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli_dir = tmp_path / "from-cli"
    env_dir = tmp_path / "from-env"
    data_dir = tmp_path / "from-data"

    monkeypatch.setenv("STYLE_STUDIO_STYLES_DIR", str(env_dir))
    assert srv.resolve_styles_dir(str(cli_dir), str(data_dir)) == cli_dir
    assert srv.resolve_styles_dir(None, str(data_dir)) == env_dir

    monkeypatch.delenv("STYLE_STUDIO_STYLES_DIR", raising=False)
    default_dir = tmp_path / "default-user-styles"
    monkeypatch.setattr(srv, "USER_STYLES_DIR", default_dir)
    assert srv.resolve_styles_dir(None, str(data_dir)) == default_dir

    # When USER_STYLES_DIR is unwritable, fall back to --data-dir/styles
    readonly_parent = tmp_path / "readonly"
    readonly_parent.mkdir()
    readonly_parent.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        monkeypatch.setattr(srv, "USER_STYLES_DIR", readonly_parent / "styles")
        resolved = srv.resolve_styles_dir(None, str(data_dir))
        assert resolved == data_dir / "styles"
    finally:
        readonly_parent.chmod(stat.S_IRWXU)


def test_docstrings_reference_13_dimensions() -> None:
    assert "12-dimension" not in (srv.__doc__ or "")
    assert "13-dimension" in (srv.__doc__ or "")


def test_read_active_style_handles_corrupt_files(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = _make_store(tmp_path)
    store.styles_dir.mkdir(parents=True, exist_ok=True)

    # Corrupt project storyboard.json and corrupt active_style.json
    proj = tmp_path / "corrupt-proj"
    sb = proj / "src" / "data" / "storyboard.json"
    sb.parent.mkdir(parents=True)
    sb.write_text("{bad-storyboard", "utf-8")
    (store.styles_dir / "active_style.json").write_text("{bad-active", "utf-8")

    with caplog.at_level(logging.WARNING, logger=srv.logger.name):
        assert store.read_active_style(str(proj)) is None
    assert any("Failed to read project storyboard" in r.message for r in caplog.records)
    assert any("Failed to read active style" in r.message for r in caplog.records)


def test_resolve_styles_dir_raises_without_data_dir_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("STYLE_STUDIO_STYLES_DIR", raising=False)
    readonly_parent = tmp_path / "ro-no-fallback"
    readonly_parent.mkdir()
    readonly_parent.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        monkeypatch.setattr(srv, "USER_STYLES_DIR", readonly_parent / "styles")
        with pytest.raises(OSError):
            srv.resolve_styles_dir(None, None)
    finally:
        readonly_parent.chmod(stat.S_IRWXU)


def test_resource_handler_and_main_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _make_store(tmp_path, "<html>wired</html>")
    server = srv.create_mcp_server(store)
    contents = asyncio.run(server.read_resource(srv.APP_URI))
    assert contents[0].content == "<html>wired</html>"

    ran: list[str] = []

    class DummyServer:
        def run(self, transport: str = "stdio") -> None:
            ran.append(transport)

    styles_dir = tmp_path / "cli-main-styles"
    monkeypatch.setattr(srv, "create_mcp_server", lambda s: DummyServer())
    srv.main(["--styles-dir", str(styles_dir)])
    assert ran == ["stdio"]
    assert styles_dir.is_dir()


# ---------------------------------------------------------------------------
# Real MCP Stdio E2E Test (CR-04)
# ---------------------------------------------------------------------------


def test_mcp_stdio_e2e_lifecycle(tmp_path: Path) -> None:
    styles_dir = tmp_path / "e2e-styles"
    proj_dir = tmp_path / "e2e-project"
    sb_path = proj_dir / "src" / "data" / "storyboard.json"
    sb_path.parent.mkdir(parents=True)
    sb_path.write_text(json.dumps({"title": "E2E Course"}), "utf-8")

    async def _run() -> None:
        server_params = StdioServerParameters(
            command=sys.executable,
            args=[str(SERVER_SCRIPT), "--styles-dir", str(styles_dir)],
            env={**os.environ, "STYLE_STUDIO_STYLES_DIR": str(styles_dir)},
        )
        async with stdio_client(server_params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init_res = await session.initialize()
                assert init_res.serverInfo.name == "tech-video-studio-style-studio"

                tools_res = await session.list_tools()
                tool_names = {t.name for t in tools_res.tools}
                assert {
                    "open_style_studio",
                    "get_active_style",
                    "app_save_style",
                    "app_delete_style",
                    "app_apply_style",
                }.issubset(tool_names)

                res_html = await session.read_resource(srv.APP_URI)
                assert res_html.contents
                assert "<html" in res_html.contents[0].text.lower()

                open_res = await session.call_tool("open_style_studio", {})
                assert not open_res.isError

                save_res = await session.call_tool(
                    "app_save_style",
                    {"name": "e2e-custom", "dimensions": VALID_DIMS},
                )
                assert not save_res.isError
                assert (styles_dir / "e2e-custom.json").is_file()

                apply_res = await session.call_tool(
                    "app_apply_style",
                    {
                        "name": "e2e-custom",
                        "dimensions": VALID_DIMS,
                        "project_dir": str(proj_dir),
                    },
                )
                assert not apply_res.isError
                sb_data = json.loads(sb_path.read_text("utf-8"))
                assert sb_data["styleProfile"] == "e2e-custom"

                active_res = await session.call_tool(
                    "get_active_style", {"project_dir": str(proj_dir)}
                )
                assert not active_res.isError
                assert "e2e-custom" in active_res.content[0].text

                del_res = await session.call_tool("app_delete_style", {"name": "e2e-custom"})
                assert not del_res.isError
                assert not (styles_dir / "e2e-custom.json").exists()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Packet A Hardening & Shared Store Tests (Red -> Green)
# ---------------------------------------------------------------------------


def test_style_store_module_extracted_and_reexported() -> None:
    for sym in (
        "VALID_DIMENSIONS",
        "BUILTIN_PRESET_NAMES",
        "RESERVED_STYLE_NAMES",
        "StyleStore",
        "validate_style_name",
        "validate_dimensions",
        "sanitize_dimensions",
        "validate_project_dir",
    ):
        assert hasattr(style_store, sym), f"style_store missing {sym}"
        assert hasattr(srv, sym), f"style_studio_server missing re-export {sym}"
        assert getattr(srv, sym) is getattr(style_store, sym)

    # [R-20] Private helpers live in style_store only, never re-exported by style_studio_server
    for private_sym in ("_atomic_write_json", "_file_lock", "_safe_name"):
        assert hasattr(style_store, private_sym), f"style_store missing {private_sym}"
        assert not hasattr(srv, private_sym), f"style_studio_server must not re-export {private_sym}"
        assert private_sym not in srv.__all__

    line_count = len(SERVER_SCRIPT.read_text("utf-8").splitlines())
    assert line_count < 500, f"Expected style_studio_server.py < 500 lines, got {line_count}"


def test_open_style_studio_malformed_active_style_no_keyerror(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _make_store(tmp_path)
    store.styles_dir.mkdir(parents=True, exist_ok=True)
    server = srv.create_mcp_server(store)
    open_fn = _get_tool_fn(server, "open_style_studio")

    # Case 1: active_style.json missing 'name'
    (store.styles_dir / "active_style.json").write_text(
        json.dumps({"dimensions": VALID_DIMS}), "utf-8"
    )
    with caplog.at_level(logging.WARNING):
        assert store.read_active_style() is None
    res = open_fn()
    assert not res.isError
    assert res.structuredContent["activeStyle"] is None

    # Case 2: active_style.json has blank whitespace 'name'
    (store.styles_dir / "active_style.json").write_text(
        json.dumps({"name": "   ", "dimensions": VALID_DIMS}), "utf-8"
    )
    assert store.read_active_style() is None

    # Case 3: defensive fallback in open_style_studio even if read_active_style returns dict without name
    monkeypatch.setattr(store, "read_active_style", lambda _p="": {"dimensions": VALID_DIMS})
    res_defensive = open_fn()
    assert not res_defensive.isError
    assert "unnamed" in res_defensive.content[0].text


def test_atomic_write_json_cleans_up_on_keyboard_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "sub" / "ki.json"

    def interrupt(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt("simulated interrupt")

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        style_store._atomic_write_json(target, {"ok": True})

    assert list(target.parent.glob("*.tmp")) == []


def test_apply_style_lock_file_stored_in_styles_dir_not_project(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    proj = tmp_path / "clean-proj"
    sb = proj / "src" / "data" / "storyboard.json"
    sb.parent.mkdir(parents=True)
    sb.write_text(json.dumps({"title": "Clean"}), "utf-8")

    res, err = store.apply_style("3b1b-theater", VALID_DIMS, project_dir=str(proj))
    assert err is None
    assert res is not None
    assert not (sb.parent / "storyboard.json.lock").exists()
    locks_dir = store.styles_dir / ".locks"
    assert locks_dir.is_dir()
    assert list(locks_dir.glob("*.lock"))


def test_apply_style_rejects_symlink_escape(tmp_path: Path) -> None:
    store = _make_store(tmp_path)

    # 1. storyboard.json is a symlink pointing outside project
    outside_sb = tmp_path / "outside_sb.json"
    outside_sb.write_text(json.dumps({"title": "Sensitive"}), "utf-8")
    proj1 = tmp_path / "proj-sym-sb"
    sb1 = proj1 / "src" / "data" / "storyboard.json"
    sb1.parent.mkdir(parents=True)
    sb1.symlink_to(outside_sb)

    res1, err1 = store.apply_style("3b1b-theater", VALID_DIMS, project_dir=str(proj1))
    assert res1 is None
    assert err1 is not None and "symlink" in err1.lower()
    assert json.loads(outside_sb.read_text("utf-8")) == {"title": "Sensitive"}

    # 2. style_profile.json is a symlink pointing outside project
    outside_prof = tmp_path / "outside_profile.json"
    outside_prof.write_text("do-not-overwrite", "utf-8")
    proj2 = tmp_path / "proj-sym-prof"
    proj2.mkdir()
    (proj2 / "package.json").write_text('{"name": "p2"}', "utf-8")
    (proj2 / "style_profile.json").symlink_to(outside_prof)

    res2, err2 = store.apply_style("3b1b-theater", VALID_DIMS, project_dir=str(proj2))
    assert res2 is None
    assert err2 is not None and "symlink" in err2.lower()
    assert outside_prof.read_text("utf-8") == "do-not-overwrite"

    # 3. src/data is a symlink to directory outside project
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "storyboard.json").write_text(json.dumps({"title": "Outside"}), "utf-8")
    proj3 = tmp_path / "proj-sym-dir"
    (proj3 / "src").mkdir(parents=True)
    (proj3 / "src" / "data").symlink_to(outside_dir)

    res3, err3 = store.apply_style("3b1b-theater", VALID_DIMS, project_dir=str(proj3))
    assert res3 is None
    assert err3 is not None and "symlink" in err3.lower()
    assert json.loads((outside_dir / "storyboard.json").read_text("utf-8")) == {"title": "Outside"}


def test_mcp_write_tools_return_error_result_on_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _make_store(tmp_path)
    server = srv.create_mcp_server(store)
    save_fn = _get_tool_fn(server, "app_save_style")
    delete_fn = _get_tool_fn(server, "app_delete_style")
    apply_fn = _get_tool_fn(server, "app_apply_style")

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(store, "save_style", boom)
    res_save = save_fn(name="my-style", dimensions=VALID_DIMS)
    assert res_save.isError is True
    assert "disk full" in res_save.content[0].text

    monkeypatch.setattr(store, "delete_style", boom)
    res_del = delete_fn(name="my-style")
    assert res_del.isError is True
    assert "disk full" in res_del.content[0].text

    monkeypatch.setattr(store, "apply_style", boom)
    res_apply = apply_fn(name="3b1b-theater", dimensions=VALID_DIMS)
    assert res_apply.isError is True
    assert "disk full" in res_apply.content[0].text

    # Also verify StyleStore.apply_style catches OSError when writing active_style.json
    oserr_dir = tmp_path / "active-oserr"
    oserr_dir.mkdir()
    store2 = _make_store(oserr_dir)
    import style_store  # noqa: PLC0415

    monkeypatch.setattr(style_store, "_atomic_write_json", boom)
    res_direct, err_direct = store2.apply_style("3b1b-theater", VALID_DIMS)
    assert res_direct is None
    assert err_direct is not None and "disk full" in err_direct


def test_style_store_thread_safe_cache_and_malformed_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import threading  # noqa: PLC0415

    store = _make_store(tmp_path)
    store.styles_dir.mkdir(parents=True, exist_ok=True)
    (store.styles_dir / "bad-shape.json").write_text(
        json.dumps({"name": "bad-shape", "dimensions": "not-a-dict"}), "utf-8"
    )
    with caplog.at_level(logging.WARNING):
        store.list_custom_styles()
    assert any("bad-shape.json" in r.message for r in caplog.records)

    errors: list[BaseException] = []

    def worker(idx: int) -> None:
        try:
            for i in range(15):
                name = f"thread-style-{idx}-{i % 3}"
                store.save_style(name, VALID_DIMS)
                store.list_custom_styles()
                if i % 2 == 0:
                    store.delete_style(name)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_launcher_checks_uv_availability() -> None:
    content = LAUNCHER_PATH.read_text("utf-8")
    assert "command -v uv" in content
    assert "127" in content


def test_stage_gate_docstrings_and_studio_hardening(tmp_path: Path) -> None:
    import http.client  # noqa: PLC0415
    import re  # noqa: PLC0415
    import threading  # noqa: PLC0415

    scripts_dir = PLUGIN_ROOT / "skills" / "tech-video-production" / "scripts"
    sg_path = scripts_dir / "stage_gate.py"
    sg_text = sg_path.read_text("utf-8")
    assert "12-dimension" not in sg_text
    assert "13-dimension" in sg_text
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import stage_gate  # noqa: E402, PLC0415

    doc = stage_gate.__doc__ or ""
    for sub in ("init", "doctor", "studio", "state"):
        assert sub in doc, f"stage_gate module docstring missing subcommand {sub}"

    styles_dir = tmp_path / "sg-styles"
    html_path = tmp_path / "studio.html"
    html_path.write_text("<html><head><title>T</title></head><body>ok</body></html>", "utf-8")
    proj_dir = tmp_path / "sg-proj"
    sb_path = proj_dir / "src" / "data" / "storyboard.json"
    sb_path.parent.mkdir(parents=True)
    sb_path.write_text(json.dumps({"title": "SG"}), "utf-8")

    server, _token = stage_gate.create_studio_server(
        styles_dir=styles_dir, html_path=html_path, port=0
    )
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        def _req(
            method: str,
            path: str,
            body: bytes | None = None,
            headers: dict[str, str] | None = None,
        ) -> tuple[int, bytes]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                resp = conn.getresponse()
                return resp.status, resp.read()
            finally:
                conn.close()

        # GET / injects studio token meta and script
        code, raw_html = _req("GET", "/")
        assert code == 200
        html_str = raw_html.decode("utf-8")
        m = re.search(r'<meta name="studio-token" content="([^"]+)"', html_str)
        assert m, "Missing studio-token meta tag"
        token = m.group(1)
        assert f'window.__STUDIO_TOKEN__ = "{token}"' in html_str

        # GET /api/styles includes activeStyle
        code, raw = _req("GET", "/api/styles")
        assert code == 200
        data = json.loads(raw)
        assert "activeStyle" in data
        assert data["activeStyle"] is None

        valid_headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": f"http://127.0.0.1:{port}",
            "X-Studio-Token": token,
            "Content-Type": "application/json",
        }
        payload = json.dumps({"name": "my-sg-style", "dimensions": VALID_DIMS}).encode("utf-8")

        # CSRF: missing token -> 403
        code, _ = _req("POST", "/api/styles", body=payload, headers={"Content-Type": "application/json"})
        assert code == 403

        # CSRF: bad Origin -> 403
        code, _ = _req(
            "POST",
            "/api/styles",
            body=payload,
            headers={**valid_headers, "Origin": "http://evil.example"},
        )
        assert code == 403

        # CSRF: bad Host -> 403
        code, _ = _req(
            "POST",
            "/api/styles",
            body=payload,
            headers={**valid_headers, "Host": "evil.example"},
        )
        assert code == 403

        # CSRF: wrong Content-Type -> 403
        code, _ = _req(
            "POST",
            "/api/styles",
            body=payload,
            headers={**valid_headers, "Content-Type": "text/plain"},
        )
        assert code == 403

        # Body limit: > 1 MiB -> 413 (send header directly without flooding loopback)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.putrequest("POST", "/api/styles", skip_host=True)
            for k, v in valid_headers.items():
                conn.putheader(k, v)
            conn.putheader("Content-Length", str(1024 * 1024 + 10))
            conn.endheaders()
            resp = conn.getresponse()
            assert resp.status == 413
            resp.read()
        finally:
            conn.close()

        # Empty / invalid Content-Length -> 400
        code, _ = _req("POST", "/api/styles", body=b"", headers=valid_headers)
        assert code == 400
        code, _ = _req(
            "POST",
            "/api/styles",
            body=None,
            headers={**valid_headers, "Content-Length": "abc"},
        )
        assert code == 400

        # Invalid JSON -> 400
        code, _ = _req("POST", "/api/styles", body=b"{bad", headers=valid_headers)
        assert code == 400

        # Non-dict JSON -> 400
        code, _ = _req("POST", "/api/styles", body=b"[1, 2]", headers=valid_headers)
        assert code == 400

        # Reserved / builtin name -> 400
        code, _ = _req(
            "POST",
            "/api/styles",
            body=json.dumps({"name": "active_style", "dimensions": VALID_DIMS}).encode("utf-8"),
            headers=valid_headers,
        )
        assert code == 400
        code, _ = _req(
            "POST",
            "/api/styles",
            body=json.dumps({"name": "3b1b-theater", "dimensions": VALID_DIMS}).encode("utf-8"),
            headers=valid_headers,
        )
        assert code == 400

        # Valid POST /api/styles -> 200
        code, raw = _req("POST", "/api/styles", body=payload, headers=valid_headers)
        assert code == 200
        assert json.loads(raw)["ok"] is True

        # Valid POST /api/apply -> 200 and patches storyboard + active_style
        apply_body = json.dumps(
            {"name": "my-sg-style", "dimensions": VALID_DIMS, "projectDir": str(proj_dir)}
        ).encode("utf-8")
        code, raw = _req("POST", "/api/apply", body=apply_body, headers=valid_headers)
        assert code == 200
        apply_data = json.loads(raw)
        assert apply_data["ok"] is True
        assert json.loads(sb_path.read_text("utf-8"))["styleProfile"] == "my-sg-style"

        # GET /api/styles now returns activeStyle
        code, raw = _req("GET", "/api/styles")
        assert code == 200
        assert json.loads(raw)["activeStyle"]["name"] == "my-sg-style"

        # DELETE without token -> 403
        code, _ = _req("DELETE", "/api/styles/my-sg-style")
        assert code == 403

        # DELETE reserved -> 400
        code, _ = _req("DELETE", "/api/styles/active_style", headers=valid_headers)
        assert code == 400

        # DELETE valid -> 200
        code, raw = _req("DELETE", "/api/styles/my-sg-style", headers=valid_headers)
        assert code == 200
        assert json.loads(raw)["deleted"] == "my-sg-style"
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2)


# ---------------------------------------------------------------------------
# Packet 1B TDD Tests: [R-09], [R-05], [R-07], [R-30], [R-34], [R-20], [R-39], [R-19], [R-42]
# ---------------------------------------------------------------------------


def test_schema_style_dimensions_json_authoritative_and_fallback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    schema_path = PLUGIN_ROOT / "schema" / "style_dimensions.json"
    assert schema_path.is_file(), f"Missing authoritative schema file: {schema_path}"

    raw = json.loads(schema_path.read_text("utf-8"))
    assert len(raw["validDimensions"]) == 13
    assert {k: set(v) for k, v in raw["validDimensions"].items()} == style_store.VALID_DIMENSIONS
    assert frozenset(raw["builtinPresetNames"]) == style_store.BUILTIN_PRESET_NAMES
    assert raw["chartPalettes"]["diverging"] == [
        "#2563EB",
        "#38BDF8",
        "#94A3B8",
        "#FBBF24",
        "#F97316",
        "#E11D48",
    ]
    assert style_store.CHART_PALETTES["diverging"] == raw["chartPalettes"]["diverging"]

    # Missing file falls back cleanly
    with caplog.at_level(logging.WARNING, logger=style_store.logger.name):
        dims, presets, palettes = style_store._load_style_schema(tmp_path / "nonexistent.json")
    assert len(dims) == 13
    assert len(presets) == 12
    assert palettes["diverging"] == raw["chartPalettes"]["diverging"]

    # Malformed JSON falls back cleanly
    bad_schema = tmp_path / "bad_schema.json"
    bad_schema.write_text("{not-json", "utf-8")
    dims2, presets2, _ = style_store._load_style_schema(bad_schema)
    assert dims2 == style_store.VALID_DIMENSIONS
    assert presets2 == style_store.BUILTIN_PRESET_NAMES


def test_file_lock_timeout_raises_timeout_error(tmp_path: Path) -> None:
    import fcntl  # noqa: PLC0415

    lock_path = tmp_path / "contended.lock"
    lock_path.write_text("", "utf-8")
    with open(lock_path, "r+", encoding="utf-8") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(TimeoutError, match="Timed out"):
                with style_store._file_lock(lock_path, timeout_sec=0.05):
                    pass  # pragma: no cover
        finally:
            fcntl.flock(holder.fileno(), fcntl.LOCK_UN)

    # Once released, lock acquisition succeeds
    with style_store._file_lock(lock_path, timeout_sec=0.5):
        assert lock_path.exists()


def test_apply_style_dual_write_consistency_and_save_delete_locking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. If active_style.json write fails, storyboard.json must NOT be modified
    store = _make_store(tmp_path / "case1")
    proj = tmp_path / "case1-proj"
    sb = proj / "src" / "data" / "storyboard.json"
    sb.parent.mkdir(parents=True)
    orig_sb = {"title": "Untouched", "styleProfile": "old-style", "shots": [{"id": 1}]}
    sb.write_text(json.dumps(orig_sb), "utf-8")

    orig_atomic = style_store._atomic_write_json

    def fail_on_active(path: Path, data: Any) -> None:
        if path.name == "active_style.json":
            raise OSError("active write failed")
        orig_atomic(path, data)

    monkeypatch.setattr(style_store, "_atomic_write_json", fail_on_active)
    res, err = store.apply_style("blueprint-cad", VALID_DIMS, project_dir=str(proj))
    assert res is None
    assert err is not None and "active write failed" in err
    assert json.loads(sb.read_text("utf-8")) == orig_sb

    # 2. If storyboard.json write fails after active_style.json is written, active_style.json is rolled back
    monkeypatch.setattr(style_store, "_atomic_write_json", orig_atomic)
    store2 = _make_store(tmp_path / "case2")
    store2.styles_dir.mkdir(parents=True, exist_ok=True)
    active_p = store2.styles_dir / "active_style.json"
    prev_active = {"schemaVersion": "2.0", "name": "previous-style", "dimensions": VALID_DIMS}
    active_p.write_text(json.dumps(prev_active), "utf-8")

    proj2 = tmp_path / "case2-proj"
    sb2 = proj2 / "src" / "data" / "storyboard.json"
    sb2.parent.mkdir(parents=True)
    sb2.write_text(json.dumps({"title": "WillFail"}), "utf-8")

    def fail_on_storyboard(path: Path, data: Any) -> None:
        if path == sb2:
            raise OSError("storyboard write failed")
        orig_atomic(path, data)

    monkeypatch.setattr(style_store, "_atomic_write_json", fail_on_storyboard)
    res2, err2 = store2.apply_style("blueprint-cad", VALID_DIMS, project_dir=str(proj2))
    assert res2 is None
    assert err2 is not None and "storyboard write failed" in err2
    assert json.loads(active_p.read_text("utf-8")) == prev_active

    # 3. save_style and delete_style use per-safe_name lock files in styles_dir/.locks
    monkeypatch.setattr(style_store, "_atomic_write_json", orig_atomic)
    store3 = _make_store(tmp_path / "case3")
    seen_locks: list[Path] = []
    real_lock = style_store._file_lock

    from contextlib import contextmanager  # noqa: PLC0415

    @contextmanager
    def spy_lock(lock_path: Path, timeout_sec: float = 30.0):
        seen_locks.append(lock_path)
        with real_lock(lock_path, timeout_sec=timeout_sec):
            yield

    monkeypatch.setattr(style_store, "_file_lock", spy_lock)
    store3.save_style("locked-theme", VALID_DIMS)
    store3.delete_style("locked-theme")
    expected_lock = store3.styles_dir / ".locks" / "style-locked-theme.lock"
    assert seen_locks == [expected_lock, expected_lock]


def test_active_cache_bounded_lru_lightweight_and_read_guards(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from collections import OrderedDict  # noqa: PLC0415

    store = _make_store(tmp_path / "lru-store")
    assert isinstance(store._active_cache, OrderedDict)

    # 1. Symlink storyboard.json is rejected/skipped on read_active_style
    outside = tmp_path / "secret.json"
    outside.write_text(
        json.dumps({"styleProfile": "leaked", "styleDimensions": VALID_DIMS}), "utf-8"
    )
    sym_proj = tmp_path / "sym-read-proj"
    sb_sym = sym_proj / "src" / "data" / "storyboard.json"
    sb_sym.parent.mkdir(parents=True)
    sb_sym.symlink_to(outside)

    with caplog.at_level(logging.WARNING, logger=style_store.logger.name):
        assert store.read_active_style(str(sym_proj)) is None
    assert any("symlink" in r.message.lower() for r in caplog.records)

    # 2. Oversized storyboard.json (> MAX_STYLE_FILE_BYTES) is skipped
    big_proj = tmp_path / "big-proj"
    sb_big = big_proj / "src" / "data" / "storyboard.json"
    sb_big.parent.mkdir(parents=True)
    sb_big.write_text(
        json.dumps(
            {
                "styleProfile": "too-big",
                "styleDimensions": VALID_DIMS,
                "padding": "x" * (style_store.MAX_STYLE_FILE_BYTES + 128),
            }
        ),
        "utf-8",
    )
    assert store.read_active_style(str(big_proj)) is None

    # 3. Lightweight cache summary (no full storyboard shots retained) & bounded LRU <= 32
    first_sb: Path | None = None
    for i in range(40):
        p = tmp_path / f"proj-{i}"
        sb = p / "src" / "data" / "storyboard.json"
        sb.parent.mkdir(parents=True)
        sb.write_text(
            json.dumps(
                {
                    "title": f"Course {i}",
                    "styleProfile": f"prof-{i}",
                    "styleDimensions": VALID_DIMS,
                    "shots": [{"id": j, "narration": "heavy payload"} for j in range(10)],
                }
            ),
            "utf-8",
        )
        if i == 0:
            first_sb = sb
        active = store.read_active_style(str(p))
        assert active is not None
        assert active["name"] == f"prof-{i}"

    assert len(store._active_cache) <= 32
    assert first_sb is not None and first_sb not in store._active_cache
    for _path, (_mtime, _size, cached_val) in store._active_cache.items():
        assert isinstance(cached_val, dict)
        assert "shots" not in cached_val
        assert "title" not in cached_val
        assert set(cached_val.keys()) <= {"styleProfile", "styleDimensions"}


def test_dynamic_app_html_path_in_main_and_create_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_html = tmp_path / "dynamic_studio.html"
    custom_html.write_text("<html><body>dynamic-env</body></html>", "utf-8")
    monkeypatch.setenv("STYLE_STUDIO_APP_HTML", str(custom_html))

    # create_mcp_server() without explicit store resolves APP_HTML dynamically
    styles_dir = tmp_path / "dyn-styles"
    monkeypatch.setenv("STYLE_STUDIO_STYLES_DIR", str(styles_dir))
    server = srv.create_mcp_server()
    contents = asyncio.run(server.read_resource(srv.APP_URI))
    assert contents[0].content == "<html><body>dynamic-env</body></html>"

    # main() also resolves APP_HTML dynamically instead of import-time APP_HTML_PATH
    captured_stores: list[style_store.StyleStore] = []

    class DummyServer:
        def run(self, transport: str = "stdio") -> None:
            pass

    def fake_create(store: style_store.StyleStore | None = None) -> DummyServer:
        assert store is not None
        captured_stores.append(store)
        return DummyServer()

    monkeypatch.setattr(srv, "create_mcp_server", fake_create)
    srv.main(["--styles-dir", str(styles_dir)])
    assert len(captured_stores) == 1
    assert captured_stores[0].app_html_path == custom_html


def test_launcher_missing_uv_exits_127_and_python_override_passes_flag(tmp_path: Path) -> None:
    # 1. Missing uv -> exit code 127 and helpful stderr message
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    proc_missing = subprocess.run(
        [str(LAUNCHER_PATH)],
        env={"HOME": str(empty_home), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert proc_missing.returncode == 127
    assert "uv" in proc_missing.stderr.lower()

    # 2. Fake uv in $HOME/.local/bin verifies STYLE_STUDIO_PYTHON -> --python flag
    fake_home = tmp_path / "fake-home"
    fake_bin = fake_home / ".local" / "bin"
    fake_bin.mkdir(parents=True)
    fake_uv = fake_bin / "uv"
    fake_uv.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n', "utf-8")
    fake_uv.chmod(0o755)

    proc_py = subprocess.run(
        [str(LAUNCHER_PATH), "--styles-dir", "/tmp/demo-styles"],
        env={
            "HOME": str(fake_home),
            "PATH": "/usr/bin:/bin",
            "STYLE_STUDIO_PYTHON": "/custom/python3.12",
        },
        capture_output=True,
        text=True,
    )
    assert proc_py.returncode == 0, proc_py.stderr
    lines = proc_py.stdout.strip().splitlines()
    assert lines == [
        "run",
        "--project",
        str(PLUGIN_ROOT),
        "--no-dev",
        "--frozen",
        "--python",
        "/custom/python3.12",
        "python",
        str(SERVER_SCRIPT),
        "--styles-dir",
        "/tmp/demo-styles",
    ]

    # 3. Without STYLE_STUDIO_PYTHON -> no --python flag
    proc_default = subprocess.run(
        [str(LAUNCHER_PATH), "--styles-dir", "/tmp/demo-styles"],
        env={"HOME": str(fake_home), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert proc_default.returncode == 0, proc_default.stderr
    assert proc_default.stdout.strip().splitlines() == [
        "run",
        "--project",
        str(PLUGIN_ROOT),
        "--no-dev",
        "--frozen",
        "python",
        str(SERVER_SCRIPT),
        "--styles-dir",
        "/tmp/demo-styles",
    ]


# ---------------------------------------------------------------------------
# W2-D TDD Tests: R-10, R-20, R-21, R-27, R-28
# ---------------------------------------------------------------------------


def test_r10_read_active_style_rejects_ancestor_symlink_escape_and_falls_back(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = _make_store(tmp_path / "r10-store")
    store.styles_dir.mkdir(parents=True, exist_ok=True)
    global_active = {
        "schemaVersion": "2.0",
        "name": "global-fallback",
        "dimensions": VALID_DIMS,
    }
    (store.styles_dir / "active_style.json").write_text(json.dumps(global_active), "utf-8")

    # Case 1: src/data is a symlink pointing outside project_dir
    outside_dir = tmp_path / "outside-data"
    outside_dir.mkdir()
    (outside_dir / "storyboard.json").write_text(
        json.dumps({"styleProfile": "escaped-data", "styleDimensions": VALID_DIMS}), "utf-8"
    )
    proj1 = tmp_path / "proj-sym-data"
    (proj1 / "src").mkdir(parents=True)
    (proj1 / "src" / "data").symlink_to(outside_dir)

    with caplog.at_level(logging.WARNING, logger=style_store.logger.name):
        res1 = store.read_active_style(str(proj1))
    assert res1 is not None
    assert res1["name"] == "global-fallback"
    assert any("symlink" in r.message.lower() for r in caplog.records)

    # Case 2: src itself is a symlink pointing outside project_dir
    caplog.clear()
    outside_src = tmp_path / "outside-src"
    (outside_src / "data").mkdir(parents=True)
    (outside_src / "data" / "storyboard.json").write_text(
        json.dumps({"styleProfile": "escaped-src", "styleDimensions": VALID_DIMS}), "utf-8"
    )
    proj2 = tmp_path / "proj-sym-src"
    proj2.mkdir()
    (proj2 / "src").symlink_to(outside_src)

    with caplog.at_level(logging.WARNING, logger=style_store.logger.name):
        res2 = store.read_active_style(str(proj2))
    assert res2 is not None
    assert res2["name"] == "global-fallback"
    assert any("symlink" in r.message.lower() for r in caplog.records)

    # Case 3: invalid project_dir (plain dir without package.json or storyboard.json) falls back cleanly
    caplog.clear()
    plain_dir = tmp_path / "plain-dir"
    plain_dir.mkdir()
    with caplog.at_level(logging.WARNING, logger=style_store.logger.name):
        res3 = store.read_active_style(str(plain_dir))
    assert res3 is not None
    assert res3["name"] == "global-fallback"
    assert caplog.records


def test_r20_apply_style_patches_project_before_active_style_no_racy_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _make_store(tmp_path / "r20-store")
    proj = tmp_path / "r20-proj"
    sb = proj / "src" / "data" / "storyboard.json"
    sb.parent.mkdir(parents=True)
    sb.write_text(json.dumps({"title": "Order Test"}), "utf-8")

    # 1. Successful apply writes storyboard.json BEFORE active_style.json
    write_order: list[str] = []
    orig_atomic = style_store._atomic_write_json

    def spy_atomic(path: Path, data: Any) -> None:
        write_order.append(path.name)
        orig_atomic(path, data)

    monkeypatch.setattr(style_store, "_atomic_write_json", spy_atomic)
    res, err = store.apply_style("blueprint-cad", VALID_DIMS, project_dir=str(proj))
    assert err is None and res is not None
    assert write_order == ["storyboard.json", "active_style.json"]

    # 2. Corrupt storyboard.json fails WITHOUT ever writing active_style.json
    write_order.clear()
    sb.write_text("{corrupt-json", "utf-8")
    res_bad, err_bad = store.apply_style("linear-dark", VALID_DIMS, project_dir=str(proj))
    assert res_bad is None and err_bad is not None
    assert "active_style.json" not in write_order
    assert json.loads((store.styles_dir / "active_style.json").read_text("utf-8"))["name"] == "blueprint-cad"

    # 3. style_profile.json project write uses a project lock BEFORE active_style.json
    write_order.clear()
    seen_locks: list[str] = []
    real_lock = style_store._file_lock
    from contextlib import contextmanager  # noqa: PLC0415

    @contextmanager
    def spy_lock(lock_path: Path, timeout_sec: float = 30.0):
        seen_locks.append(lock_path.name)
        with real_lock(lock_path, timeout_sec=timeout_sec):
            yield

    monkeypatch.setattr(style_store, "_file_lock", spy_lock)
    pkg_proj = tmp_path / "r20-pkg-proj"
    pkg_proj.mkdir()
    (pkg_proj / "package.json").write_text('{"name": "demo"}', "utf-8")
    res_pkg, err_pkg = store.apply_style("3b1b-theater", VALID_DIMS, project_dir=str(pkg_proj))
    assert err_pkg is None and res_pkg is not None
    assert write_order == ["style_profile.json", "active_style.json"]
    assert len(seen_locks) == 2
    assert seen_locks[0] != "active_style.lock"
    assert seen_locks[1] == "active_style.lock"


def test_r21_mcp_handlers_async_and_offload_to_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import inspect  # noqa: PLC0415

    store = _make_store(tmp_path / "r21-store", "<html>async-ok</html>")
    server = srv.create_mcp_server(store)

    # All MCP tool handlers and resource handler must be async def
    for tool_name in (
        "open_style_studio",
        "get_active_style",
        "app_save_style",
        "app_delete_style",
        "app_apply_style",
    ):
        tool_obj = server._tool_manager.get_tool(tool_name)
        assert tool_obj is not None
        assert inspect.iscoroutinefunction(tool_obj.fn), f"Tool {tool_name} must be async def"

    resource_obj = server._resource_manager._resources[srv.APP_URI]
    assert inspect.iscoroutinefunction(resource_obj.fn), "Resource style_studio_html must be async def"

    # Verify blocking store.* calls are offloaded via asyncio.to_thread
    offloaded_fns: list[str] = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        offloaded_fns.append(getattr(func, "__name__", repr(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", spy_to_thread)

    async def _exercise() -> None:
        await server.read_resource(srv.APP_URI)
        await server.call_tool("open_style_studio", {})
        await server.call_tool("app_save_style", {"name": "async-style", "dimensions": VALID_DIMS})
        await server.call_tool("app_apply_style", {"name": "async-style", "dimensions": VALID_DIMS})
        await server.call_tool("get_active_style", {})
        await server.call_tool("app_delete_style", {"name": "async-style"})

    asyncio.run(_exercise())
    assert "read_app_html" in offloaded_fns
    assert "list_custom_styles" in offloaded_fns
    assert "read_active_style" in offloaded_fns
    assert "save_style" in offloaded_fns
    assert "apply_style" in offloaded_fns
    assert "delete_style" in offloaded_fns


def test_r21_windows_msvcrt_lock_nonblocking_poll_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno  # noqa: PLC0415
    import types  # noqa: PLC0415

    lock_path = tmp_path / "win.lock"

    # 1. Contended lock retries LK_NBLCK and succeeds once released, then unlocks with LK_UNLCK
    calls: list[int] = []

    class FakeMsvcrtRetry:
        LK_NBLCK = 2
        LK_LOCK = 1
        LK_UNLCK = 0

        @staticmethod
        def locking(fd: int, mode: int, nbytes: int) -> None:
            calls.append(mode)
            if mode == 2 and calls.count(2) < 3:
                raise OSError(errno.EACCES, "Permission denied (locked)")

    monkeypatch.setattr(style_store, "fcntl", None)
    monkeypatch.setattr(style_store, "msvcrt", FakeMsvcrtRetry)
    with style_store._file_lock(lock_path, timeout_sec=0.5):
        pass
    assert calls == [2, 2, 2, 0]

    # 2. Persistent contention raises TimeoutError
    class FakeMsvcrtTimeout:
        LK_NBLCK = 2
        LK_LOCK = 1
        LK_UNLCK = 0

        @staticmethod
        def locking(fd: int, mode: int, nbytes: int) -> None:
            if mode == 2:
                raise OSError(errno.EDEADLK, "Resource deadlock avoided")

    monkeypatch.setattr(style_store, "msvcrt", FakeMsvcrtTimeout)
    with pytest.raises(TimeoutError, match="Timed out"):
        with style_store._file_lock(lock_path, timeout_sec=0.05):
            pass  # pragma: no cover

    # 3. Non-contention errno (e.g. EBADF) fails immediately without retrying
    ebadf_calls = 0

    class FakeMsvcrtFatal:
        LK_NBLCK = 2
        LK_LOCK = 1
        LK_UNLCK = 0

        @staticmethod
        def locking(fd: int, mode: int, nbytes: int) -> None:
            nonlocal ebadf_calls
            ebadf_calls += 1
            raise OSError(errno.EBADF, "Bad file descriptor")

    monkeypatch.setattr(style_store, "msvcrt", FakeMsvcrtFatal)
    with pytest.raises(OSError, match="Bad file descriptor"):
        with style_store._file_lock(lock_path, timeout_sec=0.5):
            pass  # pragma: no cover
    assert ebadf_calls == 1


def test_r27_r28_ui_html_hardening_contracts() -> None:
    html = (MCP_DIR / "style_studio_app.html").read_text("utf-8")
    # R-27: shellQuote helper used in CLI export & validateStyleNameClient in applyHydration
    assert "function shellQuote(" in html
    assert "shellQuote(state.profileName)" in html
    assert "validateStyleNameClient(payload.activeStyle.name" in html
    # R-28: initStorage().catch, try/catch around execCommand('copy'), setInFlight button disabling
    assert "initStorage().catch(" in html
    assert "function setInFlight(" in html
    assert "document.execCommand('copy')" in html

