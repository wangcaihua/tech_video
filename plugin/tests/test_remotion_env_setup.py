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

    def fake_check(
        *,
        project_dir: Path | None = None,
        include_mcp: bool = True,
        check_python_wheels: bool = True,
        check_skills: bool = True,
        check_browser: bool = True,
        workspace_dir: Path | None = None,
    ) -> dict[str, Any]:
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
                    "remotion_skills": {"ok": False, "detail": "missing"},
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

    def fake_install_tool(tool: str, env: dict[str, str], *, apt_state: dict[str, bool] | None = None) -> None:
        calls.append(("install_tool", tool))

    def fake_warm(env: dict[str, str], *, include_mcp: bool = True) -> None:
        calls.append(("warm_python", include_mcp))

    def fake_skills(
        env: dict[str, str],
        *,
        workspace_dir: Path | None = None,
        global_install: bool = False,
    ) -> None:
        calls.append(("install_skills", str(workspace_dir) if workspace_dir else None))

    def fake_proj(project_dir: Path, *, env: dict[str, str], starter_dir: Path | None = None, skip_browser: bool = False) -> None:
        calls.append(("setup_project", str(project_dir), starter_dir is not None, skip_browser))
        state["installed"] = True

    monkeypatch.setattr(mod, "check_environment", fake_check)
    monkeypatch.setattr(mod, "install_system_tool", fake_install_tool)
    monkeypatch.setattr(mod, "warm_python_wheels", fake_warm)
    monkeypatch.setattr(mod, "install_remotion_skills", fake_skills)
    monkeypatch.setattr(mod, "setup_remotion_project", fake_proj)

    report_file = tmp_path / "env_report.json"
    rc = mod.main(["--install", "--project-dir", str(proj), "--report", str(report_file), "--json"])
    assert rc == 0
    assert calls == [
        ("install_tool", "uv"),
        ("install_tool", "node"),
        ("install_tool", "ffmpeg"),
        ("warm_python", True),
        ("install_skills", str(Path.cwd().resolve())),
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


# --- R-23: Non-interactive sudo -n on Linux ---

def test_install_system_tool_linux_apt_non_tty_uses_sudo_n(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    executed: list[list[str]] = []

    monkeypatch.setattr(mod.sys, "platform", "linux")
    monkeypatch.setattr(mod.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(mod.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(
        mod,
        "find_executable",
        lambda name, env, project_dir=None: {
            "sudo": "/usr/bin/sudo",
            "apt-get": "/usr/bin/apt-get",
        }.get(name),
    )
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, **kwargs: executed.append(cmd))

    mod.install_system_tool("node", {"PATH": "/usr/bin"})
    assert executed == [
        ["/usr/bin/sudo", "-n", "/usr/bin/apt-get", "update"],
        ["/usr/bin/sudo", "-n", "/usr/bin/apt-get", "install", "-y", "nodejs", "npm"],
    ]


def test_install_system_tool_linux_apt_tty_uses_interactive_sudo(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    executed: list[list[str]] = []

    monkeypatch.setattr(mod.sys, "platform", "linux")
    monkeypatch.setattr(mod.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(mod.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        mod,
        "find_executable",
        lambda name, env, project_dir=None: {
            "sudo": "/usr/bin/sudo",
            "apt-get": "/usr/bin/apt-get",
        }.get(name),
    )
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, **kwargs: executed.append(cmd))

    mod.install_system_tool("cjk_fonts", {"PATH": "/usr/bin"})
    assert executed == [
        ["/usr/bin/sudo", "/usr/bin/apt-get", "update"],
        ["/usr/bin/sudo", "/usr/bin/apt-get", "install", "-y", "fonts-noto-cjk", "fontconfig"],
    ]


def test_install_system_tool_linux_dnf_non_tty_and_root_and_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    executed: list[list[str]] = []

    monkeypatch.setattr(mod.sys, "platform", "linux")
    monkeypatch.setattr(mod.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(mod.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(
        mod,
        "find_executable",
        lambda name, env, project_dir=None: {
            "sudo": "/usr/bin/sudo",
            "dnf": "/usr/bin/dnf",
        }.get(name),
    )
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, **kwargs: executed.append(cmd))

    mod.install_system_tool("ffmpeg", {"PATH": "/usr/bin"})
    assert executed == [["/usr/bin/sudo", "-n", "/usr/bin/dnf", "install", "-y", "ffmpeg"]]

    # Root user omits sudo
    executed.clear()
    monkeypatch.setattr(mod.os, "geteuid", lambda: 0, raising=False)
    mod.install_system_tool("ffprobe", {"PATH": "/usr/bin"})
    assert executed == [["/usr/bin/dnf", "install", "-y", "ffmpeg"]]

    # Unsupported package manager raises RuntimeError
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: None)
    with pytest.raises(RuntimeError, match="Unsupported Linux package manager"):
        mod.install_system_tool("ffmpeg", {"PATH": "/usr/bin"})


# --- R-29: tsc --noEmit verification in check_environment ---

def test_check_environment_runs_tsc_noemit_when_tsc_bin_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_setup_mod()
    proj = tmp_path / "remotion-proj"
    bin_dir = proj / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    (proj / "package.json").write_text("{}", encoding="utf-8")
    remotion_name = "remotion.cmd" if sys.platform == "win32" else "remotion"
    tsc_name = "tsc.cmd" if sys.platform == "win32" else "tsc"
    (bin_dir / remotion_name).write_text("", encoding="utf-8")
    (bin_dir / tsc_name).write_text("", encoding="utf-8")

    probed_cmds: list[list[str]] = []

    def fake_find(name: str, env: dict[str, str], project_dir: Path | None = None) -> str | None:
        return f"/fake/bin/{name}"

    def fake_probe(cmd: list[str], **kwargs: Any) -> tuple[bool, str]:
        probed_cmds.append(cmd)
        if cmd[0].endswith("node"):
            return True, "v22.10.0"
        if cmd[0].endswith("uv") and "--offline" in cmd:
            return True, "wheels_ok"
        if "--noEmit" in cmd:
            return True, "ok"
        return True, "1.0.0"

    monkeypatch.setattr(mod, "find_executable", fake_find)
    monkeypatch.setattr(mod, "probe_command", fake_probe)
    monkeypatch.setattr(mod, "check_cjk_fonts", lambda env: {"ok": True, "detail": "ok"})

    report = mod.check_environment(
        project_dir=proj, include_mcp=False, check_python_wheels=True, check_browser=False
    )
    assert any("--noEmit" in c for c in probed_cmds), f"Expected tsc --noEmit probe, got {probed_cmds}"
    assert report["checks"]["remotion_project"]["tscOk"] is True
    assert report["checks"]["remotion_project"]["ok"] is True
    assert report["ready"] is True

    # Now simulate tsc --noEmit failure
    def fake_probe_tsc_fail(cmd: list[str], **kwargs: Any) -> tuple[bool, str]:
        if "--noEmit" in cmd:
            return False, "src/Root.tsx(1,1): error TS2304"
        return fake_probe(cmd, **kwargs)

    monkeypatch.setattr(mod, "probe_command", fake_probe_tsc_fail)
    report_fail = mod.check_environment(project_dir=proj, include_mcp=False, check_python_wheels=True)
    assert report_fail["checks"]["remotion_project"]["tscOk"] is False
    assert report_fail["checks"]["remotion_project"]["ok"] is False
    assert "remotion_project" in report_fail["missing"]


# --- R-05: High UT coverage for setup_remotion_env.py + CLI E2E ---

def test_discover_starter_dir_explicit_and_missing(tmp_path: Path) -> None:
    mod = _load_setup_mod()
    custom = tmp_path / "custom-starter"
    custom.mkdir()
    assert mod.discover_starter_dir(str(custom)) == custom.resolve()
    assert mod.discover_starter_dir(str(tmp_path / "does-not-exist")) is None


def test_build_search_env_platforms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    monkeypatch.setenv("PATH", "/existing/bin")

    monkeypatch.setattr(mod.sys, "platform", "darwin")
    env_mac = mod.build_search_env(tmp_path)
    assert "/opt/homebrew/bin" in env_mac["PATH"]
    assert str(tmp_path / "node_modules" / ".bin") in env_mac["PATH"]

    monkeypatch.setattr(mod.sys, "platform", "linux")
    env_linux = mod.build_search_env()
    assert "/usr/local/bin" in env_linux["PATH"]

    monkeypatch.setattr(mod.sys, "platform", "win32")
    env_win = mod.build_search_env()
    assert "/opt/homebrew/bin" not in env_win["PATH"]


def test_find_executable_compositor_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    monkeypatch.setattr(mod.shutil, "which", lambda name, path=None: None)

    comp_dir = tmp_path / "node_modules" / "@remotion" / "compositor-darwin-arm64"
    comp_dir.mkdir(parents=True)
    ffmpeg_exe = comp_dir / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    ffmpeg_exe.write_text("", encoding="utf-8")

    found = mod.find_executable("ffmpeg", {"PATH": ""}, project_dir=tmp_path)
    assert found == str(ffmpeg_exe)
    assert mod.find_executable("ffprobe", {"PATH": ""}, project_dir=tmp_path) is None
    assert mod.find_executable("node", {"PATH": ""}, project_dir=tmp_path) is None


def test_probe_command_outcomes(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    import subprocess

    ok, out = mod.probe_command([sys.executable, "-c", "print('hello-probe')"], env={})
    assert ok is True
    assert out == "hello-probe"

    ok_empty, out_empty = mod.probe_command([sys.executable, "-c", ""], env={})
    assert ok_empty is True
    assert out_empty == "ok"

    ok_fail, err_fail = mod.probe_command([sys.executable, "-c", "import sys; sys.stderr.write('boom\\n'); sys.exit(2)"], env={})
    assert ok_fail is False
    assert err_fail == "boom"

    ok_code, err_code = mod.probe_command([sys.executable, "-c", "import sys; sys.exit(3)"], env={})
    assert ok_code is False
    assert err_code == "exit code 3"

    def raise_timeout(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=["sleep"], timeout=1)

    monkeypatch.setattr(mod.subprocess, "run", raise_timeout)
    ok_to, err_to = mod.probe_command(["sleep", "5"], env={})
    assert ok_to is False
    assert "TimeoutExpired" in err_to

    def raise_oserr(*args: Any, **kwargs: Any) -> Any:
        raise OSError("exec format error")

    monkeypatch.setattr(mod.subprocess, "run", raise_oserr)
    ok_os, err_os = mod.probe_command(["badbin"], env={})
    assert ok_os is False
    assert "OSError" in err_os


def test_check_cjk_fonts_across_platforms(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()

    monkeypatch.setattr(mod.sys, "platform", "darwin")
    res_mac = mod.check_cjk_fonts({})
    assert res_mac["ok"] is True and "PingFang" in res_mac["detail"]

    monkeypatch.setattr(mod.sys, "platform", "win32")
    res_win = mod.check_cjk_fonts({})
    assert res_win["ok"] is True and "YaHei" in res_win["detail"]

    monkeypatch.setattr(mod.sys, "platform", "linux")
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: None)
    res_no_fc = mod.check_cjk_fonts({})
    assert res_no_fc["ok"] is False and "fc-list" in res_no_fc["detail"]

    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: "/usr/bin/fc-list")
    monkeypatch.setattr(mod, "probe_command", lambda cmd, **kwargs: (True, "/usr/share/fonts/NotoSansCJK.ttc: Noto Sans CJK SC"))
    res_ok = mod.check_cjk_fonts({})
    assert res_ok["ok"] is True and "NotoSansCJK" in res_ok["detail"]

    monkeypatch.setattr(mod, "probe_command", lambda cmd, **kwargs: (True, "ok"))
    res_empty = mod.check_cjk_fonts({})
    assert res_empty["ok"] is False and "fonts-noto-cjk" in res_empty["detail"]


def test_install_system_tool_uv_macos_and_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    executed: list[list[str]] = []
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, **kwargs: executed.append(cmd))

    # uv on macOS with brew
    monkeypatch.setattr(mod.sys, "platform", "darwin")
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: "/opt/homebrew/bin/brew" if name == "brew" else None)
    mod.install_system_tool("uv", {})
    assert executed[-1] == ["brew", "install", "uv"]

    # uv on Windows
    monkeypatch.setattr(mod.sys, "platform", "win32")
    mod.install_system_tool("uv", {})
    assert executed[-1][0] == "powershell"

    # uv on Linux
    monkeypatch.setattr(mod.sys, "platform", "linux")
    mod.install_system_tool("uv", {})
    assert executed[-1][0] == "sh"

    # macOS brew install (new) and reinstall (broken existing binary)
    monkeypatch.setattr(mod.sys, "platform", "darwin")
    monkeypatch.setattr(mod, "probe_command", lambda cmd, **kw: (True, "v22.10.0"))
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: "/opt/homebrew/bin/brew" if name == "brew" else None)
    mod.install_system_tool("node", {})
    assert ["/opt/homebrew/bin/brew", "install", "node"] in executed

    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: f"/opt/homebrew/bin/{name}")
    mod.install_system_tool("node", {})
    assert executed[-1] == ["/opt/homebrew/bin/brew", "reinstall", "node"]

    # macOS missing brew raises RuntimeError
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: None)
    with pytest.raises(RuntimeError, match="Homebrew is required"):
        mod.install_system_tool("ffmpeg", {})

    # Windows winget install for node and ffmpeg, plus missing winget
    monkeypatch.setattr(mod.sys, "platform", "win32")
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: "C:\\winget.exe" if name == "winget" else None)
    mod.install_system_tool("node", {})
    assert "OpenJS.NodeJS.LTS" in executed[-1]
    mod.install_system_tool("ffmpeg", {})
    assert "Gyan.FFmpeg" in executed[-1]

    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: None)
    with pytest.raises(RuntimeError, match="winget not found"):
        mod.install_system_tool("node", {})


def test_warm_python_wheels_and_run_install_cmd(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    executed: list[list[str]] = []

    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: None)
    with pytest.raises(RuntimeError, match="uv must be installed"):
        mod.warm_python_wheels({})

    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: "/usr/bin/uv")
    monkeypatch.setattr(mod, "discover_plugin_project_dir", lambda workspace_dir=None: None)
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, **kwargs: executed.append(cmd))
    mod.warm_python_wheels({}, include_mcp=True)
    assert any("mcp" in arg for arg in executed[-1])
    assert "pytest" in executed[-1]

    mod.warm_python_wheels({}, include_mcp=False)
    assert not any("mcp" in arg for arg in executed[-1])
    assert "pytest" in executed[-1]


def test_run_install_cmd_success_and_failure() -> None:
    mod = _load_setup_mod()
    mod._run_install_cmd([sys.executable, "-c", "pass"], env={}, desc="noop")
    with pytest.raises(RuntimeError, match="exit code 7"):
        mod._run_install_cmd([sys.executable, "-c", "import sys; sys.exit(7)"], env={}, desc="fail7")


def test_setup_remotion_project_error_paths_and_skip_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    empty_proj = tmp_path / "no-pkg"
    with pytest.raises(RuntimeError, match="No package.json found"):
        mod.setup_remotion_project(empty_proj, env={}, starter_dir=None)

    proj = tmp_path / "has-pkg"
    proj.mkdir()
    (proj / "package.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: None)
    with pytest.raises(RuntimeError, match="npm not found"):
        mod.setup_remotion_project(proj, env={})

    executed: list[list[str]] = []
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: f"/usr/bin/{name}")
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, **kwargs: executed.append(cmd))
    mod.setup_remotion_project(proj, env={}, skip_browser=True)
    assert executed == [["/usr/bin/npm", "install"]]


def test_check_environment_missing_all_and_old_node(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_setup_mod()
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: None)
    monkeypatch.setattr(mod, "check_cjk_fonts", lambda env: {"ok": False, "detail": "missing"})

    report = mod.check_environment(include_mcp=True, check_python_wheels=True)
    assert report["ready"] is False
    assert set(["uv", "node", "npm", "ffmpeg", "ffprobe", "cjk_fonts", "python_wheels"]).issubset(set(report["missing"]))
    assert report["checks"]["python_wheels"]["detail"] == "uv unavailable"

    # Old Node < 18
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: f"/bin/{name}" if name == "node" else None)
    monkeypatch.setattr(mod, "probe_command", lambda cmd, **kwargs: (True, "v16.20.2"))
    report_old = mod.check_environment(check_python_wheels=False)
    assert report_old["checks"]["node"]["ok"] is False
    assert "Node >= 18 required" in report_old["checks"]["node"]["version"]


def test_format_human_report_and_main_error_path(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    mod = _load_setup_mod()
    text = mod.format_human_report(
        {
            "ready": False,
            "missing": ["remotion_project"],
            "hardware": {"platform": "linux", "arch": "x86_64", "hardwareAccelerationMode": "CPU / if-possible"},
            "checks": {
                "uv": {"ok": True, "version": "uv 0.5.0"},
                "remotion_project": {"ok": False, "hasPackageJson": True, "hasRemotionBin": True, "hasTscBin": True, "tscOk": False},
            },
        }
    )
    assert "MISSING: remotion_project" in text
    assert "[PASS] uv" in text
    assert "[FAIL] remotion_project" in text

    monkeypatch.setattr(mod, "run_setup", lambda args: (_ for _ in ()).throw(RuntimeError("simulated failure")))
    rc = mod.main(["--check-only"])
    assert rc == 1
    assert "simulated failure" in capsys.readouterr().err


def test_cli_e2e_check_only_json_and_report(tmp_path: Path) -> None:
    import subprocess

    report_path = tmp_path / "cli_report.json"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--check-only", "--skip-python-warmup", "--json", "--report", str(report_path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode in (0, 1)
    stdout_data = json.loads(proc.stdout)
    file_data = json.loads(report_path.read_text(encoding="utf-8"))
    assert stdout_data == file_data
    assert isinstance(stdout_data["ready"], bool)
    assert isinstance(stdout_data["missing"], list)
    assert "hardware" in stdout_data and "checks" in stdout_data
    for key in ("uv", "node", "npm", "ffmpeg", "ffprobe", "cjk_fonts"):
        assert key in stdout_data["checks"]


def test_check_remotion_skills_detects_installed_and_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_setup_mod()
    ws = tmp_path / "ws"
    fake_home = tmp_path / "home"
    ws.mkdir()
    fake_home.mkdir()
    monkeypatch.chdir(ws)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))

    missing = mod.check_remotion_skills(workspace_dir=ws)
    assert missing["ok"] is False
    assert "remotion-dev/skills" in missing["detail"]

    skill_md = ws / ".agents" / "skills" / "remotion-best-practices" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text("---\nname: remotion-best-practices\n---\n", encoding="utf-8")

    present = mod.check_remotion_skills(workspace_dir=ws)
    assert present["ok"] is True
    assert str(skill_md.parent) == present["path"]


def test_install_remotion_skills_invokes_npx_and_handles_missing_npx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_setup_mod()
    ran: list[tuple[list[str], Path | None]] = []

    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: None)
    with pytest.raises(RuntimeError, match="npx not found"):
        mod.install_remotion_skills({}, workspace_dir=tmp_path)

    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: "/fake/bin/npx" if name == "npx" else None)
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, *, env, cwd=None, desc: ran.append((cmd, cwd)))
    # Default is global (-g)
    mod.install_remotion_skills({}, workspace_dir=tmp_path)
    assert ran[-1] == (["/fake/bin/npx", "-y", "skills", "add", "remotion-dev/skills", "-g", "-y"], None)
    # Local workspace mode (global_install=False)
    mod.install_remotion_skills({}, workspace_dir=tmp_path, global_install=False)
    assert ran[-1] == (["/fake/bin/npx", "-y", "skills", "add", "remotion-dev/skills", "-y"], tmp_path)


def test_homebrew_env_disables_ask_and_auto_update_and_falls_back_to_node22(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_setup_mod()
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_find(name: str, env: dict[str, str], project_dir: Path | None = None) -> str | None:
        if name == "brew":
            return "/opt/homebrew/bin/brew"
        if name == "node":
            return "/opt/homebrew/bin/node"
        return None

    def fake_run(cmd: list[str], *, env: dict[str, str], cwd: Path | None = None, desc: str) -> None:
        calls.append((cmd, dict(env)))

    monkeypatch.setattr(mod, "find_executable", fake_find)
    monkeypatch.setattr(mod, "_run_install_cmd", fake_run)
    # Simulate node v26 still crashing with dyld error after brew reinstall node
    monkeypatch.setattr(mod, "probe_command", lambda cmd, **kw: (False, "dyld: Symbol not found: __ZN7simdutf"))

    mod.install_system_tool("node", {"PATH": "/opt/homebrew/bin", "HOMEBREW_ASK": "1"})

    assert calls[0][0] == ["/opt/homebrew/bin/brew", "reinstall", "node"]
    assert calls[0][1].get("HOMEBREW_NO_AUTO_UPDATE") == "1"
    assert "HOMEBREW_ASK" not in calls[0][1]
    assert [c[0] for c in calls[1:]] == [
        ["/opt/homebrew/bin/brew", "install", "node@22"],
        ["/opt/homebrew/bin/brew", "unlink", "node"],
        ["/opt/homebrew/bin/brew", "link", "--force", "--overwrite", "node@22"],
    ]


def test_check_environment_verifies_chrome_headless_shell_and_respects_skip_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_setup_mod()
    proj = tmp_path / "demo"
    bin_dir = proj / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    (proj / "package.json").write_text("{}", encoding="utf-8")
    (bin_dir / ("remotion.cmd" if sys.platform == "win32" else "remotion")).write_text("", encoding="utf-8")
    (bin_dir / ("tsc.cmd" if sys.platform == "win32" else "tsc")).write_text("", encoding="utf-8")

    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: f"/fake/{name}")
    monkeypatch.setattr(mod, "probe_command", lambda cmd, **kw: (True, "v22.24.0"))
    monkeypatch.setattr(mod, "check_cjk_fonts", lambda env: {"ok": True, "detail": "ok"})
    monkeypatch.setattr(mod, "check_remotion_skills", lambda workspace_dir=None: {"ok": True, "detail": "ok"})

    r_missing = mod.check_environment(project_dir=proj, check_python_wheels=False, check_browser=True)
    assert r_missing["checks"]["remotion_project"]["hasBrowser"] is False
    assert r_missing["checks"]["remotion_project"]["ok"] is False

    r_skipped = mod.check_environment(project_dir=proj, check_python_wheels=False, check_browser=False)
    assert r_skipped["checks"]["remotion_project"]["ok"] is True

    browser_dir = proj / "node_modules" / ".remotion" / "chrome-headless-shell" / "mac-arm64"
    browser_dir.mkdir(parents=True)
    (browser_dir / "chrome-headless-shell").write_text("bin", encoding="utf-8")

    r_present = mod.check_environment(project_dir=proj, check_python_wheels=False, check_browser=True)
    assert r_present["checks"]["remotion_project"]["hasBrowser"] is True
    assert r_present["checks"]["remotion_project"]["ok"] is True


def test_install_remotion_skills_global_flag_and_linux_single_apt_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_setup_mod()
    ran: list[list[str]] = []

    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: f"/usr/bin/{name}")
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, *, env, cwd=None, desc: ran.append(cmd))

    mod.install_remotion_skills({}, workspace_dir=tmp_path, global_install=True)
    assert ran[-1] == ["/usr/bin/npx", "-y", "skills", "add", "remotion-dev/skills", "-g", "-y"]

    # Linux apt-get update should only run once when apt_state is shared
    ran.clear()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(mod.os, "geteuid", lambda: 0, raising=False)
    apt_state = {"updated": False}
    mod.install_system_tool("node", {}, apt_state=apt_state)
    mod.install_system_tool("ffmpeg", {}, apt_state=apt_state)
    apt_updates = [c for c in ran if c[-1] == "update"]
    assert len(apt_updates) == 1


def test_discover_plugin_project_dir_and_warm_python_wheels_uses_uv_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_setup_mod()
    plugin_proj = mod.discover_plugin_project_dir()
    assert plugin_proj is not None
    assert (plugin_proj / "pyproject.toml").is_file()
    assert (plugin_proj / "uv.lock").is_file()

    ran: list[list[str]] = []
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: f"/usr/bin/{name}")
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, *, env, cwd=None, desc: ran.append(cmd))

    mod.warm_python_wheels({}, include_mcp=True)
    assert ran == [["/usr/bin/uv", "sync", "--project", str(plugin_proj), "--frozen"]]


def test_warm_python_wheels_falls_back_to_with_when_no_plugin_pyproject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_setup_mod()
    ran: list[list[str]] = []
    monkeypatch.setattr(mod, "discover_plugin_project_dir", lambda workspace_dir=None: None)
    monkeypatch.setattr(mod, "find_executable", lambda name, env, project_dir=None: f"/usr/bin/{name}")
    monkeypatch.setattr(mod, "_run_install_cmd", lambda cmd, *, env, cwd=None, desc: ran.append(cmd))

    mod.warm_python_wheels({}, include_mcp=True)
    assert len(ran) == 1
    assert ran[0][:4] == ["/usr/bin/uv", "run", "--python", mod.DEFAULT_PYTHON_SPEC]
    assert "--with" in ran[0]
