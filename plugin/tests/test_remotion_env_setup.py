"""Unit tests for remotion-env-setup one-shot installer & preflight doctor."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
_CANDIDATE_SCRIPTS = (
    PLUGIN_ROOT.parent / ".agents" / "skills" / "remotion-env-setup" / "scripts" / "setup_remotion_env.py",
    PLUGIN_ROOT / "skills" / "remotion-env-setup" / "scripts" / "setup_remotion_env.py",
)
SCRIPT_PATH = next((p for p in _CANDIDATE_SCRIPTS if p.is_file()), _CANDIDATE_SCRIPTS[0])


def _load_setup_mod() -> Any:
    spec = importlib.util.spec_from_file_location("setup_remotion_env", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_discover_starter_dir_finds_plugin_remotion_starter() -> None:
    mod = _load_setup_mod()
    starter = mod.discover_starter_dir()
    assert starter is not None
    assert (starter / "package.json").is_file()
    assert starter.name == "remotion-starter"


def test_parse_node_major() -> None:
    mod = _load_setup_mod()
    assert mod.parse_node_major("v24.5.0") == 24
    assert mod.parse_node_major("20.11.1") == 20
    assert mod.parse_node_major("v16.20.2") == 16
    assert mod.parse_node_major("invalid") is None


def test_check_environment_detects_broken_node_and_missing_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_setup_mod()
    proj = tmp_path / "demo-proj"
    proj.mkdir()

    def fake_find(name: str, env: dict[str, str], project_dir: Path | None = None) -> str | None:
        return f"/fake/bin/{name}" if name in {"uv", "node", "npm", "ffmpeg", "ffprobe"} else None

    def fake_probe(cmd: list[str], **kwargs: Any) -> tuple[bool, str]:
        if cmd[0].endswith("node"):
            return False, "dyld: Library not loaded: libsimdjson.26.dylib"
        if cmd[0].endswith("uv") and "--offline" in cmd:
            return True, "wheels_ok"
        return True, "1.0.0"

    monkeypatch.setattr(mod, "find_executable", fake_find)
    monkeypatch.setattr(mod, "probe_command", fake_probe)
    monkeypatch.setattr(mod, "check_cjk_fonts", lambda env: {"ok": True, "detail": "ok"})

    report = mod.check_environment(project_dir=proj, include_mcp=True, check_python_wheels=True)
    assert report["ready"] is False
    assert "node" in report["missing"]
    assert "broken node binary" in report["checks"]["node"]["version"]
    assert "remotion_project" in report["missing"]
    assert report["checks"]["python_wheels"]["ok"] is True


def test_run_setup_install_orchestrates_missing_tools_warmup_and_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_setup_mod()
    proj = tmp_path / "new-course"
    calls: list[tuple[str, Any]] = []
    state = {"installed": False}

    def fake_check(*, project_dir: Path | None = None, include_mcp: bool = True, check_python_wheels: bool = True) -> dict[str, Any]:
        if not state["installed"]:
            return {
                "ready": False,
                "missing": ["uv", "node", "ffmpeg", "python_wheels", "remotion_project"],
                "hardware": {"platform": "darwin", "arch": "arm64", "appleSiliconAcceleration": True, "hardwareAccelerationMode": "VideoToolbox + Metal ANGLE"},
                "checks": {
                    "uv": {"ok": False, "path": None, "version": "not found"},
                    "node": {"ok": False, "path": None, "version": "not found"},
                    "npm": {"ok": False, "path": None, "version": "not found"},
                    "ffmpeg": {"ok": False, "path": None, "version": "not found"},
                    "ffprobe": {"ok": False, "path": None, "version": "not found"},
                    "cjk_fonts": {"ok": True, "detail": "macOS"},
                    "python_wheels": {"ok": False, "detail": "not warmed"},
                    "remotion_project": {"ok": False, "hasPackageJson": False, "hasRemotionBin": False, "hasTscBin": False},
                },
            }
        return {
            "ready": True,
            "missing": [],
            "hardware": {"platform": "darwin", "arch": "arm64", "appleSiliconAcceleration": True, "hardwareAccelerationMode": "VideoToolbox + Metal ANGLE"},
            "checks": {
                "uv": {"ok": True, "version": "uv 0.12.3"},
                "node": {"ok": True, "version": "v22.12.0"},
                "npm": {"ok": True, "version": "10.9.0"},
                "ffmpeg": {"ok": True, "version": "ffmpeg 7.1"},
                "ffprobe": {"ok": True, "version": "ffprobe 7.1"},
                "cjk_fonts": {"ok": True, "detail": "macOS"},
                "python_wheels": {"ok": True, "detail": "cached & importable"},
                "remotion_project": {"ok": True, "hasPackageJson": True, "hasRemotionBin": True, "hasTscBin": True},
            },
        }

    def fake_install_tool(tool: str, env: dict[str, str]) -> None:
        calls.append(("install_tool", tool))

    def fake_warm(env: dict[str, str], *, include_mcp: bool = True) -> None:
        calls.append(("warm_python", include_mcp))

    def fake_proj(project_dir: Path, *, env: dict[str, str], starter_dir: Path | None = None, skip_browser: bool = False) -> None:
        calls.append(("setup_project", str(project_dir), starter_dir is not None, skip_browser))
        state["installed"] = True

    monkeypatch.setattr(mod, "check_environment", fake_check)
    monkeypatch.setattr(mod, "install_system_tool", fake_install_tool)
    monkeypatch.setattr(mod, "warm_python_wheels", fake_warm)
    monkeypatch.setattr(mod, "setup_remotion_project", fake_proj)

    report_file = tmp_path / "env_report.json"
    rc = mod.main(["--install", "--project-dir", str(proj), "--report", str(report_file), "--json"])
    assert rc == 0
    assert calls == [
        ("install_tool", "uv"),
        ("install_tool", "node"),
        ("install_tool", "ffmpeg"),
        ("warm_python", True),
        ("setup_project", str(proj.resolve()), True, False),
    ]
    saved = json.loads(report_file.read_text("utf-8"))
    assert saved["ready"] is True


def test_setup_remotion_project_copies_starter_and_runs_npm_and_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_setup_mod()
    proj = tmp_path / "video-proj"
    starter = mod.discover_starter_dir()
    assert starter is not None

    executed: list[list[str]] = []

    def fake_run(cmd: list[str], *, env: dict[str, str], cwd: Path | None = None, desc: str) -> None:
        executed.append(cmd)

    monkeypatch.setattr(mod, "_run_install_cmd", fake_run)
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: f"/usr/bin/{name}")

    mod.setup_remotion_project(proj, env=mod.build_search_env(proj), starter_dir=starter, skip_browser=False)
    assert (proj / "package.json").is_file()
    assert (proj / "src" / "Root.tsx").is_file()
    assert executed[0] == ["/usr/bin/npm", "install"]
    assert executed[1][-2:] == ["browser", "ensure"]


def test_check_only_returns_nonzero_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    monkeypatch.setattr(
        mod,
        "check_environment",
        lambda **kwargs: {
            "ready": False,
            "missing": ["node"],
            "hardware": {"platform": sys.platform, "arch": "arm64", "appleSiliconAcceleration": False, "hardwareAccelerationMode": "CPU"},
            "checks": {"node": {"ok": False, "version": "not found"}},
        },
    )
    assert mod.main(["--check-only"]) == 1
