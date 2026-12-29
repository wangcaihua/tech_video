#!/usr/bin/env python3
"""One-shot cross-platform dependency installer, cache pre-warmer, and preflight doctor
for Remotion 4.x + Tech Video Studio video production.

Zero third-party dependencies (pure Python 3 standard library).
Works across macOS (Apple Silicon / Intel), Linux, and Windows, and across any agent host
(Antigravity, Codex CLI, Trae, WorkBuddy, Claude Code).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

MIN_NODE_MAJOR = 18
DEFAULT_PYTHON_SPEC = "3.12"

AUDIO_PYTHON_DEPS: tuple[str, ...] = (
    "edge-tts>=7.0.0,<8.0.0",
    "miniaudio>=1.60,<2.0",
    "numpy>=2.0.0,<3.0.0",
    "scipy>=1.14.0,<2.0.0",
    "soundfile>=0.12.1,<1.0.0",
)
MCP_PYTHON_DEPS: tuple[str, ...] = ("mcp>=1.8.0,<2",)
TEST_PYTHON_DEPS: tuple[str, ...] = ("pytest",)

PROBE_TIMEOUT_SEC = 20
INSTALL_TIMEOUT_SEC = 600


def discover_plugin_project_dir(workspace_dir: Path | None = None) -> Path | None:
    """Locate the plugin directory containing pyproject.toml (+ uv.lock)."""
    here = Path(__file__).resolve()
    candidates: list[Path] = []
    if workspace_dir is not None:
        candidates.append(workspace_dir.expanduser().resolve() / "plugin")
    if len(here.parents) > 4:
        candidates.append(here.parents[4] / "plugin")
    if len(here.parents) > 3:
        candidates.append(here.parents[3])
    for cand in candidates:
        if (cand / "pyproject.toml").is_file():
            return cand
    return None


def discover_starter_dir(explicit: str | None = None) -> Path | None:
    """Locate assets/remotion-starter relative to this skill or an explicit override."""
    if explicit:
        p = Path(explicit).expanduser().resolve()
        return p if p.is_dir() else None
    here = Path(__file__).resolve()
    # Expected layouts:
    # 1. <plugin>/skills/remotion-env-setup/scripts/setup_remotion_env.py
    # 2. <repo>/.agents/skills/remotion-env-setup/scripts/setup_remotion_env.py
    candidates = [
        here.parents[2] / "tech-video-production" / "assets" / "remotion-starter",
        here.parents[1] / "assets" / "remotion-starter",
    ]
    if len(here.parents) > 4:
        candidates.append(
            here.parents[4] / "plugin" / "skills" / "tech-video-production" / "assets" / "remotion-starter"
        )
    for cand in candidates:
        if (cand / "package.json").is_file():
            return cand
    return None


def build_search_env(project_dir: Path | None = None) -> dict[str, str]:
    """Build an augmented PATH without breaking OS-native path separators."""
    env = os.environ.copy()
    home = Path.home()
    extra: list[str] = []
    if project_dir is not None:
        extra.append(str(project_dir / "node_modules" / ".bin"))
        extra.append(str(project_dir / "bin"))
    extra.append(str(home / ".local" / "bin"))
    extra.append(str(home / ".cargo" / "bin"))
    if sys.platform == "darwin":
        extra.extend(["/opt/homebrew/opt/node@22/bin", "/opt/homebrew/bin", "/usr/local/bin"])
    elif sys.platform != "win32":
        extra.extend(["/usr/local/bin", "/usr/bin"])
    current = env.get("PATH", "")
    parts = [p for p in extra if p]
    if current:
        parts.append(current)
    env["PATH"] = os.pathsep.join(parts)
    return env


def find_executable(name: str, env: dict[str, str], project_dir: Path | None = None) -> str | None:
    """Find executable via augmented PATH, plus Remotion compositor fallback for ffmpeg/ffprobe."""
    found = shutil.which(name, path=env.get("PATH"))
    if found:
        return found
    if project_dir is not None and name in {"ffmpeg", "ffprobe"}:
        comp_root = project_dir / "node_modules" / "@remotion"
        if comp_root.is_dir():
            exe = f"{name}.exe" if sys.platform == "win32" else name
            for cand in sorted(comp_root.glob(f"compositor-*/{exe}")):
                if cand.is_file():
                    return str(cand)
    return None


def probe_command(
    cmd: list[str],
    *,
    env: dict[str, str],
    cwd: Path | None = None,
    timeout: int = PROBE_TIMEOUT_SEC,
) -> tuple[bool, str]:
    """Run a version/health probe command and return (ok, single_line_summary)."""
    try:
        proc = subprocess.run(
            cmd,
            env=env,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    out = (proc.stdout or proc.stderr or "").strip().splitlines()
    first = out[0].strip() if out else ""
    if proc.returncode != 0:
        err_lines = (proc.stderr or proc.stdout or "").strip().splitlines()
        err = err_lines[0].strip() if err_lines else f"exit code {proc.returncode}"
        return False, err
    return True, first or "ok"


def parse_node_major(version_str: str) -> int | None:
    m = re.search(r"v?(\d+)\.\d+\.\d+", version_str or "")
    return int(m.group(1)) if m else None


def check_cjk_fonts(env: dict[str, str]) -> dict[str, Any]:
    """Verify CJK font availability (built-in on macOS/Windows; checked via fc-list on Linux)."""
    if sys.platform == "darwin":
        return {"ok": True, "detail": "macOS system CJK fonts available (PingFang SC)"}
    if sys.platform == "win32":
        return {"ok": True, "detail": "Windows system CJK fonts available (Microsoft YaHei)"}
    fc_list = find_executable("fc-list", env)
    if not fc_list:
        return {"ok": False, "detail": "fontconfig (fc-list) not found; cannot verify CJK fonts"}
    ok, out = probe_command([fc_list, ":lang=zh"], env=env)
    if ok and out and out != "ok":
        return {"ok": True, "detail": f"CJK font found: {out[:80]}"}
    return {"ok": False, "detail": "No Chinese (zh) font found via fc-list; install fonts-noto-cjk"}


def check_remotion_skills(workspace_dir: Path | None = None) -> dict[str, Any]:
    """Check whether official remotion-dev/skills (remotion-best-practices) are installed."""
    candidates: list[Path] = []
    if workspace_dir is not None:
        candidates.append(workspace_dir / ".agents" / "skills" / "remotion-best-practices" / "SKILL.md")
    candidates.append(Path.cwd() / ".agents" / "skills" / "remotion-best-practices" / "SKILL.md")
    candidates.append(Path.home() / ".agents" / "skills" / "remotion-best-practices" / "SKILL.md")
    seen: set[Path] = set()
    for cand in candidates:
        resolved = cand.expanduser()
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file():
            return {
                "ok": True,
                "path": str(resolved.parent),
                "detail": f"installed ({resolved.parent.parent})",
            }
    return {
        "ok": False,
        "path": None,
        "detail": "missing remotion-dev/skills (npx -y skills add remotion-dev/skills -y)",
    }


def check_environment(
    *,
    project_dir: Path | None = None,
    include_mcp: bool = True,
    check_python_wheels: bool = True,
    check_skills: bool = True,
    check_browser: bool = True,
    workspace_dir: Path | None = None,
) -> dict[str, Any]:
    """Run non-destructive environment diagnostics and return structured report."""
    env = build_search_env(project_dir)
    checks: dict[str, dict[str, Any]] = {}

    # 1. uv
    uv_bin = find_executable("uv", env)
    if uv_bin:
        ok, ver = probe_command([uv_bin, "--version"], env=env)
        checks["uv"] = {"ok": ok, "path": uv_bin, "version": ver}
    else:
        checks["uv"] = {"ok": False, "path": None, "version": "not found"}

    # 2. node (>= 18) & npm
    node_bin = find_executable("node", env, project_dir)
    if node_bin:
        ok, ver = probe_command([node_bin, "--version"], env=env)
        major = parse_node_major(ver) if ok else None
        node_ok = ok and major is not None and major >= MIN_NODE_MAJOR
        detail = ver if node_ok else (
            f"Node >= {MIN_NODE_MAJOR} required, found {ver}" if ok else f"broken node binary: {ver}"
        )
        checks["node"] = {"ok": node_ok, "path": node_bin, "version": detail, "major": major}
    else:
        checks["node"] = {"ok": False, "path": None, "version": "not found", "major": None}

    npm_bin = find_executable("npm", env, project_dir)
    if npm_bin:
        ok, ver = probe_command([npm_bin, "--version"], env=env)
        checks["npm"] = {"ok": ok, "path": npm_bin, "version": ver}
    else:
        checks["npm"] = {"ok": False, "path": None, "version": "not found"}

    # 3. ffmpeg & ffprobe
    for tool in ("ffmpeg", "ffprobe"):
        t_bin = find_executable(tool, env, project_dir)
        if t_bin:
            ok, ver = probe_command([t_bin, "-version"], env=env)
            checks[tool] = {"ok": ok, "path": t_bin, "version": ver}
        else:
            checks[tool] = {"ok": False, "path": None, "version": "not found"}

    # 4. CJK fonts
    checks["cjk_fonts"] = check_cjk_fonts(env)

    # 5. Python audio/DSP/MCP wheels via uv project (preferred) or uv cache fallback
    if check_python_wheels:
        if checks["uv"]["ok"]:
            plugin_project = discover_plugin_project_dir(workspace_dir=workspace_dir)
            imports = ["edge_tts", "miniaudio", "numpy", "scipy", "soundfile"] + (["mcp"] if include_mcp else []) + ["pytest"]
            if plugin_project is not None:
                cmd = [
                    uv_bin,
                    "run",
                    "--project",
                    str(plugin_project),
                    "--offline",
                    "python",
                    "-c",
                    f"import {', '.join(imports)}; print('wheels_ok')",
                ]
                ok, detail = probe_command(cmd, env=env, timeout=30)
                checks["python_wheels"] = {
                    "ok": ok and "wheels_ok" in detail,
                    "detail": (
                        f"synced & importable ({plugin_project / 'pyproject.toml'})"
                        if (ok and "wheels_ok" in detail)
                        else f"not synced in uv project ({detail})"
                    ),
                    "project": str(plugin_project),
                }
            else:
                deps = list(AUDIO_PYTHON_DEPS) + (list(MCP_PYTHON_DEPS) if include_mcp else []) + list(TEST_PYTHON_DEPS)
                cmd = [uv_bin, "run", "--offline", "--python", DEFAULT_PYTHON_SPEC]
                for dep in deps:
                    cmd.extend(["--with", dep])
                cmd.extend(["python", "-c", f"import {', '.join(imports)}; print('wheels_ok')"])
                ok, detail = probe_command(cmd, env=env, timeout=30)
                checks["python_wheels"] = {
                    "ok": ok and "wheels_ok" in detail,
                    "detail": "cached & importable" if (ok and "wheels_ok" in detail) else f"not warmed in uv cache ({detail})",
                    "deps": deps,
                }
        else:
            checks["python_wheels"] = {"ok": False, "detail": "uv unavailable", "deps": list(AUDIO_PYTHON_DEPS)}

    # 6. Official remotion-dev/skills (optional via --skip-skills)
    if check_skills:
        checks["remotion_skills"] = check_remotion_skills(workspace_dir=workspace_dir)

    # 7. Project Remotion deps (optional)
    if project_dir is not None:
        pkg_json = project_dir / "package.json"
        remotion_bin = project_dir / "node_modules" / ".bin" / ("remotion.cmd" if sys.platform == "win32" else "remotion")
        tsc_bin = project_dir / "node_modules" / ".bin" / ("tsc.cmd" if sys.platform == "win32" else "tsc")
        has_pkg = pkg_json.is_file()
        has_remotion = remotion_bin.is_file()
        has_tsc = tsc_bin.is_file()
        if has_tsc:
            tsc_ok, tsc_detail = probe_command([str(tsc_bin), "--noEmit"], env=env, cwd=project_dir)
        else:
            tsc_ok, tsc_detail = False, "tsc not found"
        browser_root = project_dir / "node_modules" / ".remotion" / "chrome-headless-shell"
        has_browser = browser_root.is_dir() and any(browser_root.rglob("*"))
        browser_ok = has_browser if check_browser else True
        checks["remotion_project"] = {
            "ok": has_pkg and has_remotion and has_tsc and tsc_ok and browser_ok,
            "projectDir": str(project_dir),
            "hasPackageJson": has_pkg,
            "hasRemotionBin": has_remotion,
            "hasTscBin": has_tsc,
            "tscOk": tsc_ok,
            "tscDetail": tsc_detail,
            "hasBrowser": has_browser,
        }

    # 7. GPU / hardware profile info (informational)
    is_apple_silicon = sys.platform == "darwin" and platform.machine().lower() in {"arm64", "aarch64"}
    hardware = {
        "platform": sys.platform,
        "arch": platform.machine(),
        "appleSiliconAcceleration": is_apple_silicon,
        "hardwareAccelerationMode": "VideoToolbox + Metal ANGLE" if is_apple_silicon else "CPU / if-possible",
    }

    missing = [k for k, v in checks.items() if not v.get("ok")]
    return {
        "ready": len(missing) == 0,
        "missing": missing,
        "hardware": hardware,
        "checks": checks,
    }


def _homebrew_noninteractive_env(env: dict[str, str]) -> dict[str, str]:
    """Return a copy of env with Homebrew auto-update and interactive [y/n] prompts disabled."""
    brew_env = dict(env)
    brew_env["HOMEBREW_NO_AUTO_UPDATE"] = "1"
    brew_env.pop("HOMEBREW_ASK", None)
    return brew_env


def _run_install_cmd(cmd: list[str], *, env: dict[str, str], cwd: Path | None = None, desc: str) -> None:
    print(f"[setup] {desc}: {' '.join(cmd)}", flush=True)
    proc = subprocess.run(
        cmd,
        env=env,
        cwd=str(cwd) if cwd else None,
        stdin=subprocess.DEVNULL,
        timeout=INSTALL_TIMEOUT_SEC,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Step failed ({desc}) with exit code {proc.returncode}")


def install_system_tool(
    tool: str,
    env: dict[str, str],
    *,
    apt_state: dict[str, bool] | None = None,
) -> None:
    """Install a missing system CLI tool using the native OS package manager."""
    if tool == "uv":
        if sys.platform == "darwin" and find_executable("brew", env):
            _run_install_cmd(
                ["brew", "install", "uv"],
                env=_homebrew_noninteractive_env(env),
                desc="Install uv via Homebrew",
            )
        elif sys.platform == "win32":
            _run_install_cmd(
                ["powershell", "-ExecutionPolicy", "ByPass", "-c", "irm https://astral.sh/uv/install.ps1 | iex"],
                env=env,
                desc="Install uv via Astral PowerShell installer",
            )
        else:
            _run_install_cmd(
                ["sh", "-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"],
                env=env,
                desc="Install uv via Astral shell installer",
            )
        return

    if sys.platform == "darwin":
        brew = find_executable("brew", env)
        if not brew:
            raise RuntimeError(
                f"Homebrew is required to auto-install '{tool}' on macOS. "
                "Install Homebrew from https://brew.sh or install Node.js / ffmpeg manually."
            )
        brew_env = _homebrew_noninteractive_env(env)
        pkg = "node" if tool in {"node", "npm"} else tool
        # Use reinstall when binary exists on disk but is broken (e.g. missing dylib)
        action = "reinstall" if find_executable(tool, env) else "install"
        _run_install_cmd([brew, action, pkg], env=brew_env, desc=f"Homebrew {action} {pkg}")
        if pkg == "node":
            node_bin = find_executable("node", brew_env)
            ok, detail = probe_command([node_bin, "--version"], env=brew_env) if node_bin else (False, "not found")
            if not ok:
                print(
                    f"[setup] Homebrew 'node' probe failed ({detail}); falling back to LTS node@22",
                    flush=True,
                )
                _run_install_cmd([brew, "install", "node@22"], env=brew_env, desc="Homebrew install node@22 (LTS fallback)")
                _run_install_cmd([brew, "unlink", "node"], env=brew_env, desc="Homebrew unlink broken node")
                _run_install_cmd(
                    [brew, "link", "--force", "--overwrite", "node@22"],
                    env=brew_env,
                    desc="Homebrew link node@22",
                )
        return

    if sys.platform == "win32":
        winget = find_executable("winget", env)
        if not winget:
            raise RuntimeError(f"winget not found; please install '{tool}' manually on Windows.")
        pkg_id = "OpenJS.NodeJS.LTS" if tool in {"node", "npm"} else "Gyan.FFmpeg"
        _run_install_cmd(
            [winget, "install", "--id", pkg_id, "--accept-source-agreements", "--accept-package-agreements"],
            env=env,
            desc=f"winget install {pkg_id}",
        )
        return

    # Linux (Debian/Ubuntu apt-get or Fedora/RHEL dnf)
    sudo_bin = find_executable("sudo", env)
    if getattr(os, "geteuid", lambda: 1000)() != 0 and sudo_bin:
        try:
            is_tty = bool(sys.stdin and sys.stdin.isatty())
        except Exception:
            is_tty = False
        sudo = [sudo_bin] if is_tty else [sudo_bin, "-n"]
    else:
        sudo = []
    apt = find_executable("apt-get", env)
    dnf = find_executable("dnf", env)
    if apt:
        pkg_map = {
            "node": ["nodejs", "npm"],
            "npm": ["nodejs", "npm"],
            "ffmpeg": ["ffmpeg"],
            "ffprobe": ["ffmpeg"],
            "cjk_fonts": ["fonts-noto-cjk", "fontconfig"],
        }
        pkgs = pkg_map[tool]
        if apt_state is None or not apt_state.get("updated"):
            _run_install_cmd([*sudo, apt, "update"], env=env, desc="apt-get update")
            if apt_state is not None:
                apt_state["updated"] = True
        _run_install_cmd([*sudo, apt, "install", "-y", *pkgs], env=env, desc=f"apt-get install {' '.join(pkgs)}")
        return
    if dnf:
        pkg_map = {
            "node": ["nodejs", "npm"],
            "npm": ["nodejs", "npm"],
            "ffmpeg": ["ffmpeg"],
            "ffprobe": ["ffmpeg"],
            "cjk_fonts": ["google-noto-sans-cjk-ttc-fonts", "fontconfig"],
        }
        pkgs = pkg_map[tool]
        _run_install_cmd([*sudo, dnf, "install", "-y", *pkgs], env=env, desc=f"dnf install {' '.join(pkgs)}")
        return
    raise RuntimeError(f"Unsupported Linux package manager; please install '{tool}' manually.")


def warm_python_wheels(env: dict[str, str], *, include_mcp: bool = True) -> None:
    """Sync plugin/pyproject.toml via uv (preferred) or fall back to pre-warming uv's global wheel cache."""
    uv_bin = find_executable("uv", env)
    if not uv_bin:
        raise RuntimeError("uv must be installed before warming Python wheels.")
    plugin_project = discover_plugin_project_dir()
    if plugin_project is not None:
        cmd = [uv_bin, "sync", "--project", str(plugin_project)]
        if (plugin_project / "uv.lock").is_file():
            cmd.append("--frozen")
        _run_install_cmd(cmd, env=env, desc=f"Sync uv project environment ({plugin_project / 'pyproject.toml'})")
        return
    deps = list(AUDIO_PYTHON_DEPS) + (list(MCP_PYTHON_DEPS) if include_mcp else []) + list(TEST_PYTHON_DEPS)
    imports = ["edge_tts", "miniaudio", "numpy", "scipy", "soundfile"] + (["mcp"] if include_mcp else []) + ["pytest"]
    cmd = [uv_bin, "run", "--python", DEFAULT_PYTHON_SPEC]
    for dep in deps:
        cmd.extend(["--with", dep])
    cmd.extend(["python", "-c", f"import {', '.join(imports)}; print('uv_wheels_ready')"])
    _run_install_cmd(cmd, env=env, desc="Pre-warm uv Python 3.12 + audio/DSP/MCP/pytest wheels")


def install_remotion_skills(
    env: dict[str, str],
    *,
    workspace_dir: Path | None = None,
    global_install: bool = True,
) -> None:
    """Install official remotion-dev/skills into ~/.agents/skills/ (default, -g) or workspace .agents/skills/."""
    npx_bin = find_executable("npx", env)
    if not npx_bin:
        raise RuntimeError("npx not found; install Node.js >= 18 before installing remotion-dev/skills.")
    cmd = [npx_bin, "-y", "skills", "add", "remotion-dev/skills"]
    if global_install:
        cmd.append("-g")
    cmd.append("-y")
    _run_install_cmd(
        cmd,
        env=env,
        cwd=None if global_install else workspace_dir,
        desc="Install official remotion-dev/skills" + (" (global)" if global_install else " (workspace)"),
    )


def setup_remotion_project(
    project_dir: Path,
    *,
    env: dict[str, str],
    starter_dir: Path | None = None,
    skip_browser: bool = False,
) -> None:
    """Scaffold remotion-starter if needed, run npm install, and pre-download Headless Chromium."""
    project_dir.mkdir(parents=True, exist_ok=True)
    if not (project_dir / "package.json").is_file():
        if starter_dir is None or not starter_dir.is_dir():
            raise RuntimeError(
                f"No package.json found in {project_dir} and remotion-starter template was not found. "
                "Pass --starter-dir explicitly or initialize package.json first."
            )
        print(f"[setup] Copying remotion-starter from {starter_dir} -> {project_dir}", flush=True)
        shutil.copytree(starter_dir, project_dir, dirs_exist_ok=True)

    npm_bin = find_executable("npm", env, project_dir)
    if not npm_bin:
        raise RuntimeError("npm not found; install Node.js >= 18 first.")
    _run_install_cmd([npm_bin, "install"], env=env, cwd=project_dir, desc="Install Remotion npm packages")

    if not skip_browser:
        remotion_bin = project_dir / "node_modules" / ".bin" / ("remotion.cmd" if sys.platform == "win32" else "remotion")
        browser_cmd = [str(remotion_bin), "browser", "ensure"] if remotion_bin.is_file() else [
            find_executable("npx", env, project_dir) or "npx", "remotion", "browser", "ensure"
        ]
        _run_install_cmd(browser_cmd, env=env, cwd=project_dir, desc="Download Remotion Headless Chromium")


def run_setup(args: argparse.Namespace) -> dict[str, Any]:
    """Execute check-only or full one-shot installation flow."""
    project_dir = Path(args.project_dir).expanduser().resolve() if args.project_dir else None
    workspace_dir = (
        Path(args.workspace_dir).expanduser().resolve()
        if getattr(args, "workspace_dir", None)
        else Path.cwd()
    )
    include_mcp = not args.skip_mcp
    check_wheels = not args.skip_python_warmup
    check_skills = not getattr(args, "skip_skills", False)
    check_browser = not getattr(args, "skip_browser", False)
    global_skills = not getattr(args, "local_skills", False)

    before = check_environment(
        project_dir=project_dir,
        include_mcp=include_mcp,
        check_python_wheels=check_wheels,
        check_skills=check_skills,
        check_browser=check_browser,
        workspace_dir=workspace_dir,
    )
    if args.check_only or not args.install:
        return before

    env = build_search_env(project_dir)
    apt_state: dict[str, bool] = {"updated": False}

    # 1. System tools
    if not before["checks"]["uv"]["ok"]:
        install_system_tool("uv", env, apt_state=apt_state)
        env = build_search_env(project_dir)
    if not before["checks"]["node"]["ok"] or not before["checks"]["npm"]["ok"]:
        install_system_tool("node", env, apt_state=apt_state)
        env = build_search_env(project_dir)
    if not before["checks"]["ffmpeg"]["ok"] or not before["checks"]["ffprobe"]["ok"]:
        install_system_tool("ffmpeg", env, apt_state=apt_state)
        env = build_search_env(project_dir)
    if sys.platform.startswith("linux") and not before["checks"]["cjk_fonts"]["ok"]:
        install_system_tool("cjk_fonts", env, apt_state=apt_state)

    # 2. Python wheels cache warmup
    if check_wheels and not before["checks"].get("python_wheels", {}).get("ok"):
        warm_python_wheels(env, include_mcp=include_mcp)

    # 3. Official remotion-dev/skills
    if check_skills and not before["checks"].get("remotion_skills", {}).get("ok"):
        install_remotion_skills(env, workspace_dir=workspace_dir, global_install=global_skills)

    # 4. Remotion project npm install + Headless Chromium
    if project_dir is not None:
        starter_dir = discover_starter_dir(args.starter_dir)
        setup_remotion_project(
            project_dir,
            env=env,
            starter_dir=starter_dir,
            skip_browser=args.skip_browser,
        )

    return check_environment(
        project_dir=project_dir,
        include_mcp=include_mcp,
        check_python_wheels=check_wheels,
        check_skills=check_skills,
        check_browser=check_browser,
        workspace_dir=workspace_dir,
    )


def format_human_report(report: dict[str, Any]) -> str:
    hw = report["hardware"]
    lines = [
        "=== Remotion & Tech Video Studio Environment Report ===",
        f"Platform : {hw['platform']} ({hw['arch']}) | Acceleration: {hw['hardwareAccelerationMode']}",
        f"Status   : {'READY' if report['ready'] else 'MISSING: ' + ', '.join(report['missing'])}",
        "",
    ]
    for name, info in report["checks"].items():
        mark = "PASS" if info.get("ok") else "FAIL"
        detail = info.get("version") or info.get("detail") or (
            f"pkg={info.get('hasPackageJson')} remotion={info.get('hasRemotionBin')} tsc={info.get('hasTscBin')} tscOk={info.get('tscOk')} browser={info.get('hasBrowser')}"
            if "hasPackageJson" in info else ""
        )
        lines.append(f"  [{mark}] {name:<18} {detail}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="One-shot dependency installer and preflight doctor for Remotion + Tech Video Studio."
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--check-only", action="store_true", help="Diagnose dependencies without installing.")
    mode.add_argument("--install", action="store_true", help="Install missing dependencies and pre-warm caches.")
    p.add_argument("--project-dir", help="Remotion project directory to scaffold/install npm + Chromium.")
    p.add_argument("--workspace-dir", help="Workspace root where .agents/skills/ lives (defaults to cwd).")
    p.add_argument("--starter-dir", help="Explicit path to remotion-starter template directory.")
    p.add_argument("--skip-python-warmup", action="store_true", help="Skip uv Python wheel cache pre-warming.")
    p.add_argument("--skip-browser", action="store_true", help="Skip `remotion browser ensure` Chromium download.")
    p.add_argument("--skip-mcp", action="store_true", help="Skip pre-warming the mcp Python package.")
    p.add_argument("--skip-skills", action="store_true", help="Skip installing official remotion-dev/skills.")
    skills_scope = p.add_mutually_exclusive_group()
    skills_scope.add_argument(
        "--global-skills",
        action="store_true",
        default=True,
        help="Install remotion-dev/skills globally (-g) into ~/.agents/skills/ (default).",
    )
    skills_scope.add_argument(
        "--local-skills",
        action="store_true",
        help="Install remotion-dev/skills into workspace .agents/skills/ instead of global ~/.agents/skills/.",
    )
    p.add_argument("--json", action="store_true", help="Print JSON report to stdout.")
    p.add_argument("--report", help="Write JSON report to a file.")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = run_setup(args)
    except Exception as exc:
        print(f"ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1

    if args.report:
        out_p = Path(args.report).expanduser().resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=f".{out_p.name}.", suffix=".tmp", dir=str(out_p.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, out_p)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_human_report(report))

    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
