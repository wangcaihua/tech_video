from __future__ import annotations

import argparse
import io
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SKILL_ROOT = PLUGIN_ROOT / "skills" / "tech-video-production"
SCRIPTS_DIR = SKILL_ROOT / "scripts"
STAGE_GATE_PY = SCRIPTS_DIR / "stage_gate.py"
PIPELINE_COMMON_PY = SCRIPTS_DIR / "pipeline_common.py"


def _load_stage_gate(mod_name: str = "stage_gate_ut"):
    spec = importlib.util.spec_from_file_location(mod_name, str(STAGE_GATE_PY))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. cmd_knowledge
# ---------------------------------------------------------------------------
def test_cmd_knowledge_pass(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    src_file = tmp_path / "src" / "main.py"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("print('ok')\n", "utf-8")

    kb_path = tmp_path / "verified_knowledge.json"
    out_path = tmp_path / "report.json"
    kb_path.write_text(
        json.dumps(
            {
                "schemaVersion": "1.0",
                "topic": "Demo",
                "modules": [
                    {
                        "id": "m1",
                        "title": "Module 1",
                        "summary": "Summary 1",
                        "verifiedBy": "fact-verifier",
                        "evidence": [
                            {
                                "claim": "main prints ok",
                                "sourcePath": "src/main.py",
                                "lineRange": "1-1",
                                "verified": True,
                            }
                        ],
                    }
                ],
            }
        ),
        "utf-8",
    )

    args = argparse.Namespace(input=str(kb_path), repo_root=str(tmp_path), output=str(out_path))
    sg.cmd_knowledge(args)
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True
    assert report["verifiedClaims"] == 1
    assert report["errorCount"] == 0


def test_cmd_knowledge_missing_fields_and_unverified_and_missing_source(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    kb_path = tmp_path / "bad_knowledge.json"
    out_path = tmp_path / "report.json"
    kb_path.write_text(
        json.dumps(
            {
                "schemaVersion": "1.0",
                "topic": "",
                "modules": [
                    {
                        "id": "m1",
                        "title": "",
                        "summary": "Summary",
                        "evidence": [
                            {
                                "claim": "claim without locator",
                                "sourcePath": "does/not/exist.py",
                                "verified": False,
                            }
                        ],
                    }
                ],
            }
        ),
        "utf-8",
    )

    args = argparse.Namespace(input=str(kb_path), repo_root=str(tmp_path), output=str(out_path))
    with pytest.raises(SystemExit) as exc:
        sg.cmd_knowledge(args)
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is False
    issues = {e["issue"] for e in report["errors"]}
    assert "missing_required_field" in issues
    assert "missing_module_field" in issues
    assert "source_path_not_found" in issues
    assert "missing_locator" in issues
    assert "unverified_claim" in issues


# ---------------------------------------------------------------------------
# 2. cmd_storyboard
# ---------------------------------------------------------------------------
def _make_storyboard(shots: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    sb: dict[str, Any] = {
        "title": "UT Course",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "chapters": [{"id": "ch1", "index": 1, "title": "Intro", "color": "#3B82F6"}],
        "shots": shots,
    }
    sb.update(extra)
    return sb


def test_cmd_storyboard_rejects_path_traversal_shot_id(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb.json"
    out_path = tmp_path / "report.json"
    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "../../evil",
                        "chapterId": "ch1",
                        "title": "Bad Shot",
                        "template": "title-hero",
                        "templateProps": {"headline": "H", "subtitle": "S"},
                        "segments": [{"text": "这是一段正常长度的字幕。"}],
                    },
                    {
                        "id": "sub/dir",
                        "chapterId": "ch1",
                        "title": "Bad Shot 2",
                        "template": "title-hero",
                        "templateProps": {"headline": "H", "subtitle": "S"},
                        "segments": [{"text": "这是一段正常长度的字幕。"}],
                    },
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(args)
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    issues = [e["issue"] for e in report["errors"]]
    assert issues.count("invalid_shot_id") == 2


def test_cmd_storyboard_template_props_subtitle_polyphone_and_custom_ratio(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb.json"
    out_path = tmp_path / "report.json"
    long_text = "这是一句非常非常长的技术讲解字幕内容" * 5
    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Unknown template",
                        "template": "not-a-template",
                        "segments": [{"text": "这里包含调用和重复两个多音字。"}],
                    },
                    {
                        "id": "shot-02",
                        "chapterId": "ch1",
                        "title": "Missing templateProps key",
                        "template": "architecture-flow",
                        "templateProps": {"nodes": [{"id": "a"}]},
                        "segments": [{"text": long_text}],
                    },
                    {
                        "id": "shot-03",
                        "chapterId": "ch1",
                        "title": "Custom shot",
                        "template": "custom",
                        "segments": [{"text": "自定义镜头讲解。"}],
                    },
                ],
                styleDimensions={"canvas": "invalid-canvas"},
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=40.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(args)
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    err_issues = {e["issue"] for e in report["errors"]}
    warn_issues = {w["issue"] for w in report["warnings"]}
    assert "unknown_template" in err_issues
    assert "missing_template_prop_key" in err_issues
    assert "subtitle_too_long" in err_issues
    assert "unknown_style_dimension_value" in err_issues
    assert "high_custom_shot_ratio" in warn_issues


# ---------------------------------------------------------------------------
# 3. cmd_state (atomic write)
# ---------------------------------------------------------------------------
def test_cmd_state_atomic_write_and_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sg = _load_stage_gate()
    state_file = tmp_path / "pipeline_state.json"

    atomic_calls: list[Path] = []
    orig_atomic = sg.pc.atomic_write_json

    def _spy_atomic(path: Path, obj: Any, **kwargs: Any) -> None:
        atomic_calls.append(Path(path))
        orig_atomic(path, obj, **kwargs)

    monkeypatch.setattr(sg.pc, "atomic_write_json", _spy_atomic)

    sg.cmd_state(
        argparse.Namespace(
            file=str(state_file),
            project="demo-proj",
            mode="hitl",
            step=None,
            status="APPROVED",
            note="",
        )
    )
    assert state_file.is_file()
    assert state_file in atomic_calls
    data = json.loads(state_file.read_text("utf-8"))
    assert data["project"] == "demo-proj"
    assert data["steps"]["stage1_knowledge"]["status"] == "PENDING"

    sg.cmd_state(
        argparse.Namespace(
            file=str(state_file),
            project=None,
            mode="hitl",
            step="stage1_knowledge",
            status="APPROVED",
            note="verified",
        )
    )
    data2 = json.loads(state_file.read_text("utf-8"))
    assert data2["steps"]["stage1_knowledge"]["status"] == "APPROVED"
    assert data2["steps"]["stage1_knowledge"]["note"] == "verified"
    # No leftover .tmp files
    assert list(tmp_path.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# 4. cmd_doctor
# ---------------------------------------------------------------------------
def test_cmd_doctor_writes_report_and_handles_missing_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sg = _load_stage_gate()
    out_path = tmp_path / "doctor.json"

    # Pretend all required tools are missing
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    orig_is_file = Path.is_file

    def _fake_is_file(self: Path) -> bool:
        if str(self).startswith(("/opt/homebrew/bin/", "/usr/local/bin/")):
            return False
        return orig_is_file(self)

    monkeypatch.setattr(Path, "is_file", _fake_is_file)

    with pytest.raises(SystemExit) as exc:
        sg.cmd_doctor(argparse.Namespace(project_dir=None, output=str(out_path)))
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is False
    assert set(report["missingRequired"]) == {"uv", "node", "ffmpeg", "ffprobe"}


# ---------------------------------------------------------------------------
# 5. cmd_visual (timeouts, temp dir cleanup, shot.id traversal, worker fallback)
# ---------------------------------------------------------------------------
def _make_minimal_remotion_project(proj: Path) -> None:
    (proj / "src" / "data").mkdir(parents=True, exist_ok=True)
    (proj / "node_modules" / ".bin").mkdir(parents=True, exist_ok=True)
    (proj / "remotion.config.ts").write_text(
        "setChromiumOpenGlRenderer('angle'); setHardwareAcceleration('if-possible');\n",
        "utf-8",
    )
    (proj / "src" / "Root.tsx").write_text("export const Root = () => 'ShotRenderer';\n", "utf-8")
    for bin_name in ("tsc", "remotion"):
        b = proj / "node_modules" / ".bin" / bin_name
        b.write_text("#!/bin/sh\nexit 0\n", "utf-8")
        b.chmod(0o755)


def test_cmd_visual_cleans_temp_dirs_and_passes_timeouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sg = _load_stage_gate()
    proj = tmp_path / "proj"
    _make_minimal_remotion_project(proj)

    sb_path = proj / "src" / "data" / "storyboard.json"
    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Intro",
                        "template": "title-hero",
                        "templateProps": {"headline": "Hi", "subtitle": "There"},
                        "segments": [{"text": "欢迎来到测试课程。"}],
                    }
                ],
                styleDimensions={"canvas": "obsidian", "accent": "electric-blue"},
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    stills_dir = tmp_path / "stills"
    out_path = tmp_path / "visual_report.json"
    recorded_calls: list[dict[str, Any]] = []
    seen_props: list[dict[str, Any]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_calls.append({"cmd": cmd, "timeout": kwargs.get("timeout")})
        if "still" in cmd:
            # Find output PNG and props file
            for tok in cmd:
                if tok.startswith("--props="):
                    pf = Path(tok.split("=", 1)[1])
                    seen_props.append(json.loads(pf.read_text("utf-8")))
                elif tok.endswith(".png"):
                    Path(tok).write_bytes(b"\x89PNG\r\n\x1a\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    sg.cmd_visual(
        argparse.Namespace(
            project_dir=str(proj),
            storyboard=str(sb_path),
            composition="ShotRenderer",
            timeline="src/data/timeline.json",
            use_shot_renderer=True,
            capture_stills_dir=str(stills_dir),
            still_sample_step=1,
            output=str(out_path),
        )
    )

    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True
    assert len(report["stillsCaptured"]) >= 1

    # Verify all subprocess.run calls passed explicit timeouts
    assert len(recorded_calls) >= 3
    for call in recorded_calls:
        assert call["timeout"] is not None and call["timeout"] > 0, f"Missing timeout on {call['cmd']}"

    # Verify _lookdev_bundle and _mock_props do NOT pollute stills_dir
    assert not (stills_dir / "_lookdev_bundle").exists()
    assert not (stills_dir / "_mock_props").exists()

    # Verify styleDimensions forwarded into ShotRenderer mock props
    assert len(seen_props) >= 1
    assert seen_props[0]["streamContext"]["styleDimensions"] == {
        "canvas": "obsidian",
        "accent": "electric-blue",
    }


def test_cmd_visual_blocks_shot_id_traversal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sg = _load_stage_gate()
    proj = tmp_path / "proj"
    _make_minimal_remotion_project(proj)

    sb_path = proj / "src" / "data" / "storyboard.json"
    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "../escape",
                        "chapterId": "ch1",
                        "title": "Evil",
                        "template": "title-hero",
                        "templateProps": {"headline": "X", "subtitle": "Y"},
                        "segments": [{"text": "测试。"}],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    stills_dir = tmp_path / "stills"
    out_path = tmp_path / "visual_report.json"

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    with pytest.raises(SystemExit) as exc:
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(proj),
                storyboard=str(sb_path),
                composition="ShotRenderer",
                timeline="src/data/timeline.json",
                use_shot_renderer=True,
                capture_stills_dir=str(stills_dir),
                still_sample_step=1,
                output=str(out_path),
            )
        )
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    assert any(e["issue"] == "invalid_shot_id" for e in report["errors"])


# ---------------------------------------------------------------------------
# 6. load_style_profile (styles_dir injection + invalid name guard)
# ---------------------------------------------------------------------------
def test_load_style_profile_with_styles_dir_and_invalid_names(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    styles_dir = tmp_path / "styles"
    styles_dir.mkdir()
    profile_data = {"schemaVersion": "2.0", "name": "my-look", "dimensions": {"canvas": "obsidian"}}
    (styles_dir / "my-look.json").write_text(json.dumps(profile_data), "utf-8")

    loaded = sg.load_style_profile("my-look", styles_dir=styles_dir)
    assert loaded["name"] == "my-look"
    assert loaded["dimensions"]["canvas"] == "obsidian"

    for bad_name in ("../escape", "active_style", "!!!", "", "a" * 65):
        with pytest.raises(ValueError):
            sg.load_style_profile(bad_name, styles_dir=styles_dir)


# ---------------------------------------------------------------------------
# 7. create_studio_server hardening (daemon_threads, timeout, HTML cache)
# ---------------------------------------------------------------------------
def test_create_studio_server_hardening_and_html_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sg = _load_stage_gate()
    styles_dir = tmp_path / "styles"
    html_file = tmp_path / "app.html"
    html_file.write_text("<html><head></head><body>v1</body></html>", "utf-8")

    inject_calls = 0
    orig_inject = sg._inject_studio_token

    def _spy_inject(html_text: str, tok: str) -> bytes:
        nonlocal inject_calls
        inject_calls += 1
        return orig_inject(html_text, tok)

    monkeypatch.setattr(sg, "_inject_studio_token", _spy_inject)

    server, token = sg.create_studio_server(styles_dir=styles_dir, html_path=html_file, port=0)
    try:
        assert server.daemon_threads is True
        assert getattr(server.RequestHandlerClass, "timeout", None) == 15
        assert len(token) >= 16

        def _invoke_get(path: str = "/") -> tuple[int, str]:
            handler = object.__new__(server.RequestHandlerClass)
            handler.command = "GET"
            handler.path = path
            handler.server = server
            handler.headers = {"Host": f"127.0.0.1:{server.server_address[1]}"}
            buf = io.BytesIO()
            status_box: list[int] = []
            handler.wfile = buf
            handler.send_response = lambda code, _msg=None: status_box.append(code)
            handler.send_header = lambda _k, _v: None
            handler.end_headers = lambda: None
            handler.do_GET()
            return status_box[0], buf.getvalue().decode("utf-8")

        code1, body1 = _invoke_get("/")
        code1b, body1b = _invoke_get("/")
        assert code1 == 200 and code1b == 200
        assert token in body1
        assert "v1" in body1
        assert body1 == body1b
        assert inject_calls == 1, f"Expected cached HTML bytes (1 inject), got {inject_calls}"

        # Update HTML file and bump mtime deterministically with os.utime (no time.sleep)
        html_file.write_text("<html><head></head><body>v2-updated</body></html>", "utf-8")
        st = html_file.stat()
        os.utime(html_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        code2, body2 = _invoke_get("/")
        assert code2 == 200
        assert token in body2
        assert "v2-updated" in body2
        assert inject_calls == 2
    finally:
        server.server_close()


def test_cmd_visual_persistent_worker_reuse_and_cli_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sg = _load_stage_gate()
    proj = tmp_path / "proj"
    _make_minimal_remotion_project(proj)

    sb_path = proj / "src" / "data" / "storyboard.json"
    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Intro",
                        "template": "title-hero",
                        "templateProps": {"headline": "Hi", "subtitle": "There"},
                        "segments": [{"text": "欢迎来到测试课程。"}],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    stills_dir = tmp_path / "stills"
    out_path = tmp_path / "visual_report.json"

    worker_jobs: list[dict[str, Any]] = []

    class _FakeWorker:
        def __init__(self, node_bin: str, project_dir: Path, bundle_dir: Path, env: dict[str, str], recycle_every: int = 12):
            self.closed = False

        def run_job(self, payload: dict[str, Any]) -> dict[str, Any]:
            worker_jobs.append(payload)
            Path(payload["output"]).write_bytes(b"\x89PNG\r\n\x1a\n")
            return {"ok": True, "id": payload["id"], "output": payload["output"]}

        def close(self) -> None:
            self.closed = True

    class _FakeVP:
        PersistentRenderWorker = _FakeWorker

        @staticmethod
        def can_use_persistent_worker(project_dir: Path, extra_dirs: list[Path] | None = None) -> str:
            return "/usr/bin/node"

    monkeypatch.setattr(sg, "_import_render_worker_client", lambda: _FakeVP)

    cli_still_calls: list[list[str]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "still" in cmd:
            cli_still_calls.append(cmd)
            for tok in cmd:
                if tok.endswith(".png"):
                    Path(tok).write_bytes(b"\x89PNG\r\n\x1a\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    sg.cmd_visual(
        argparse.Namespace(
            project_dir=str(proj),
            storyboard=str(sb_path),
            composition="ShotRenderer",
            timeline="src/data/timeline.json",
            use_shot_renderer=True,
            capture_stills_dir=str(stills_dir),
            still_sample_step=1,
            output=str(out_path),
        )
    )
    assert len(worker_jobs) >= 1
    assert worker_jobs[0]["type"] == "still"
    assert len(cli_still_calls) == 0

    # Now test fallback when PersistentRenderWorker raises on init -> logs [WARN] and falls back to CLI
    class _FailingVP:
        @staticmethod
        def can_use_persistent_worker(project_dir: Path, extra_dirs: list[Path] | None = None) -> str:
            return "/usr/bin/node"

        class PersistentRenderWorker:
            def __init__(self, *a: Any, **kw: Any) -> None:
                raise RuntimeError("browser launch failed")

    monkeypatch.setattr(sg, "_import_render_worker_client", lambda: _FailingVP)
    stills_dir2 = tmp_path / "stills2"
    out_path2 = tmp_path / "visual_report2.json"
    sg.cmd_visual(
        argparse.Namespace(
            project_dir=str(proj),
            storyboard=str(sb_path),
            composition="ShotRenderer",
            timeline="src/data/timeline.json",
            use_shot_renderer=True,
            capture_stills_dir=str(stills_dir2),
            still_sample_step=1,
            output=str(out_path2),
        )
    )
    captured = capsys.readouterr()
    assert "[WARN]" in (captured.out + captured.err)
    assert len(cli_still_calls) >= 1


# ---------------------------------------------------------------------------
# 8. Detached execution without mcp/ (graceful degradation)
# ---------------------------------------------------------------------------
def test_stage_gate_imports_and_runs_detached_without_mcp(tmp_path: Path) -> None:
    detached_dir = tmp_path / "isolated_scripts"
    detached_dir.mkdir()
    shutil.copy2(STAGE_GATE_PY, detached_dir / "stage_gate.py")
    shutil.copy2(PIPELINE_COMMON_PY, detached_dir / "pipeline_common.py")
    shutil.copy2(SCRIPTS_DIR / "render_worker_client.py", detached_dir / "render_worker_client.py")
    shutil.copytree(SCRIPTS_DIR / "tvs_gate", detached_dir / "tvs_gate")

    state_file = tmp_path / "state.json"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run(
        [
            sys.executable,
            str(detached_dir / "stage_gate.py"),
            "state",
            "--file",
            str(state_file),
            "--project",
            "detached-demo",
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"Detached stage_gate failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert state_file.is_file()
    data = json.loads(state_file.read_text("utf-8"))
    assert data["project"] == "detached-demo"

    # [R-12] Detached mode still validates 13-dimension styleDimensions using embedded fallback
    sb_file = tmp_path / "sb_detached.json"
    sb_report = tmp_path / "sb_detached_report.json"
    sb_file.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Detached Style Check",
                        "template": "title-hero",
                        "templateProps": {"headline": "H", "subtitle": "S"},
                        "segments": [{"text": "脱离插件树仍然校验十三维风格。"}],
                    }
                ],
                styleDimensions={"canvas": "invalid-detached-canvas"},
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    proc2 = subprocess.run(
        [
            sys.executable,
            str(detached_dir / "stage_gate.py"),
            "storyboard",
            "--input",
            str(sb_file),
            "--output",
            str(sb_report),
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc2.returncode == 1
    rep2 = json.loads(sb_report.read_text("utf-8"))
    assert any(e["issue"] == "unknown_style_dimension_value" for e in rep2["errors"])


# ---------------------------------------------------------------------------
# 9. style_studio_app.html offline fallback CSS, touchcancel, case-insensitive name check
# ---------------------------------------------------------------------------
def test_style_studio_html_offline_fallback_and_ui_guards() -> None:
    html_path = PLUGIN_ROOT / "mcp" / "style_studio_app.html"
    html_text = html_path.read_text("utf-8")

    # Keeps Tailwind CDN script for online enhancement
    assert "tailwindcss.min.js" in html_text
    # Provides inline offline fallback layout classes inside <style>
    style_start = html_text.index("<style>")
    style_end = html_text.index("</style>", style_start)
    style_block = html_text[style_start:style_end]
    for token in (".hidden", ".flex", ".grid", ".aspect-video", "body"):
        assert token in style_block, f"Missing offline fallback rule for {token!r} in <style>"

    # cmpBtn handles touchcancel
    assert "touchcancel" in html_text

    # validateStyleNameClient checks reserved/preset names case-insensitively
    fn_start = html_text.index("function validateStyleNameClient")
    fn_end = html_text.index("function escapeHtml", fn_start)
    fn_body = html_text[fn_start:fn_end]
    assert ".toLowerCase()" in fn_body


# ---------------------------------------------------------------------------
# 10. Stage 2B Head Writer Continuity Pass (glossary, duplicate titles, continuityReviewed)
# ---------------------------------------------------------------------------
def test_cmd_storyboard_head_writer_continuity_checks(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_continuity.json"
    out_path = tmp_path / "report_continuity.json"

    board = {
        "title": "Multi-Chapter Course",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "chapters": [
            {"id": "ch1", "index": 1, "title": "Chapter 1", "color": "#3B82F6"},
            {"id": "ch2", "index": 2, "title": "Chapter 2", "color": "#10B981"},
        ],
        "glossary": {
            "大模型接口": "LLM Gateway",
            "Agent Runtime": ["运行时容器", "代理运行时"],
        },
        "shots": [
            {
                "id": "shot-01",
                "chapterId": "ch1",
                "title": "System Overview",
                "narrativeRole": "hook",
                "template": "title-hero",
                "templateProps": {"headline": "Overview", "subtitle": "Sub"},
                "segments": [{"text": "请求先进入大模型接口，再路由到后端服务。"}],
            },
            {
                "id": "shot-02",
                "chapterId": "ch2",
                "title": "System Overview",
                "narrativeRole": "mechanism",
                "template": "metric-dashboard",
                "templateProps": {"metrics": [{"label": "Latency", "value": "12ms"}]},
                "segments": [{"text": "代理运行时负责沙箱隔离与工具调用。"}],
            },
        ],
    }
    sb_path.write_text(json.dumps(board, ensure_ascii=False), "utf-8")

    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    sg.cmd_storyboard(args)
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True
    warn_issues = [w["issue"] for w in report["warnings"]]
    assert warn_issues.count("glossary_term_inconsistency") == 2
    assert "duplicate_shot_title" in warn_issues
    assert "missing_continuity_review" in warn_issues

    summary = report["continuitySummary"]
    assert summary["chapterCount"] == 2
    assert summary["continuityReviewed"] is False
    assert summary["glossaryWarnings"] == 2
    assert "System Overview" in summary["duplicateTitles"]


def test_cmd_storyboard_continuity_clean_when_reviewed_and_standard_terms(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_clean.json"
    out_path = tmp_path / "report_clean.json"

    board = {
        "title": "Clean Multi-Chapter Course",
        "fps": 30,
        "width": 1920,
        "height": 1080,
        "continuityReviewed": True,
        "chapters": [
            {"id": "ch1", "index": 1, "title": "Ch 1", "color": "#3B82F6"},
            {"id": "ch2", "index": 2, "title": "Ch 2", "color": "#10B981"},
        ],
        "glossary": {
            "GraphRAG": ["RAG"],
        },
        "shots": [
            {
                "id": "shot-01",
                "chapterId": "ch1",
                "title": "Intro",
                "template": "title-hero",
                "templateProps": {"headline": "Hi", "subtitle": "Sub"},
                "segments": [{"text": "今天我们一起深入拆解 GraphRAG 检索架构。"}],
            },
            {
                "id": "shot-02",
                "chapterId": "ch2",
                "title": "Details",
                "template": "metric-dashboard",
                "templateProps": {"metrics": [{"label": "QPS", "value": "10k"}]},
                "segments": [{"text": "吞吐量达到每秒一万次请求。"}],
            },
        ],
    }
    sb_path.write_text(json.dumps(board, ensure_ascii=False), "utf-8")
    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    sg.cmd_storyboard(args)
    report = json.loads(out_path.read_text("utf-8"))
    warn_issues = {w["issue"] for w in report["warnings"]}
    assert "glossary_term_inconsistency" not in warn_issues
    assert "duplicate_shot_title" not in warn_issues
    assert "missing_continuity_review" not in warn_issues
    assert report["continuitySummary"]["continuityReviewed"] is True
    assert report["continuitySummary"]["glossaryWarnings"] == 0
    assert report["continuitySummary"]["duplicateTitles"] == []


# ---------------------------------------------------------------------------
# 11. Audience Engagement & Pacing checks (narrativeRole, streaks, hook, fatigue)
# ---------------------------------------------------------------------------
def test_cmd_storyboard_pacing_warnings_and_summary(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_pacing.json"
    out_path = tmp_path / "report_pacing.json"

    # 5 shots: no opening hook, 3 consecutive code-walkthrough, 5 consecutive low-variation templates
    shots = [
        {
            "id": "shot-01",
            "chapterId": "ch1",
            "title": "Opening",
            "narrativeRole": "problem",
            "template": "title-hero",
            "templateProps": {"headline": "H", "subtitle": "S"},
            "segments": [{"text": "我们先看一个背景问题。"}],
        },
        {
            "id": "shot-02",
            "chapterId": "ch1",
            "title": "Code 1",
            "narrativeRole": "mechanism",
            "template": "code-walkthrough",
            "templateProps": {"filename": "a.go", "codeLines": ["line 1"]},
            "segments": [{"text": "第一段核心源码展示。"}],
        },
        {
            "id": "shot-03",
            "chapterId": "ch1",
            "title": "Code 2",
            "narrativeRole": "mechanism",
            "template": "code-walkthrough",
            "templateProps": {"filename": "b.go", "codeLines": ["line 2"]},
            "segments": [{"text": "第二段核心源码展示。"}],
        },
        {
            "id": "shot-04",
            "chapterId": "ch1",
            "title": "Code 3",
            "narrativeRole": "demo",
            "template": "code-walkthrough",
            "templateProps": {"filename": "c.go", "codeLines": ["line 3"]},
            "segments": [{"text": "第三段核心源码展示。"}],
        },
        {
            "id": "shot-05",
            "chapterId": "ch1",
            "title": "Arch 1",
            "narrativeRole": "payoff",
            "template": "architecture-flow",
            "templateProps": {"nodes": [{"id": "n1"}], "edges": [{"from": "n1", "to": "n1"}]},
            "segments": [{"text": "最后看一眼整体结构。"}],
        },
    ]
    sb_path.write_text(json.dumps(_make_storyboard(shots), ensure_ascii=False), "utf-8")
    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    sg.cmd_storyboard(args)
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True
    warn_issues = {w["issue"] for w in report["warnings"]}
    assert "missing_opening_hook" in warn_issues
    assert "monotonous_template_streak" in warn_issues
    assert "cognitive_fatigue_risk" in warn_issues

    pacing = report["pacingSummary"]
    assert pacing["hasOpeningHook"] is False
    assert pacing["maxSameTemplateStreak"] >= 3
    assert pacing["maxLowVariationStreak"] >= 5


def test_cmd_storyboard_rejects_invalid_narrative_role(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_bad_role.json"
    out_path = tmp_path / "report_bad_role.json"

    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Bad Role",
                        "narrativeRole": "tangent-invalid",
                        "template": "title-hero",
                        "templateProps": {"headline": "H", "subtitle": "S"},
                        "segments": [{"text": "测试非法叙事角色。"}],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(args)
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    assert any(e["issue"] == "invalid_narrative_role" for e in report["errors"])


# ---------------------------------------------------------------------------
# 12. A/V Sync Focus validation (explicit focus binding & mismatch gate)
# ---------------------------------------------------------------------------
def test_cmd_storyboard_rejects_missing_explicit_focus_when_counts_mismatch(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_mismatch.json"
    out_path = tmp_path / "report_mismatch.json"

    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Arch Mismatch",
                        "template": "architecture-flow",
                        "templateProps": {
                            "nodes": [{"id": "n1", "label": "A"}, {"id": "n2", "label": "B"}],
                            "edges": [{"from": "n1", "to": "n2"}],
                        },
                        "segments": [
                            {"text": "先整体介绍一下这段架构。"},
                            {"text": "请求先到达节点甲。"},
                            {"text": "然后转发给节点乙处理。"},
                        ],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(args)
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    assert any(e["issue"] == "av_sync_missing_explicit_focus" for e in report["errors"])
    assert report["avSyncSummary"]["syncErrors"] >= 1
    assert report["avSyncSummary"]["checkedInteractiveShots"] == 1


def test_cmd_storyboard_rejects_invalid_segment_focus(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_bad_focus.json"
    out_path = tmp_path / "report_bad_focus.json"

    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Bad Focus Targets",
                        "template": "architecture-flow",
                        "templateProps": {
                            "nodes": [{"id": "n1", "label": "A"}, {"id": "n2", "label": "B"}],
                            "edges": [{"from": "n1", "to": "n2"}],
                        },
                        "segments": [
                            {"text": "越界下标测试。", "focus": 5},
                            {"text": "不存在的节点测试。", "focus": "ghost"},
                            {"text": "空数组测试。", "focus": []},
                            {"text": "非法布尔值测试。", "focus": True},
                        ],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(args)
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    invalid_focus_errs = [e for e in report["errors"] if e["issue"] == "invalid_segment_focus"]
    assert len(invalid_focus_errs) == 4
    assert report["avSyncSummary"]["syncErrors"] == 4


def test_cmd_storyboard_explicit_focus_valid_and_unreferenced_warning(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_focus_ok.json"
    out_path = tmp_path / "report_focus_ok.json"

    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Valid Explicit Focus",
                        "template": "architecture-flow",
                        "templateProps": {
                            "nodes": [
                                {"id": "n1", "label": "A"},
                                {"id": "n2", "label": "B"},
                                {"id": "n3", "label": "C"},
                            ],
                            "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}],
                        },
                        "segments": [
                            {"text": "开场导语不剧透任何节点。", "focus": "none"},
                            {"text": "先看节点甲和节点乙的协作。", "focus": ["n1", 1]},
                        ],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    sg.cmd_storyboard(args)
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True
    assert report["avSyncSummary"]["explicitFocusShots"] == 1
    assert report["avSyncSummary"]["checkedInteractiveShots"] == 1
    assert report["avSyncSummary"]["syncErrors"] == 0
    assert report["avSyncSummary"]["unreferencedItemWarnings"] == 1
    assert any(w["issue"] == "av_sync_unreferenced_item" for w in report["warnings"])


def test_cmd_storyboard_always_requires_explicit_focus_for_arch_and_timeline_even_when_counts_equal(
    tmp_path: Path,
) -> None:
    """architecture-flow & timeline-sequence must require explicit focus when len(segs) >= 2 even if len(segs) == len(items)."""
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_equal_counts.json"
    out_path = tmp_path / "report_equal_counts.json"

    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Arch Equal Count No Focus",
                        "template": "architecture-flow",
                        "templateProps": {
                            "nodes": [{"id": "n1", "label": "A"}, {"id": "n2", "label": "B"}],
                            "edges": [{"from": "n1", "to": "n2"}],
                        },
                        "segments": [
                            {"text": "先看节点甲的职责。"},
                            {"text": "再看节点乙如何响应。"},
                        ],
                    },
                    {
                        "id": "shot-02",
                        "chapterId": "ch1",
                        "title": "Timeline Equal Count No Focus",
                        "template": "timeline-sequence",
                        "templateProps": {
                            "actors": ["Client", "Server"],
                            "steps": [
                                {"from": "Client", "to": "Server", "label": "REQ"},
                                {"from": "Server", "to": "Client", "label": "RES"},
                            ],
                        },
                        "segments": [
                            {"text": "客户端先发起请求。"},
                            {"text": "服务端随后返回响应。"},
                        ],
                    },
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(args)
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    missing_errs = [e for e in report["errors"] if e["issue"] == "av_sync_missing_explicit_focus"]
    assert len(missing_errs) == 2
    assert {e["scope"] for e in missing_errs} == {"shot-01", "shot-02"}
    assert report["avSyncSummary"]["syncErrors"] == 2


def test_cmd_storyboard_validates_code_walkthrough_and_data_chart_and_emits_av_sync_map(
    tmp_path: Path,
) -> None:
    """code-walkthrough (with highlightRanges) and data-chart (with categories) are checked and reported in avSyncMap."""
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_code_chart_map.json"
    out_path = tmp_path / "report_code_chart_map.json"

    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Code Walkthrough Explicit",
                        "template": "code-walkthrough",
                        "templateProps": {
                            "filename": "router.go",
                            "codeLines": ["line 1", "line 2", "line 3", "line 4"],
                            "highlightRanges": [[1, 2], [3, 4]],
                        },
                        "segments": [
                            {"text": "先交代这段路由代码的背景。", "focus": "none"},
                            {"text": "第一二行负责解析请求头。", "focus": 0},
                            {"text": "第三四行完成最终分发。", "focus": 1},
                        ],
                    },
                    {
                        "id": "shot-02",
                        "chapterId": "ch1",
                        "title": "Data Chart Explicit",
                        "template": "data-chart",
                        "templateProps": {
                            "chartType": "bar",
                            "categories": ["Baseline", "Optimized"],
                            "series": [{"name": "Latency", "values": [120, 35]}],
                        },
                        "segments": [
                            {"text": "先看基线与优化后的整体对比。", "focus": "all"},
                            {"text": "优化后的延迟下降超过七成。", "focus": 1},
                        ],
                    },
                    {
                        "id": "shot-03",
                        "chapterId": "ch1",
                        "title": "Simple Template Implicit OK",
                        "template": "summary-takeaways",
                        "templateProps": {"points": ["要点一", "要点二"]},
                        "segments": [
                            {"text": "第一条核心结论是零漂移。"},
                            {"text": "第二条核心结论是显式聚焦。"},
                        ],
                    },
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    sg.cmd_storyboard(args)
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True
    summary = report["avSyncSummary"]
    assert summary["checkedInteractiveShots"] == 3
    assert summary["explicitFocusShots"] == 2
    assert "avSyncMap" in summary
    sync_map = {entry["shotId"]: entry for entry in summary["avSyncMap"]}
    assert set(sync_map.keys()) == {"shot-01", "shot-02", "shot-03"}

    assert sync_map["shot-01"]["template"] == "code-walkthrough"
    assert sync_map["shot-01"]["itemCount"] == 2
    assert sync_map["shot-01"]["segmentCount"] == 3
    assert [b["syncMode"] for b in sync_map["shot-01"]["bindings"]] == [
        "narration-only",
        "linked",
        "linked",
    ]
    assert [b["focus"] for b in sync_map["shot-01"]["bindings"]] == ["none", 0, 1]
    assert all(b["textPreview"] for b in sync_map["shot-01"]["bindings"])

    assert sync_map["shot-02"]["template"] == "data-chart"
    assert [b["syncMode"] for b in sync_map["shot-02"]["bindings"]] == ["overview", "linked"]

    assert sync_map["shot-03"]["template"] == "summary-takeaways"
    assert [b["syncMode"] for b in sync_map["shot-03"]["bindings"]] == ["implicit", "implicit"]


def test_cmd_storyboard_rejects_code_walkthrough_and_data_chart_mismatch_without_focus(
    tmp_path: Path,
) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_code_chart_bad.json"
    out_path = tmp_path / "report_code_chart_bad.json"

    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Code Mismatch",
                        "template": "code-walkthrough",
                        "templateProps": {
                            "filename": "a.py",
                            "codeLines": ["x = 1", "y = 2"],
                            "highlightRanges": [[1, 1], [2, 2]],
                        },
                        "segments": [{"text": "只有一句但有两个高亮区间。"}],
                    },
                    {
                        "id": "shot-02",
                        "chapterId": "ch1",
                        "title": "Chart Mismatch",
                        "template": "data-chart",
                        "templateProps": {
                            "chartType": "bar",
                            "categories": ["A", "B", "C"],
                            "series": [{"name": "S", "values": [1, 2, 3]}],
                        },
                        "segments": [
                            {"text": "第一句讲解图表。"},
                            {"text": "第二句讲解图表。"},
                        ],
                    },
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    args = argparse.Namespace(
        input=str(sb_path),
        pronunciation_dict=None,
        require_templates=True,
        max_seg_units=50.0,
        max_custom_ratio=0.25,
        output=str(out_path),
    )
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(args)
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    missing_errs = [e for e in report["errors"] if e["issue"] == "av_sync_missing_explicit_focus"]
    assert {e["scope"] for e in missing_errs} == {"shot-01", "shot-02"}




def test_cmd_storyboard_catches_ttstext_mismatch_and_adjacent_duplicate_tts(tmp_path: Path) -> None:
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_dup.json"
    out_path = tmp_path / "gate_dup.json"
    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Off-by-one guard",
                        "template": "title-hero",
                        "templateProps": {"headline": "H", "subtitle": "S"},
                        "segments": [
                            {"text": "法则二：善用九十比十不对称，强模型控全局。"},
                            {
                                "text": "法则三：把上下文持有税压低二十三倍，插件才能复利。",
                                "ttsText": "法则二：善用九十比十不对称，强模型控全局。",
                            },
                        ],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(
            argparse.Namespace(
                input=str(sb_path),
                pronunciation_dict=None,
                require_templates=True,
                max_seg_units=50.0,
                max_custom_ratio=0.25,
                output=str(out_path),
            )
        )
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    issues = {e["issue"] for e in report["errors"]}
    assert "ttstext_text_mismatch" in issues
    assert "adjacent_duplicate_tts" in issues


# ---------------------------------------------------------------------------
# 13. Packet 2B TDD Regression & Security Tests (R-02, R-03, R-12, R-27, R-29, R-33, R-34, R-36, R-17)
# ---------------------------------------------------------------------------
def test_cmd_visual_uses_render_worker_client_without_video_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[R-02] cmd_visual must import pure-stdlib render_worker_client directly, never video_pipeline."""
    sg = _load_stage_gate()
    assert not hasattr(sg, "_try_import_video_pipeline"), "Legacy _try_import_video_pipeline should be removed"
    assert hasattr(sg, "_import_render_worker_client")

    proj = tmp_path / "proj"
    _make_minimal_remotion_project(proj)
    sb_path = proj / "src" / "data" / "storyboard.json"
    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Intro",
                        "template": "title-hero",
                        "templateProps": {"headline": "Hi", "subtitle": "There"},
                        "segments": [{"text": "欢迎来到测试课程。"}],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    worker_jobs: list[dict[str, Any]] = []

    class _FakeWorker:
        def __init__(self, node_bin: str, project_dir: Path, bundle_dir: Path, env: dict[str, str], recycle_every: int = 12):
            self.closed = False

        def run_job(self, payload: dict[str, Any]) -> dict[str, Any]:
            worker_jobs.append(payload)
            Path(payload["output"]).write_bytes(b"\x89PNG\r\n\x1a\n")
            return {"ok": True, "id": payload["id"], "output": payload["output"]}

        def close(self) -> None:
            self.closed = True

    class _FakeRWC:
        PersistentRenderWorker = _FakeWorker

        @staticmethod
        def can_use_persistent_worker(project_dir: Path, extra_dirs: list[Path] | None = None) -> str:
            return "/usr/bin/node"

    monkeypatch.setattr(sg, "_import_render_worker_client", lambda: _FakeRWC)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )

    stills_dir = tmp_path / "stills"
    out_path = tmp_path / "visual_report.json"
    sg.cmd_visual(
        argparse.Namespace(
            project_dir=str(proj),
            storyboard=str(sb_path),
            composition="ShotRenderer",
            timeline="src/data/timeline.json",
            use_shot_renderer=True,
            capture_stills_dir=str(stills_dir),
            still_sample_step=1,
            output=str(out_path),
        )
    )
    assert len(worker_jobs) >= 1
    assert worker_jobs[0]["type"] == "still"


def test_studio_http_get_enforces_host_and_security_headers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """[R-03] & [R-36] Studio HTTP do_GET enforces Host check (DNS Rebinding), security headers, and stderr 4xx logging."""
    sg = _load_stage_gate()
    styles_dir = tmp_path / "styles"
    html_file = tmp_path / "app.html"
    html_file.write_text("<html><head></head><body>ok</body></html>", "utf-8")

    server, _token = sg.create_studio_server(styles_dir=styles_dir, html_path=html_file, port=0)
    port = server.server_address[1]
    try:
        def _invoke(method: str, path: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
            handler = object.__new__(server.RequestHandlerClass)
            handler.command = method
            handler.path = path
            handler.server = server
            handler.headers = headers
            buf = io.BytesIO()
            status_box: list[int] = []
            resp_headers: dict[str, str] = {}
            handler.wfile = buf
            handler.send_response = lambda code, _msg=None: status_box.append(code)
            handler.send_header = lambda k, v: resp_headers.__setitem__(k.lower(), v)
            handler.end_headers = lambda: None
            getattr(handler, f"do_{method}")()
            return status_box[0], resp_headers, buf.getvalue()

        # Missing Host -> 403 invalid_host
        code, hdrs, raw = _invoke("GET", "/", {})
        assert code == 403
        assert json.loads(raw)["error"] == "invalid_host"
        assert hdrs.get("cache-control") == "no-store"
        assert hdrs.get("x-content-type-options") == "nosniff"
        err_log = capsys.readouterr().err
        assert "403" in err_log

        # Evil Host -> 403 invalid_host on /api/styles
        code, _, raw = _invoke("GET", "/api/styles", {"Host": "evil.example"})
        assert code == 403
        assert json.loads(raw)["error"] == "invalid_host"

        # Valid Host -> 200 with Cache-Control: no-store & X-Content-Type-Options: nosniff
        code, hdrs, raw = _invoke("GET", "/", {"Host": f"127.0.0.1:{port}"})
        assert code == 200
        assert hdrs.get("cache-control") == "no-store"
        assert hdrs.get("x-content-type-options") == "nosniff"

        code, hdrs, raw = _invoke("GET", "/api/styles", {"Host": f"localhost:{port}"})
        assert code == 200
        assert hdrs.get("cache-control") == "no-store"
        assert hdrs.get("x-content-type-options") == "nosniff"
    finally:
        server.server_close()


def test_cmd_storyboard_detached_style_dimensions_fail_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[R-12] Detached mode still validates 13 dims via schema/embedded fallback, and empty dims fails fast."""
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_dims.json"
    out_path = tmp_path / "report_dims.json"
    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Intro",
                        "template": "title-hero",
                        "templateProps": {"headline": "H", "subtitle": "S"},
                        "segments": [{"text": "这是一段正常的测试字幕。"}],
                    }
                ],
                styleDimensions={"canvas": "obsidian"},
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )

    monkeypatch.setattr(sg, "ALLOWED_STYLE_DIMENSIONS", {})
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(
            argparse.Namespace(
                input=str(sb_path),
                pronunciation_dict=None,
                require_templates=True,
                max_seg_units=50.0,
                max_custom_ratio=0.25,
                output=str(out_path),
            )
        )
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is False
    assert any(e["issue"] == "style_dimensions_schema_unavailable" for e in report["errors"])


def test_cmd_storyboard_rejects_duplicate_architecture_flow_node_ids(tmp_path: Path) -> None:
    """[R-27] architecture-flow nodes must have unique ids."""
    sg = _load_stage_gate()
    sb_path = tmp_path / "sb_dup_nodes.json"
    out_path = tmp_path / "report_dup_nodes.json"
    sb_path.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Dup Nodes",
                        "template": "architecture-flow",
                        "templateProps": {
                            "nodes": [
                                {"id": "gw", "label": "Gateway A"},
                                {"id": "gw", "label": "Gateway B"},
                            ],
                            "edges": [{"from": "gw", "to": "gw"}],
                        },
                        "segments": [{"text": "网关节点测试。", "focus": "all"}],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        sg.cmd_storyboard(
            argparse.Namespace(
                input=str(sb_path),
                pronunciation_dict=None,
                require_templates=True,
                max_seg_units=50.0,
                max_custom_ratio=0.25,
                output=str(out_path),
            )
        )
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    assert any(e["issue"] == "duplicate_node_id" for e in report["errors"])


def test_cmd_visual_rejects_non_positive_fps_and_handles_missing_chapter_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[R-29] cmd_visual guards against fps <= 0 and missing chapter fields."""
    sg = _load_stage_gate()
    proj = tmp_path / "proj"
    _make_minimal_remotion_project(proj)

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "still" in cmd:
            for tok in cmd:
                if tok.endswith(".png"):
                    Path(tok).write_bytes(b"\x89PNG\r\n\x1a\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    # Case 1: fps <= 0 -> error invalid_fps
    sb_bad_fps = proj / "src" / "data" / "sb_bad_fps.json"
    sb_bad_fps.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Zero FPS",
                        "template": "title-hero",
                        "templateProps": {"headline": "H", "subtitle": "S"},
                        "segments": [{"text": "测试零帧率防护。"}],
                    }
                ],
                fps=0,
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    out1 = tmp_path / "rep_bad_fps.json"
    with pytest.raises(SystemExit) as exc:
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(proj),
                storyboard=str(sb_bad_fps),
                composition="ShotRenderer",
                timeline="src/data/timeline.json",
                use_shot_renderer=True,
                capture_stills_dir=str(tmp_path / "stills1"),
                still_sample_step=1,
                output=str(out1),
            )
        )
    assert exc.value.code == 1
    rep1 = json.loads(out1.read_text("utf-8"))
    assert any(e["issue"] == "invalid_fps" for e in rep1["errors"])

    # Case 2: chapters with missing id/index/title -> no KeyError
    sb_sparse_ch = proj / "src" / "data" / "sb_sparse_ch.json"
    sb_sparse_ch.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Sparse Chapter",
                        "template": "title-hero",
                        "templateProps": {"headline": "H", "subtitle": "S"},
                        "segments": [{"text": "测试缺省章节字段防护。"}],
                    }
                ],
                chapters=[{}],
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    out2 = tmp_path / "rep_sparse_ch.json"
    sg.cmd_visual(
        argparse.Namespace(
            project_dir=str(proj),
            storyboard=str(sb_sparse_ch),
            composition="ShotRenderer",
            timeline="src/data/timeline.json",
            use_shot_renderer=True,
            capture_stills_dir=str(tmp_path / "stills2"),
            still_sample_step=1,
            output=str(out2),
        )
    )
    rep2 = json.loads(out2.read_text("utf-8"))
    assert rep2["passed"] is True


def test_cmd_init_uses_atomic_write_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[R-33] cmd_init writes storyboard.json atomically via pc.atomic_write_json."""
    sg = _load_stage_gate()
    proj = tmp_path / "new_proj"
    atomic_calls: list[Path] = []
    orig_atomic = sg.pc.atomic_write_json

    def _spy(path: Path, obj: Any, **kwargs: Any) -> None:
        atomic_calls.append(Path(path))
        orig_atomic(path, obj, **kwargs)

    monkeypatch.setattr(sg.pc, "atomic_write_json", _spy)
    sg.cmd_init(
        argparse.Namespace(
            project_dir=str(proj),
            title="Atomic Init",
            style_profile=None,
            theme="dark-tech",
            hud=None,
            subtitle=None,
            surface=None,
            typography=None,
            motion=None,
            background=None,
            accent=None,
            density=None,
            transition=None,
            chart_style=None,
            install=False,
        )
    )
    sb_path = proj / "src" / "data" / "storyboard.json"
    assert sb_path.is_file()
    assert sb_path in atomic_calls


def test_load_style_profile_security_guards(tmp_path: Path) -> None:
    """[R-34] load_style_profile blocks path traversal, non-.json files, and oversized files."""
    sg = _load_stage_gate()
    styles_dir = tmp_path / "styles"
    styles_dir.mkdir()

    # Non-JSON file that actually exists -> must be rejected
    txt_file = tmp_path / "secret.txt"
    txt_file.write_text('{"name": "secret"}', "utf-8")
    with pytest.raises(ValueError):
        sg.load_style_profile(str(txt_file), styles_dir=styles_dir)

    # Path traversal to an existing .json file -> must be rejected
    parent_json = tmp_path / "escape.json"
    parent_json.write_text('{"name": "escape"}', "utf-8")
    nested = tmp_path / "sub"
    nested.mkdir()
    traversal_ref = str(nested / ".." / "escape.json")
    with pytest.raises(ValueError):
        sg.load_style_profile(traversal_ref, styles_dir=styles_dir)

    # Oversized .json file -> must be rejected
    big_json = tmp_path / "huge.json"
    big_json.write_text('{"pad": "' + ("x" * (sg.MAX_STYLE_FILE_BYTES + 100)) + '"}', "utf-8")
    with pytest.raises(ValueError):
        sg.load_style_profile(str(big_json), styles_dir=styles_dir)

    # Valid .json file -> allowed
    ok_json = tmp_path / "ok.json"
    ok_json.write_text(json.dumps({"name": "ok-style", "dimensions": {"canvas": "obsidian"}}), "utf-8")
    loaded = sg.load_style_profile(str(ok_json), styles_dir=styles_dir)
    assert loaded["name"] == "ok-style"


def test_import_style_store_logs_warn_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """[R-36] _import_style_store logs [WARN] to stderr on import failure instead of swallowing."""
    sg = _load_stage_gate()
    fake_mcp = tmp_path / "fake_mcp"
    fake_mcp.mkdir()
    (fake_mcp / "style_store.py").write_text("raise RuntimeError('broken store')\n", "utf-8")
    monkeypatch.setattr(sg, "MCP_DIR", fake_mcp)
    monkeypatch.delitem(sys.modules, "style_store", raising=False)

    res = sg._import_style_store()
    assert res is None
    err = capsys.readouterr().err
    assert "[WARN] Failed to import style_store:" in err


def test_cmd_visual_rejects_offline_cdn_and_katex_violations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[R-17] cmd_visual catches external CDN font/stylesheet URLs and remote KaTeX CSS."""
    sg = _load_stage_gate()
    proj = tmp_path / "proj"
    _make_minimal_remotion_project(proj)
    (proj / "src" / "BadFonts.tsx").write_text(
        'export const url = "https://fonts.googleapis.com/css2?family=Inter";\n'
        'export const katex = "https://cdn.jsdelivr.net/npm/katex@0.16.0/dist/katex.min.css";\n',
        "utf-8",
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    out_path = tmp_path / "visual_offline_report.json"
    with pytest.raises(SystemExit) as exc:
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(proj),
                storyboard=None,
                composition="ShotRenderer",
                timeline="src/data/timeline.json",
                use_shot_renderer=False,
                capture_stills_dir=None,
                still_sample_step=3,
                output=str(out_path),
            )
        )
    assert exc.value.code == 1
    report = json.loads(out_path.read_text("utf-8"))
    assert any(e["issue"] == "offline_asset_violation" for e in report["errors"])


# ---------------------------------------------------------------------------
# 14. Comprehensive Branch & Coverage Tests (tvs_gate/* & stage_gate.main)
# ---------------------------------------------------------------------------
def test_common_schema_loaders_and_dict_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sg = _load_stage_gate()
    from tvs_gate import common as tvs_common

    # Missing mcp dir -> _import_style_store returns None & _require_style_store raises
    empty_mcp = tmp_path / "no_mcp"
    empty_mcp.mkdir()
    assert tvs_common._import_style_store(empty_mcp) is None
    with pytest.raises(RuntimeError, match="unavailable in detached mode"):
        tvs_common._require_style_store(empty_mcp)

    # load_allowed_style_dimensions: from valid schema JSON
    schema_ok = tmp_path / "dims.json"
    schema_ok.write_text(json.dumps({"validDimensions": {"canvas": ["obsidian"]}}), "utf-8")
    assert tvs_common.load_allowed_style_dimensions(None, schema_path=schema_ok) == {"canvas": {"obsidian"}}

    # load_allowed_style_dimensions: corrupt schema JSON -> warns & falls back to embedded 13 dims
    schema_bad = tmp_path / "bad_dims.json"
    schema_bad.write_text("{corrupt", "utf-8")
    dims_fallback = tvs_common.load_allowed_style_dimensions(None, schema_path=schema_bad)
    assert len(dims_fallback) == 13
    assert "[WARN] Failed to load style dimensions schema" in capsys.readouterr().err

    # load_allowed_style_dimensions: missing schema -> embedded 13 dims
    dims_missing = tvs_common.load_allowed_style_dimensions(None, schema_path=tmp_path / "missing.json")
    assert len(dims_missing) == 13

    # _import_render_worker_client failure path -> warns & returns None
    import builtins
    real_import = builtins.__import__

    def _fail_rwc(name: str, *a: Any, **kw: Any) -> Any:
        if name == "render_worker_client":
            raise ImportError("simulated rwc import error")
        return real_import(name, *a, **kw)

    monkeypatch.delitem(sys.modules, "render_worker_client", raising=False)
    monkeypatch.setattr(builtins, "__import__", _fail_rwc)
    assert tvs_common._import_render_worker_client() is None
    assert "[WARN] Failed to import render_worker_client:" in capsys.readouterr().err

    # load_dict_keys with extra_dict and inline_dict
    extra_d = tmp_path / "extra_dict.json"
    extra_d.write_text(json.dumps({"_comment": "ignore", "自定义词": "zi ding yi"}), "utf-8")
    keys = sg.load_dict_keys(str(extra_d), {"_meta": "x", "内联词": "nei lian"})
    assert "自定义词" in keys
    assert "内联词" in keys
    assert "_meta" not in keys


def test_scaffold_init_doctor_state_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sg = _load_stage_gate()

    # cmd_state unknown step -> ValueError
    state_file = tmp_path / "st.json"
    with pytest.raises(ValueError, match="Unknown state step"):
        sg.cmd_state(
            argparse.Namespace(
                file=str(state_file),
                project="p",
                mode="hitl",
                step="nonexistent_step",
                status="APPROVED",
                note="",
            )
        )

    # cmd_init missing starter dir -> FileNotFoundError
    monkeypatch.setattr(sg, "STARTER_DIR", tmp_path / "missing_starter")
    with pytest.raises(FileNotFoundError):
        sg.cmd_init(
            argparse.Namespace(
                project_dir=str(tmp_path / "p0"),
                title="T",
                style_profile=None,
                theme="dark-tech",
                hud=None, subtitle=None, surface=None, typography=None, motion=None,
                background=None, accent=None, density=None, transition=None, chart_style=None,
                install=False,
            )
        )

    # Restore starter dir; test legacy CLI flags + existing storyboard protection + --install
    monkeypatch.setattr(sg, "STARTER_DIR", SKILL_ROOT / "assets" / "remotion-starter")
    proj = tmp_path / "init_proj"
    sg.cmd_init(
        argparse.Namespace(
            project_dir=str(proj),
            title="Legacy Flags",
            style_profile=None,
            theme="dark-tech",
            hud="minimal",
            subtitle="pill",
            surface="glass",
            typography="editorial",
            motion="smooth",
            background="dots",
            accent="cool",
            density="compact",
            transition="fade",
            chart_style="curved",
            install=False,
        )
    )
    sb_path = proj / "src" / "data" / "storyboard.json"
    sb = json.loads(sb_path.read_text("utf-8"))
    assert sb["style"]["hud"] == "minimal"
    assert sb["style"]["chartStyle"] == "curved"

    # Re-running init must NOT overwrite existing storyboard.json
    sb_path.write_text(json.dumps({"title": "PRESERVED"}), "utf-8")
    npm_calls: list[list[str]] = []
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/npm" if n == "npm" else None)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: (npm_calls.append(cmd), subprocess.CompletedProcess(cmd, 0))[1],
    )
    sg.cmd_init(
        argparse.Namespace(
            project_dir=str(proj),
            title="Overwrite Attempt",
            style_profile=None,
            theme="dark-tech",
            hud=None, subtitle=None, surface=None, typography=None, motion=None,
            background=None, accent=None, density=None, transition=None, chart_style=None,
            install=True,
        )
    )
    assert json.loads(sb_path.read_text("utf-8"))["title"] == "PRESERVED"
    assert npm_calls == [["/usr/bin/npm", "install"]]

    # --install when npm is missing -> RuntimeError
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    with pytest.raises(RuntimeError, match="npm not found"):
        sg.cmd_init(
            argparse.Namespace(
                project_dir=str(proj),
                title="No NPM",
                style_profile=None,
                theme="dark-tech",
                hud=None, subtitle=None, surface=None, typography=None, motion=None,
                background=None, accent=None, density=None, transition=None, chart_style=None,
                install=True,
            )
        )

    # cmd_doctor happy path with local node_modules & @remotion/compositor-* ffmpeg/ffprobe
    doc_proj = tmp_path / "doc_proj"
    (doc_proj / "node_modules" / ".bin").mkdir(parents=True)
    comp_dir = doc_proj / "node_modules" / "@remotion" / "compositor-darwin-arm64"
    comp_dir.mkdir(parents=True)
    (doc_proj / "node_modules" / "@remotion" / "renderer").mkdir(parents=True)
    fake_uv = tmp_path / "uv"
    fake_uv.write_text("#!/bin/sh\n", "utf-8")
    for name in ("node", "npx"):
        (doc_proj / "node_modules" / ".bin" / name).write_text("#!/bin/sh\n", "utf-8")
    for name in ("ffmpeg", "ffprobe"):
        (comp_dir / name).write_text("#!/bin/sh\n", "utf-8")

    monkeypatch.setattr(shutil, "which", lambda n: str(fake_uv) if n == "uv" else None)
    orig_is_file = Path.is_file

    def _hide_sys_bins(self: Path) -> bool:
        if str(self).startswith(("/opt/homebrew/bin/", "/usr/local/bin/")):
            return False
        return orig_is_file(self)

    monkeypatch.setattr(Path, "is_file", _hide_sys_bins)
    capsys.readouterr()
    sg.cmd_doctor(argparse.Namespace(project_dir=str(doc_proj), output=None))
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["passed"] is True
    assert doc_out["checks"]["persistentWorkerReady"] is True
    assert doc_out["checks"]["ffmpeg"].endswith("ffmpeg")


def test_visual_error_branches_tsc_bundle_timeline_and_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sg = _load_stage_gate()

    # 1. Missing remotion.config.ts, missing Root.tsx, missing storyboard, tsc_not_found
    empty_proj = tmp_path / "empty_proj"
    empty_proj.mkdir()
    monkeypatch.setattr(shutil, "which", lambda _n: None)
    out1 = tmp_path / "rep1.json"
    with pytest.raises(SystemExit) as exc:
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(empty_proj),
                storyboard="missing.json",
                composition="ShotRenderer",
                timeline="src/data/timeline.json",
                use_shot_renderer=False,
                capture_stills_dir=None,
                still_sample_step=1,
                output=str(out1),
            )
        )
    assert exc.value.code == 1
    rep1 = json.loads(out1.read_text("utf-8"))
    err_issues1 = {e["issue"] for e in rep1["errors"]}
    warn_issues1 = {w["issue"] for w in rep1["warnings"]}
    assert {"missing_gpu_config", "missing_storyboard", "tsc_not_found"} <= err_issues1
    assert "missing_shot_renderer" in warn_issues1

    # 2. Warnings for missing ANGLE/hwaccel, unregistered custom shot, tsc_failed, KaTeX import
    proj2 = tmp_path / "proj2"
    _make_minimal_remotion_project(proj2)
    (proj2 / "remotion.config.ts").write_text("export default {};\n", "utf-8")
    (proj2 / "src" / "Math.tsx").write_text("import 'katex';\n", "utf-8")
    (proj2 / "src" / "MainVideo.tsx").write_text("// 'shot-custom': Comp\n", "utf-8")
    sb2 = proj2 / "src" / "data" / "storyboard.json"
    sb2.write_text(
        json.dumps(
            _make_storyboard(
                [
                    {
                        "id": "shot-custom",
                        "chapterId": "ch1",
                        "title": "Custom",
                        "template": "custom",
                        "segments": [{"text": "自定义镜头。"}],
                    }
                ]
            ),
            ensure_ascii=False,
        ),
        "utf-8",
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="TS error", stderr=""),
    )
    out2 = tmp_path / "rep2.json"
    with pytest.raises(SystemExit):
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(proj2),
                storyboard=str(sb2),
                composition="ShotRenderer",
                timeline="src/data/timeline.json",
                use_shot_renderer=False,
                capture_stills_dir=None,
                still_sample_step=1,
                output=str(out2),
            )
        )
    rep2 = json.loads(out2.read_text("utf-8"))
    assert {"unregistered_custom_shot", "tsc_failed", "offline_asset_violation"} <= {e["issue"] for e in rep2["errors"]}
    assert {"missing_angle_gl", "missing_hwaccel"} <= {w["issue"] for w in rep2["warnings"]}

    # 3. tsc timeout
    proj3 = tmp_path / "proj3"
    _make_minimal_remotion_project(proj3)

    def _tsc_timeout(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, 120)

    monkeypatch.setattr(subprocess, "run", _tsc_timeout)
    out3 = tmp_path / "rep3.json"
    with pytest.raises(SystemExit):
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(proj3),
                storyboard=None,
                composition="ShotRenderer",
                timeline="src/data/timeline.json",
                use_shot_renderer=False,
                capture_stills_dir=None,
                still_sample_step=1,
                output=str(out3),
            )
        )
    assert any(e["issue"] == "tsc_timeout" for e in json.loads(out3.read_text("utf-8"))["errors"])

    # 4. bundle failed & bundle timeout & missing timeline/storyboard
    def _bundle_fail(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if "bundle" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="webpack err")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _bundle_fail)
    out4 = tmp_path / "rep4.json"
    with pytest.raises(SystemExit):
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(proj3),
                storyboard=None,
                composition="ShotRenderer",
                timeline="src/data/timeline.json",
                use_shot_renderer=False,
                capture_stills_dir=str(tmp_path / "s4"),
                still_sample_step=1,
                output=str(out4),
            )
        )
    assert any(e["issue"] == "still_bundle_failed" for e in json.loads(out4.read_text("utf-8"))["errors"])

    def _bundle_timeout(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if "bundle" in cmd:
            raise subprocess.TimeoutExpired(cmd, 300)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _bundle_timeout)
    out5 = tmp_path / "rep5.json"
    with pytest.raises(SystemExit):
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(proj3),
                storyboard=None,
                composition="ShotRenderer",
                timeline="src/data/timeline.json",
                use_shot_renderer=False,
                capture_stills_dir=str(tmp_path / "s5"),
                still_sample_step=1,
                output=str(out5),
            )
        )
    assert any(e["issue"] == "still_bundle_timeout" for e in json.loads(out5.read_text("utf-8"))["errors"])

    # Missing timeline and no storyboard
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""))
    out6 = tmp_path / "rep6.json"
    with pytest.raises(SystemExit):
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(proj3),
                storyboard=None,
                composition="ShotRenderer",
                timeline="src/data/timeline.json",
                use_shot_renderer=False,
                capture_stills_dir=str(tmp_path / "s6"),
                still_sample_step=1,
                output=str(out6),
            )
        )
    assert any(e["issue"] == "missing_timeline_or_storyboard" for e in json.loads(out6.read_text("utf-8"))["errors"])

    # 5. Timeline mode still capture + worker job failure/crash fallback + CLI failure/timeout
    tl_path = proj3 / "src" / "data" / "timeline.json"
    tl_path.write_text(
        json.dumps(
            {
                "shots": [
                    {"id": "shot-01", "startFrame": 0, "durationInFrames": 60, "template": "title-hero"},
                    {"id": "shot-02", "startFrame": 60, "durationInFrames": 60, "template": "custom"},
                    {"id": "../bad", "startFrame": 120, "durationInFrames": 60, "template": "custom"},
                ]
            }
        ),
        "utf-8",
    )

    class _FlakyWorker:
        def __init__(self, *a: Any, **kw: Any) -> None:
            self.calls = 0

        def run_job(self, payload: dict[str, Any]) -> dict[str, Any]:
            self.calls += 1
            if self.calls == 1:
                return {"ok": False, "error": "render err"}
            raise RuntimeError("worker crash")

        def close(self) -> None:
            return

    class _FlakyRWC:
        PersistentRenderWorker = _FlakyWorker

        @staticmethod
        def can_use_persistent_worker(*a: Any, **kw: Any) -> str:
            return "/usr/bin/node"

    monkeypatch.setattr(sg, "_import_render_worker_client", lambda: _FlakyRWC)
    still_call_idx = 0

    def _still_cli_err(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        nonlocal still_call_idx
        if "still" in cmd:
            still_call_idx += 1
            if still_call_idx == 1:
                raise subprocess.TimeoutExpired(cmd, 120)
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="still failed")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _still_cli_err)
    out7 = tmp_path / "rep7.json"
    with pytest.raises(SystemExit):
        sg.cmd_visual(
            argparse.Namespace(
                project_dir=str(proj3),
                storyboard=None,
                composition="MainVideo",
                timeline="src/data/timeline.json",
                use_shot_renderer=False,
                capture_stills_dir=str(tmp_path / "s7"),
                still_sample_step=1,
                output=str(out7),
            )
        )
    rep7 = json.loads(out7.read_text("utf-8"))
    err7 = {e["issue"] for e in rep7["errors"]}
    assert "invalid_shot_id" in err7
    assert "still_capture_failed" in err7
    assert "[WARN]" in capsys.readouterr().err


def test_studio_http_edge_cases_and_cmd_studio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sg = _load_stage_gate()

    # _fallback_validate_style_name
    assert sg._fallback_validate_style_name("my-look")[0] == "my-look"
    assert sg._fallback_validate_style_name("!!!")[0] is None
    assert sg._fallback_validate_style_name("a" * 65)[0] is None
    assert sg._fallback_validate_style_name("active_style")[0] is None

    # _inject_studio_token without </head>
    raw_injected = sg._inject_studio_token("<body>hi</body>", "tok123")
    assert b"tok123" in raw_injected

    # load_style_profile: missing .json path, detached fallback, FileNotFoundError
    with pytest.raises(ValueError):
        sg.load_style_profile(str(tmp_path / "missing.json"))
    monkeypatch.setattr(sg, "_import_style_store", lambda: None)
    with pytest.raises(FileNotFoundError):
        sg.load_style_profile("nonexistent-look", styles_dir=tmp_path)

    # create_studio_server missing html -> FileNotFoundError
    with pytest.raises(FileNotFoundError):
        sg.create_studio_server(styles_dir=tmp_path / "st", html_path=tmp_path / "missing.html", port=0)

    # Restore _import_style_store for server tests
    sg2 = _load_stage_gate("stage_gate_ut_studio2")
    html_file = tmp_path / "app.html"
    html_file.write_text("<html><head></head><body>ok</body></html>", "utf-8")
    styles_dir = tmp_path / "styles2"
    server, token = sg2.create_studio_server(styles_dir=styles_dir, html_path=html_file, port=0)
    port = server.server_address[1]
    try:
        def _call(method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
            handler = object.__new__(server.RequestHandlerClass)
            handler.command = method
            handler.path = path
            handler.server = server
            hdrs = {"Host": f"127.0.0.1:{port}"}
            if headers:
                hdrs.update(headers)
            if body is not None:
                hdrs.setdefault("Content-Length", str(len(body)))
                handler.rfile = io.BytesIO(body)
            else:
                handler.rfile = io.BytesIO(b"")
            handler.headers = hdrs
            buf = io.BytesIO()
            status_box: list[int] = []
            handler.wfile = buf
            handler.send_response = lambda code, _msg=None: status_box.append(code)
            handler.send_header = lambda _k, _v: None
            handler.end_headers = lambda: None
            getattr(handler, f"do_{method}")()
            return status_box[0], json.loads(buf.getvalue().decode("utf-8"))

        auth_hdrs = {"X-Studio-Token": token, "Content-Type": "application/json"}
        # 404 paths
        assert _call("GET", "/unknown")[0] == 404
        assert _call("POST", "/unknown", b"{}", auth_hdrs)[0] == 404
        assert _call("DELETE", "/unknown", None, {"X-Studio-Token": token})[0] == 404
        # Bad host on POST and DELETE
        assert _call("POST", "/api/styles", b"{}", {"Host": "evil.example"})[0] == 403
        assert _call("DELETE", "/api/styles/foo", None, {"Host": "evil.example"})[0] == 403
        # POST /api/apply invalid name & invalid dimensions
        assert _call("POST", "/api/apply", json.dumps({"name": "active_style", "dimensions": {}}).encode(), auth_hdrs)[0] == 400
        assert _call("POST", "/api/apply", json.dumps({"name": "3b1b-theater", "dimensions": {"canvas": "bad"}}).encode(), auth_hdrs)[0] == 400
        # DELETE invalid name
        assert _call("DELETE", "/api/styles/active_style", None, {"X-Studio-Token": token})[0] == 400
    finally:
        server.server_close()

    # cmd_studio runs & handles KeyboardInterrupt cleanly
    opened_urls: list[str] = []

    class _FakeServer:
        server_address = ("127.0.0.1", 9999)
        closed = False

        def serve_forever(self) -> None:
            raise KeyboardInterrupt()

        def server_close(self) -> None:
            self.closed = True

    fake_srv = _FakeServer()
    monkeypatch.setattr(sg2, "create_studio_server", lambda **kw: (fake_srv, "tok"))
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda url: opened_urls.append(url))
    sg2.cmd_studio(argparse.Namespace(port=0, styles_dir=str(styles_dir), no_open=False))
    assert fake_srv.closed is True
    assert opened_urls == ["http://127.0.0.1:9999/"]


def test_validators_additional_branches(tmp_path: Path) -> None:
    sg = _load_stage_gate()

    # Missing knowledge / storyboard file -> FileNotFoundError
    with pytest.raises(FileNotFoundError):
        sg.cmd_knowledge(argparse.Namespace(input=str(tmp_path / "no.json"), repo_root=None, output=str(tmp_path / "o.json")))
    with pytest.raises(FileNotFoundError):
        sg.cmd_storyboard(
            argparse.Namespace(
                input=str(tmp_path / "no.json"),
                pronunciation_dict=None,
                require_templates=False,
                max_seg_units=50.0,
                max_custom_ratio=0.25,
                output=str(tmp_path / "o.json"),
            )
        )

    # Knowledge duplicate module id, missing claim & sourcePath
    kb = tmp_path / "kb2.json"
    kb_out = tmp_path / "kb2_out.json"
    kb.write_text(
        json.dumps(
            {
                "schemaVersion": "1.0",
                "topic": "T",
                "modules": [
                    {"id": "m1", "title": "A", "summary": "S", "evidence": [{"quote": "q", "verified": True}]},
                    {"id": "m1", "title": "B", "summary": "S", "evidence": [{"claim": "c", "sourcePath": "http://x", "quote": "q", "verified": True}]},
                ],
            }
        ),
        "utf-8",
    )
    with pytest.raises(SystemExit):
        sg.cmd_knowledge(argparse.Namespace(input=str(kb), repo_root=None, output=str(kb_out)))
    kb_issues = {e["issue"] for e in json.loads(kb_out.read_text("utf-8"))["errors"]}
    assert {"duplicate_module_id", "missing_claim", "missing_source_path"} <= kb_issues

    # Helper unit tests: _validate_single_focus_target & _parse_glossary_rules
    assert sg._validate_single_focus_target("node1", 2, {}, False)[0] is False
    assert sg._validate_single_focus_target(1.5, 2, {}, False)[0] is False
    assert sg._parse_glossary_rules("not-a-dict") == []
    assert sg._parse_glossary_rules({"_ignore": "x", "   ": "y", "Canon": [123, "alias1"]}) == [("alias1", "Canon")]

    # Storyboard: invalid header fields, duplicate shot id, missing title, invalid chapter,
    # missing template/props, empty segments, visualBeats mismatch, short seg, polyphone, near-dup TTS
    sb = tmp_path / "sb_all.json"
    sb_out = tmp_path / "sb_all_out.json"
    sb.write_text(
        json.dumps(
            {
                "title": "All Errors",
                "theme": "bad-theme",
                "style": "not-a-dict",
                "styleDimensions": "not-a-dict",
                "ttsProvider": "bad-provider",
                "chapters": [{"id": "ch1", "index": 1, "title": "C1"}],
                "shots": [
                    {
                        "id": "shot-01",
                        "chapterId": "ch-missing",
                        "title": "",
                        "segments": [],
                    },
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Dup ID & Props",
                        "template": "title-hero",
                        "templateProps": "not-a-dict",
                        "visualBeats": ["only-one"],
                        "segments": [
                            {"text": ""},
                            {"text": "短"},
                            {"text": "这里触发托管子多音字和重复检查。"},
                            {"text": "这是一个几乎完全相同的相邻字幕测试句子一"},
                            {"text": "这是一个几乎完全相同的相邻字幕测试句子二"},
                        ],
                    },
                    {
                        "id": "shot-03",
                        "chapterId": "ch1",
                        "title": "Focus List Bad",
                        "template": "summary-takeaways",
                        "templateProps": {"points": ["P1", "P2"]},
                        "segments": [
                            {"text": "列表里包含非法下标测试。", "focus": [0, 99]},
                        ],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        "utf-8",
    )
    with pytest.raises(SystemExit):
        sg.cmd_storyboard(
            argparse.Namespace(
                input=str(sb),
                pronunciation_dict=None,
                require_templates=True,
                max_seg_units=50.0,
                max_custom_ratio=0.25,
                output=str(sb_out),
            )
        )
    rep = json.loads(sb_out.read_text("utf-8"))
    errs = {e["issue"] for e in rep["errors"]}
    warns = {w["issue"] for w in rep["warnings"]}
    assert {
        "unknown_theme",
        "invalid_style",
        "invalid_style_dimensions",
        "unknown_tts_provider",
        "invalid_chapter_id",
        "missing_title",
        "missing_template",
        "empty_segments",
        "duplicate_shot_id",
        "missing_template_props",
        "empty_segment_text",
        "adjacent_duplicate_tts",
        "invalid_segment_focus",
    } <= errs
    assert {"visual_beats_count_mismatch", "very_short_segment", "unmapped_polyphone_candidate", "av_sync_unreferenced_item"} <= warns

    # Storyboard: style unknown key/value, styleDimensions unknown key, empty shots, legacy template
    sb2 = tmp_path / "sb_all2.json"
    sb2_out = tmp_path / "sb_all2_out.json"
    sb2.write_text(
        json.dumps(
            {
                "style": {"badAxis": "x", "hud": "badVal"},
                "styleDimensions": {"badDim": "x"},
                "shots": [],
            }
        ),
        "utf-8",
    )
    with pytest.raises(SystemExit):
        sg.cmd_storyboard(
            argparse.Namespace(
                input=str(sb2),
                pronunciation_dict=None,
                require_templates=False,
                max_seg_units=50.0,
                max_custom_ratio=0.25,
                output=str(sb2_out),
            )
        )
    errs2 = {e["issue"] for e in json.loads(sb2_out.read_text("utf-8"))["errors"]}
    assert {"empty_shots", "unknown_style_key", "unknown_style_value", "unknown_style_dimension_key"} <= errs2


def test_stage_gate_main_cli_dispatch_and_error_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sg = _load_stage_gate()
    called: list[str] = []
    for name in ("cmd_studio", "cmd_init", "cmd_doctor", "cmd_knowledge", "cmd_storyboard", "cmd_visual", "cmd_state"):
        monkeypatch.setattr(sg, name, lambda _args, _n=name: called.append(_n))

    sg.main(["studio", "--no-open"])
    sg.main(["init", "--project-dir", str(tmp_path)])
    sg.main(["doctor"])
    sg.main(["knowledge", "--input", "k.json", "--output", "o.json"])
    sg.main(["storyboard", "--input", "s.json", "--output", "o.json"])
    sg.main(["visual", "--project-dir", str(tmp_path), "--output", "o.json"])
    sg.main(["state", "--file", str(tmp_path / "st.json")])
    assert called == ["cmd_studio", "cmd_init", "cmd_doctor", "cmd_knowledge", "cmd_storyboard", "cmd_visual", "cmd_state"]

    # Exception in command prints [stage_gate] ERROR (<Type>): to stderr and exits 1
    monkeypatch.setattr(sg, "cmd_doctor", lambda _args: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.delenv("DEBUG", raising=False)
    with pytest.raises(SystemExit) as exc:
        sg.main(["doctor"])
    assert exc.value.code == 1
    err_out = capsys.readouterr().err
    assert "[stage_gate] ERROR (RuntimeError): boom" in err_out
    assert "Traceback" not in err_out

    # With DEBUG=1, traceback is also printed
    monkeypatch.setenv("DEBUG", "1")
    with pytest.raises(SystemExit) as exc2:
        sg.main(["doctor"])
    assert exc2.value.code == 1
    err_debug = capsys.readouterr().err
    assert "[stage_gate] ERROR (RuntimeError): boom" in err_debug
    assert "Traceback" in err_debug


# ---------------------------------------------------------------------------
# R-09: cmd_state locking & malformed state validation
# ---------------------------------------------------------------------------
def test_cmd_state_uses_file_lock_and_rejects_malformed_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import concurrent.futures

    sg = _load_stage_gate()
    state_file = tmp_path / "pipeline_state.json"

    lock_paths: list[Path] = []
    orig_lock = sg.pc.file_lock

    def _spy_lock(lock_path: Path, *args: Any, **kwargs: Any):
        lock_paths.append(Path(lock_path))
        return orig_lock(lock_path, *args, **kwargs)

    monkeypatch.setattr(sg.pc, "file_lock", _spy_lock)

    sg.cmd_state(
        argparse.Namespace(
            file=str(state_file),
            project="lock-proj",
            mode="hitl",
            step=None,
            status="APPROVED",
            note="",
        )
    )
    assert state_file.with_suffix(".lock") in lock_paths

    # Concurrent updates to different steps should not lose updates
    steps_to_update = ["stage1_knowledge", "stage2_storyboard", "stage3_visual", "stage4_render"]

    def _update(step_name: str) -> None:
        sg.cmd_state(
            argparse.Namespace(
                file=str(state_file),
                project=None,
                mode="hitl",
                step=step_name,
                status="APPROVED",
                note=f"done-{step_name}",
            )
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_update, steps_to_update))

    persisted = json.loads(state_file.read_text("utf-8"))
    for step_name in steps_to_update:
        assert persisted["steps"][step_name]["status"] == "APPROVED"

    # Malformed state files raise ValueError
    for bad_payload in ("[]", '"not-a-dict"', '{"project": "x"}', '{"steps": []}'):
        bad_file = tmp_path / "bad_state.json"
        bad_file.write_text(bad_payload, "utf-8")
        with pytest.raises(ValueError, match="Malformed"):
            sg.cmd_state(
                argparse.Namespace(
                    file=str(bad_file),
                    project=None,
                    mode="hitl",
                    step="stage1_knowledge",
                    status="APPROVED",
                    note="",
                )
            )


# ---------------------------------------------------------------------------
# R-11: Windows PATH (build_tool_env) & .cmd/.exe resolution
# ---------------------------------------------------------------------------
def test_cmd_visual_uses_build_tool_env_and_windows_cmd_bins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sg = _load_stage_gate()
    proj = tmp_path / "win_proj"
    (proj / "src" / "data").mkdir(parents=True)
    (proj / "node_modules" / ".bin").mkdir(parents=True)
    (proj / "remotion.config.ts").write_text(
        "setChromiumOpenGlRenderer('angle'); setHardwareAcceleration('if-possible');\n",
        "utf-8",
    )
    (proj / "src" / "Root.tsx").write_text("export const Root = () => 'ShotRenderer';\n", "utf-8")
    (proj / "node_modules" / ".bin" / "tsc.cmd").write_text("@echo off\r\nexit /b 0\r\n", "utf-8")
    (proj / "node_modules" / ".bin" / "remotion.cmd").write_text("@echo off\r\nexit /b 0\r\n", "utf-8")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PATH", "C:\\Windows\\System32")
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    env_calls: list[Path | None] = []
    orig_build_env = sg.pc.build_tool_env

    def _spy_build_env(project_dir: Path | None = None, base_env: dict[str, str] | None = None) -> dict[str, str]:
        env_calls.append(project_dir)
        return orig_build_env(project_dir, base_env)

    monkeypatch.setattr(sg.pc, "build_tool_env", _spy_build_env)

    recorded_cmds: list[list[str]] = []
    recorded_envs: list[dict[str, str]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_cmds.append(cmd)
        if "env" in kwargs and isinstance(kwargs["env"], dict):
            recorded_envs.append(kwargs["env"])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)

    out_path = tmp_path / "win_visual_report.json"
    sg.cmd_visual(
        argparse.Namespace(
            project_dir=str(proj),
            storyboard=None,
            composition="ShotRenderer",
            timeline="src/data/timeline.json",
            use_shot_renderer=False,
            capture_stills_dir=None,
            still_sample_step=1,
            output=str(out_path),
        )
    )
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True
    assert len(env_calls) == 1 and env_calls[0] == proj.resolve()
    assert len(recorded_cmds) == 1
    assert recorded_cmds[0][0].endswith("tsc.cmd")
    assert "/opt/homebrew/bin" not in recorded_envs[0].get("PATH", "")


def test_cmd_doctor_windows_exe_and_cmd_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sg = _load_stage_gate()
    proj = tmp_path / "win_doc_proj"
    (proj / "node_modules" / ".bin").mkdir(parents=True)
    comp_dir = proj / "node_modules" / "@remotion" / "compositor-win32-x64-msvc"
    comp_dir.mkdir(parents=True)
    (proj / "node_modules" / "@remotion" / "renderer").mkdir(parents=True)

    fake_uv = tmp_path / "uv.exe"
    fake_uv.write_text("exe", "utf-8")
    (proj / "node_modules" / ".bin" / "node.exe").write_text("exe", "utf-8")
    (proj / "node_modules" / ".bin" / "npx.cmd").write_text("cmd", "utf-8")
    (comp_dir / "ffmpeg.exe").write_text("exe", "utf-8")
    (comp_dir / "ffprobe.exe").write_text("exe", "utf-8")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(shutil, "which", lambda n: str(fake_uv) if n == "uv.exe" else None)

    capsys.readouterr()
    sg.cmd_doctor(argparse.Namespace(project_dir=str(proj), output=None))
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["passed"] is True
    assert doc_out["checks"]["uv"].endswith("uv.exe")
    assert doc_out["checks"]["node"].endswith("node.exe")
    assert doc_out["checks"]["npx"].endswith("npx.cmd")
    assert doc_out["checks"]["ffmpeg"].endswith("ffmpeg.exe")
    assert doc_out["checks"]["ffprobe"].endswith("ffprobe.exe")


# ---------------------------------------------------------------------------
# R-12: Malformed JSON schemas in cmd_knowledge & cmd_storyboard
# ---------------------------------------------------------------------------
def test_cmd_knowledge_malformed_json_schema_writes_report_without_crashing(tmp_path: Path) -> None:
    sg = _load_stage_gate()

    # 1. Root is a list instead of dict
    kb1 = tmp_path / "kb_list.json"
    out1 = tmp_path / "kb_list_out.json"
    kb1.write_text('["not", "an", "object"]', "utf-8")
    with pytest.raises(SystemExit) as exc1:
        sg.cmd_knowledge(argparse.Namespace(input=str(kb1), repo_root=None, output=str(out1)))
    assert exc1.value.code == 1
    rep1 = json.loads(out1.read_text("utf-8"))
    assert rep1["passed"] is False
    assert any(e["issue"] == "invalid_root_type" for e in rep1["errors"])

    # 2. Non-dict items in modules and evidence
    kb2 = tmp_path / "kb_bad_items.json"
    out2 = tmp_path / "kb_bad_items_out.json"
    kb2.write_text(
        json.dumps(
            {
                "schemaVersion": "1.0",
                "topic": "Malformed Items",
                "modules": [
                    "not-a-module-dict",
                    {
                        "id": "m1",
                        "title": "Valid Module",
                        "summary": "Summary",
                        "evidence": ["not-an-evidence-dict", 42],
                    },
                ],
            }
        ),
        "utf-8",
    )
    with pytest.raises(SystemExit) as exc2:
        sg.cmd_knowledge(argparse.Namespace(input=str(kb2), repo_root=None, output=str(out2)))
    assert exc2.value.code == 1
    rep2 = json.loads(out2.read_text("utf-8"))
    assert rep2["passed"] is False
    issues2 = {e["issue"] for e in rep2["errors"]}
    assert "invalid_module_type" in issues2
    assert "invalid_evidence_item_type" in issues2


def test_cmd_storyboard_malformed_json_schema_writes_report_without_crashing(tmp_path: Path) -> None:
    sg = _load_stage_gate()

    # 1. Root is a list instead of dict
    sb1 = tmp_path / "sb_list.json"
    out1 = tmp_path / "sb_list_out.json"
    sb1.write_text('["not", "a", "storyboard"]', "utf-8")
    with pytest.raises(SystemExit) as exc1:
        sg.cmd_storyboard(
            argparse.Namespace(
                input=str(sb1),
                pronunciation_dict=None,
                require_templates=False,
                max_seg_units=50.0,
                max_custom_ratio=0.25,
                output=str(out1),
            )
        )
    assert exc1.value.code == 1
    rep1 = json.loads(out1.read_text("utf-8"))
    assert rep1["passed"] is False
    assert any(e["issue"] == "invalid_root_type" for e in rep1["errors"])

    # 2. Non-dict items in shots and non-(str|dict) items in segments
    sb2 = tmp_path / "sb_bad_items.json"
    out2 = tmp_path / "sb_bad_items_out.json"
    sb2.write_text(
        json.dumps(
            {
                "title": "Malformed Shots",
                "chapters": [{"id": "ch1", "title": "Ch1"}],
                "shots": [
                    "not-a-shot-dict",
                    {
                        "id": "shot-01",
                        "chapterId": "ch1",
                        "title": "Has Bad Segment",
                        "template": "title-hero",
                        "templateProps": {"headline": "H", "subtitle": "S"},
                        "segments": [123, {"text": "这是一段正常的中文讲解字幕。"}],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        "utf-8",
    )
    with pytest.raises(SystemExit) as exc2:
        sg.cmd_storyboard(
            argparse.Namespace(
                input=str(sb2),
                pronunciation_dict=None,
                require_templates=True,
                max_seg_units=50.0,
                max_custom_ratio=0.25,
                output=str(out2),
            )
        )
    assert exc2.value.code == 1
    rep2 = json.loads(out2.read_text("utf-8"))
    assert rep2["passed"] is False
    issues2 = {e["issue"] for e in rep2["errors"]}
    assert "invalid_shot_type" in issues2
    assert "invalid_segment_type" in issues2


# ---------------------------------------------------------------------------
# R-28: Observability & error handling
# ---------------------------------------------------------------------------
def test_visual_offline_assets_warns_on_unicode_decode_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sg = _load_stage_gate()
    proj = tmp_path / "proj_bad_utf8"
    _make_minimal_remotion_project(proj)
    (proj / "src" / "corrupt.tsx").write_bytes(b"\xff\xfe\x00\x80invalid utf8")

    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    )

    out_path = tmp_path / "visual_utf8_report.json"
    sg.cmd_visual(
        argparse.Namespace(
            project_dir=str(proj),
            storyboard=None,
            composition="ShotRenderer",
            timeline="src/data/timeline.json",
            use_shot_renderer=False,
            capture_stills_dir=None,
            still_sample_step=1,
            output=str(out_path),
        )
    )
    report = json.loads(out_path.read_text("utf-8"))
    assert report["passed"] is True
    assert any(
        w["scope"].endswith("corrupt.tsx") and w["issue"] == "unreadable_source_file"
        for w in report["warnings"]
    )


def test_studio_http_read_json_body_distinguishes_oserror_from_invalid_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sg = _load_stage_gate()
    styles_dir = tmp_path / "styles"
    html_file = tmp_path / "app.html"
    html_file.write_text("<html><head></head><body>ok</body></html>", "utf-8")

    server, token = sg.create_studio_server(styles_dir=styles_dir, html_path=html_file, port=0)
    try:
        port = server.server_address[1]

        def _invoke_post(rfile_obj: Any, content_len: int) -> tuple[int, dict[str, Any]]:
            handler = object.__new__(server.RequestHandlerClass)
            handler.command = "POST"
            handler.path = "/api/styles"
            handler.server = server
            handler.headers = {
                "Host": f"127.0.0.1:{port}",
                "Origin": f"http://127.0.0.1:{port}",
                "X-Studio-Token": token,
                "Content-Type": "application/json",
                "Content-Length": str(content_len),
            }
            handler.rfile = rfile_obj
            buf = io.BytesIO()
            status_box: list[int] = []
            handler.wfile = buf
            handler.send_response = lambda code, _msg=None: status_box.append(code)
            handler.send_header = lambda _k, _v: None
            handler.end_headers = lambda: None
            handler.do_POST()
            return status_box[0], json.loads(buf.getvalue().decode("utf-8"))

        class _BrokenRFile:
            def read(self, _n: int) -> bytes:
                raise OSError("connection reset by peer")

        capsys.readouterr()
        code_io, body_io = _invoke_post(_BrokenRFile(), 16)
        err_io = capsys.readouterr().err
        assert code_io == 400
        assert body_io["error"] == "read_error"
        assert "WARN" in err_io

        code_json, body_json = _invoke_post(io.BytesIO(b"{invalid json"), 13)
        assert code_json == 400
        assert body_json["error"] == "invalid_json"
    finally:
        server.server_close()


def test_stage_gate_has_no_unused_shutil_or_subprocess_imports() -> None:
    sg = _load_stage_gate()
    assert not hasattr(sg, "shutil")
    assert not hasattr(sg, "subprocess")


def test_timeline_sequence_rejects_missing_from_to_label_and_unknown_actor(tmp_path: Path) -> None:
    """Gate 2 must reject timeline-sequence steps missing from/to/label or referencing unknown actors."""
    sb = {
        "title": "Bad Sequence Test",
        "chapters": [{"id": "ch1", "index": 1, "title": "Ch1"}],
        "shots": [
            {
                "id": "shot-01",
                "index": 1,
                "chapterId": "ch1",
                "title": "Bad Timeline Sequence",
                "narrativeRole": "hook",
                "template": "timeline-sequence",
                "templateProps": {
                    "actors": ["Client", "Server"],
                    "steps": [
                        {"title": "Wrong schema", "detail": "Missing from/to/label"},
                        {"from": "Client", "to": "GhostActor", "label": "Unknown target"},
                    ],
                },
                "segments": [
                    {"text": "第一句讲解。", "focus": 0},
                    {"text": "第二句讲解。", "focus": 1},
                ],
            }
        ],
    }
    sb_path = tmp_path / "storyboard.json"
    out_path = tmp_path / "gate_stage2.json"
    sb_path.write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")

    sg = _load_stage_gate()
    with pytest.raises(SystemExit) as exc_info:
        sg.main(["storyboard", "--input", str(sb_path), "--require-templates", "--output", str(out_path)])
    assert exc_info.value.code == 1
    rep = json.loads(out_path.read_text(encoding="utf-8"))
    issues = {e["issue"] for e in rep["errors"]}
    assert "timeline_sequence_invalid_step" in issues
    assert "timeline_sequence_unknown_actor" in issues
