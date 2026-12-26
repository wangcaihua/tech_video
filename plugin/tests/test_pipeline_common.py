"""Unit tests for shared pipeline_common utilities and StyleStore concurrency hardening."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "skills" / "tech-video-production" / "scripts"
MCP_DIR = PLUGIN_ROOT / "mcp"
for _d in (SCRIPTS_DIR, MCP_DIR):
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))

import style_store  # noqa: E402


# ---------------------------------------------------------------------------
# StyleStore TOCTOU cache & active_style caching / locking tests (P2-2)
# ---------------------------------------------------------------------------


def test_style_store_cache_epoch_prevents_toctou_resurrection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """If delete_style runs while list_custom_styles is reading a file, deleted item must not be cached back."""
    styles_dir = tmp_path / "styles"
    html_path = tmp_path / "app.html"
    html_path.write_text("<html></html>", "utf-8")
    store = style_store.StyleStore(styles_dir, html_path)

    dims = {k: sorted(v)[0] for k, v in style_store.VALID_DIMENSIONS.items()}
    dst, _ = store.save_style("race-style", dims)

    orig_read_text = Path.read_text

    def racing_read_text(self: Path, *args, **kwargs) -> str:
        content = orig_read_text(self, *args, **kwargs)
        if self == dst:
            # Simulate concurrent delete happening after stat/read before cache writeback
            store.delete_style("race-style")
        return content

    monkeypatch.setattr(Path, "read_text", racing_read_text)
    store.list_custom_styles()
    # After racing delete, the cache must NOT contain the deleted path
    assert dst not in store._style_cache


def test_style_store_read_active_style_uses_mtime_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    styles_dir = tmp_path / "styles"
    html_path = tmp_path / "app.html"
    html_path.write_text("<html></html>", "utf-8")
    store = style_store.StyleStore(styles_dir, html_path)

    proj = tmp_path / "proj"
    sb = proj / "src" / "data" / "storyboard.json"
    sb.parent.mkdir(parents=True)
    dims = {k: sorted(v)[0] for k, v in style_store.VALID_DIMENSIONS.items()}
    sb.write_text(json.dumps({"styleProfile": "cached-p", "styleDimensions": dims}), "utf-8")

    read_calls = 0
    orig_read_text = Path.read_text

    def counting_read(self: Path, *args, **kwargs) -> str:
        nonlocal read_calls
        if self == sb:
            read_calls += 1
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read)

    first = store.read_active_style(str(proj))
    second = store.read_active_style(str(proj))
    assert first is not None and second is not None
    assert first["name"] == "cached-p"
    assert second["name"] == "cached-p"
    assert read_calls == 1, f"Expected mtime cache hit on second read, got {read_calls} reads"


def test_style_store_apply_style_locks_active_style_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    styles_dir = tmp_path / "styles"
    html_path = tmp_path / "app.html"
    html_path.write_text("<html></html>", "utf-8")
    store = style_store.StyleStore(styles_dir, html_path)
    dims = {k: sorted(v)[0] for k, v in style_store.VALID_DIMENSIONS.items()}

    locked_paths: list[Path] = []
    orig_lock = style_store._file_lock

    from contextlib import contextmanager

    @contextmanager
    def tracking_lock(p: Path):
        locked_paths.append(p)
        with orig_lock(p):
            yield

    monkeypatch.setattr(style_store, "_file_lock", tracking_lock)
    res, err = store.apply_style("global-lock-test", dims)
    assert err is None and res is not None
    assert any("active_style" in p.name for p in locked_paths), f"Expected lock for active_style.json, got {locked_paths}"


# ---------------------------------------------------------------------------
# pipeline_common tests (P1-5, P1-7, P2-12)
# ---------------------------------------------------------------------------


def test_validate_shot_id_accepts_safe_and_rejects_traversal(tmp_path: Path) -> None:
    import pipeline_common  # noqa: PLC0415

    assert pipeline_common.validate_shot_id("s01") == "s01"
    assert pipeline_common.validate_shot_id("ch1_shot-02") == "ch1_shot-02"

    for bad in ("", "../evil", "a/b", "a\\b", "/etc/passwd", "s01.mp4", "a" * 65, "shot 1", "..", 123, None):
        with pytest.raises(ValueError):
            pipeline_common.validate_shot_id(bad)

    safe_path = pipeline_common.safe_child_path(tmp_path, "s01.mp4")
    assert safe_path == tmp_path.resolve() / "s01.mp4"
    with pytest.raises(ValueError):
        pipeline_common.safe_child_path(tmp_path, "../escape.mp4")


def test_atomic_write_helpers_and_failure_cleanup(tmp_path: Path) -> None:
    import pipeline_common  # noqa: PLC0415

    target = tmp_path / "sub" / "state.json"
    pipeline_common.atomic_write_json(target, {"ok": True, "n": 1})
    assert json.loads(target.read_text("utf-8")) == {"ok": True, "n": 1}

    # Verify existing file is untouched when os.replace raises
    with mock.patch("os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            pipeline_common.atomic_write_json(target, {"ok": False})
    assert json.loads(target.read_text("utf-8")) == {"ok": True, "n": 1}
    # No stray .tmp files left behind
    leftovers = list(target.parent.glob("*.tmp"))
    assert leftovers == []

    bin_target = tmp_path / "audio.bin"
    pipeline_common.atomic_write_bytes(bin_target, b"\x00\x01\x02")
    assert bin_target.read_bytes() == b"\x00\x01\x02"


def test_count_spoken_units_and_pronunciation_dict_and_lock(tmp_path: Path) -> None:
    import pipeline_common  # noqa: PLC0415

    assert pipeline_common.count_spoken_units("你好 world 123") == pytest.approx(4.5)
    assert pipeline_common.count_spoken_units("") == 0.0
    assert pipeline_common.count_spoken_units("", minimum=1.0) == 1.0

    dict_file = tmp_path / "dict.json"
    dict_file.write_text(json.dumps({"_comment": "ignore", "重做": " chóng zuò ", "行号": "háng hào"}), "utf-8")
    loaded = pipeline_common.load_pronunciation_dict(dict_file)
    assert loaded == {"重做": " chóng zuò ", "行号": "háng hào"}
    assert "_comment" not in loaded
    assert pipeline_common.load_pronunciation_dict(tmp_path / "missing.json") == {}

    non_dict = tmp_path / "list.json"
    non_dict.write_text('["not", "a", "dict"]', "utf-8")
    assert pipeline_common.load_pronunciation_dict(non_dict) == {}

    lock_file = tmp_path / "test.lock"
    with pipeline_common.file_lock(lock_file):
        assert lock_file.exists()


def test_file_lock_yields_handle_and_enforces_timeout(tmp_path: Path) -> None:
    """[R-05] file_lock must yield an open handle and raise TimeoutError on contention."""
    import fcntl  # noqa: PLC0415
    import pipeline_common  # noqa: PLC0415

    lock_file = tmp_path / "state.lock"
    with pipeline_common.file_lock(lock_file) as fh:
        assert fh is not None
        fh.seek(0)
        fh.truncate()
        fh.write("v1")
        fh.flush()

    with pipeline_common.file_lock(lock_file, timeout_sec=1.0) as fh:
        fh.seek(0)
        assert fh.read() == "v1"
        fh.seek(0)
        fh.truncate()
        fh.write("v2")
        fh.flush()

    assert lock_file.read_text("utf-8") == "v2"

    # Hold exclusive flock from an independent file descriptor to trigger TimeoutError
    with open(lock_file, "a+", encoding="utf-8") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            t0 = time.monotonic()
            with pytest.raises(TimeoutError):
                with pipeline_common.file_lock(lock_file, timeout_sec=0.12):
                    pass  # pragma: no cover
            elapsed = time.monotonic() - t0
            assert elapsed >= 0.08
        finally:
            fcntl.flock(holder.fileno(), fcntl.LOCK_UN)

    # Blocking mode (timeout_sec=None / <=0) waits until holder releases lock
    holder = open(lock_file, "a+", encoding="utf-8")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _release_later() -> None:
        time.sleep(0.08)
        fcntl.flock(holder.fileno(), fcntl.LOCK_UN)
        holder.close()

    t = threading.Thread(target=_release_later, daemon=True)
    t.start()
    with pipeline_common.file_lock(lock_file, timeout_sec=None) as fh:
        assert fh is not None
    t.join(timeout=2.0)


def test_find_bin_all_four_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[R-19] Cover extra_dirs, PATH, @remotion/compositor-* fallback, and FileNotFoundError."""
    import os  # noqa: PLC0415
    import stat  # noqa: PLC0415
    import pipeline_common  # noqa: PLC0415

    def _make_exec(p: Path) -> Path:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\nexit 0\n", "utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
        return p

    # 1. extra_dirs match
    extra_dir = tmp_path / "extra_bin"
    custom_tool = _make_exec(extra_dir / "my_custom_tool_xyz")
    assert pipeline_common.find_bin("my_custom_tool_xyz", extra_dirs=[str(extra_dir)]) == str(custom_tool)

    # 2. PATH match
    path_dir = tmp_path / "path_bin"
    path_tool = _make_exec(path_dir / "my_path_tool_xyz")
    monkeypatch.setenv("PATH", str(path_dir))
    assert pipeline_common.find_bin("my_path_tool_xyz") == str(path_tool)

    # 3. @remotion/compositor-* fallback for ffmpeg/ffprobe
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(pipeline_common, "DEFAULT_COMMON_BIN_DIRS", [])
    proj = tmp_path / "remotion_proj"
    comp_ffmpeg = _make_exec(proj / "node_modules" / "@remotion" / "compositor-darwin-arm64" / "ffmpeg")
    assert pipeline_common.find_bin("ffmpeg", project_dir=proj) == str(comp_ffmpeg)

    # 4. FileNotFoundError when absent everywhere
    with pytest.raises(FileNotFoundError, match="definitely_missing_bin_xyz"):
        pipeline_common.find_bin("definitely_missing_bin_xyz", extra_dirs=[""], project_dir=tmp_path)


def test_file_lock_windows_and_posix_error_filtering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[R-21] Only lock-contention errnos are retried; other OSErrors must re-raise immediately on Windows & POSIX."""
    import errno  # noqa: PLC0415
    import types  # noqa: PLC0415
    import pipeline_common  # noqa: PLC0415

    lock_file = tmp_path / "win.lock"

    # --- Simulate Windows (fcntl=None, msvcrt present) ---
    monkeypatch.setattr(pipeline_common, "fcntl", None)

    for fatal_errno in (errno.ENOSPC, errno.EBADF, errno.EIO):
        calls = 0

        def _fail_fatal(fd: int, mode: int, nbytes: int, _err: int = fatal_errno) -> None:
            nonlocal calls
            calls += 1
            raise OSError(_err, "fatal io error")

        fake_msvcrt = types.SimpleNamespace(LK_NBLCK=2, LK_LOCK=1, LK_UNLCK=0, locking=_fail_fatal)
        monkeypatch.setattr(pipeline_common, "msvcrt", fake_msvcrt)

        t0 = time.monotonic()
        with pytest.raises(OSError) as exc_info:
            with pipeline_common.file_lock(lock_file, timeout_sec=0.5):
                pass  # pragma: no cover
        elapsed = time.monotonic() - t0
        assert exc_info.value.errno == fatal_errno
        assert calls == 1, f"Fatal errno {fatal_errno} must not be retried, got {calls} calls"
        assert elapsed < 0.25, f"Fatal errno {fatal_errno} must fail immediately, took {elapsed:.2f}s"

    # Contention errnos on Windows MUST be retried and succeed once released
    for contention_errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK):
        attempts = 0

        def _contention_then_ok(fd: int, mode: int, nbytes: int, _err: int = contention_errno) -> None:
            nonlocal attempts
            if mode == 0:  # LK_UNLCK
                return
            attempts += 1
            if attempts < 3:
                raise OSError(_err, "lock contention")

        fake_msvcrt = types.SimpleNamespace(LK_NBLCK=2, LK_LOCK=1, LK_UNLCK=0, locking=_contention_then_ok)
        monkeypatch.setattr(pipeline_common, "msvcrt", fake_msvcrt)

        with pipeline_common.file_lock(lock_file, timeout_sec=1.0) as fh:
            assert fh is not None
        assert attempts == 3

    # Contention on Windows exceeding timeout_sec raises TimeoutError
    def _always_busy(fd: int, mode: int, nbytes: int) -> None:
        if mode != 0:
            raise OSError(errno.EACCES, "busy")

    monkeypatch.setattr(
        pipeline_common,
        "msvcrt",
        types.SimpleNamespace(LK_NBLCK=2, LK_LOCK=1, LK_UNLCK=0, locking=_always_busy),
    )
    with pytest.raises(TimeoutError):
        with pipeline_common.file_lock(lock_file, timeout_sec=0.05):
            pass  # pragma: no cover

    # --- Simulate POSIX (fcntl present) ---
    posix_calls = 0

    def _posix_enospc(fd: int, op: int) -> None:
        nonlocal posix_calls
        posix_calls += 1
        raise OSError(errno.ENOSPC, "no space")

    monkeypatch.setattr(
        pipeline_common,
        "fcntl",
        types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=_posix_enospc),
    )
    with pytest.raises(OSError) as exc_info:
        with pipeline_common.file_lock(lock_file, timeout_sec=0.5):
            pass  # pragma: no cover
    assert exc_info.value.errno == errno.ENOSPC
    assert posix_calls == 1

    deadlk_attempts = 0

    def _posix_deadlk_then_ok(fd: int, op: int) -> None:
        nonlocal deadlk_attempts
        if op == 8:  # LOCK_UN
            return
        deadlk_attempts += 1
        if deadlk_attempts < 2:
            raise OSError(errno.EDEADLK, "deadlock")

    monkeypatch.setattr(
        pipeline_common,
        "fcntl",
        types.SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=_posix_deadlk_then_ok),
    )
    with pipeline_common.file_lock(lock_file, timeout_sec=0.5) as fh:
        assert fh is not None
    assert deadlk_attempts == 2


def test_build_tool_env_cross_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[R-11] build_tool_env uses os.pathsep, includes project bin dirs, and scopes platform dirs."""
    import os  # noqa: PLC0415
    import pipeline_common  # noqa: PLC0415

    proj = tmp_path / "myproj"
    base = {"PATH": "/custom/bin", "KEEP_ME": "1"}

    # 1. macOS (darwin): adds /opt/homebrew/bin and /usr/local/bin
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "pathsep", ":")
    env_mac = pipeline_common.build_tool_env(project_dir=proj, base_env=base)
    assert env_mac["KEEP_ME"] == "1"
    assert base["PATH"] == "/custom/bin"  # must not mutate caller dict
    parts_mac = env_mac["PATH"].split(":")
    assert str(proj / "node_modules" / ".bin") in parts_mac
    assert str(proj / "bin") in parts_mac
    assert "/custom/bin" in parts_mac
    assert "/opt/homebrew/bin" in parts_mac
    assert "/usr/local/bin" in parts_mac

    # 2. Linux: adds /usr/local/bin, does NOT add /opt/homebrew/bin
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "pathsep", ":")
    env_linux = pipeline_common.build_tool_env(project_dir=None, base_env={"PATH": "/usr/bin"})
    parts_linux = env_linux["PATH"].split(":")
    assert "/usr/bin" in parts_linux
    assert "/usr/local/bin" in parts_linux
    assert "/opt/homebrew/bin" not in parts_linux

    # 3. Windows (win32): joins with ';', no /opt/homebrew/bin or /usr/local/bin
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "pathsep", ";")
    env_win = pipeline_common.build_tool_env(project_dir=proj, base_env={"PATH": r"C:\Windows\System32"})
    assert ";" in env_win["PATH"]
    parts_win = env_win["PATH"].split(";")
    assert str(proj / "node_modules" / ".bin") in parts_win
    assert str(proj / "bin") in parts_win
    assert r"C:\Windows\System32" in parts_win
    assert "/opt/homebrew/bin" not in parts_win
    assert "/usr/local/bin" not in parts_win


def test_find_bin_windows_exe_and_cmd_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[R-11] On win32, find_bin resolves compositor ffmpeg.exe/ffprobe.exe and node_modules/.bin/*.cmd|.exe."""
    import pipeline_common  # noqa: PLC0415

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(pipeline_common, "DEFAULT_COMMON_BIN_DIRS", [])

    proj = tmp_path / "win_proj"

    # 1. Compositor ffmpeg.exe & ffprobe.exe
    comp_dir = proj / "node_modules" / "@remotion" / "compositor-win32-x64-msvc"
    comp_dir.mkdir(parents=True)
    ffmpeg_exe = comp_dir / "ffmpeg.exe"
    ffprobe_exe = comp_dir / "ffprobe.exe"
    ffmpeg_exe.write_bytes(b"MZ")
    ffprobe_exe.write_bytes(b"MZ")

    assert pipeline_common.find_bin("ffmpeg", project_dir=proj) == str(ffmpeg_exe)
    assert pipeline_common.find_bin("ffprobe", project_dir=proj) == str(ffprobe_exe)

    # 2. node_modules/.bin/<name>.cmd and .exe (even when bare POSIX shim also exists)
    nm_bin = proj / "node_modules" / ".bin"
    nm_bin.mkdir(parents=True)
    (nm_bin / "remotion").write_text("#!/bin/sh\n", "utf-8")
    remotion_cmd = nm_bin / "remotion.cmd"
    remotion_cmd.write_text("@echo off\r\n", "utf-8")
    assert pipeline_common.find_bin("remotion", project_dir=proj) == str(remotion_cmd)

    tool_exe = nm_bin / "mytool.exe"
    tool_exe.write_bytes(b"MZ")
    assert pipeline_common.find_bin("mytool", project_dir=proj) == str(tool_exe)


# ---------------------------------------------------------------------------
# render_worker_client tests ([R-01], [R-02], [R-19])
# ---------------------------------------------------------------------------


def test_render_worker_client_is_pure_stdlib() -> None:
    """[R-02] render_worker_client must import cleanly using only Python stdlib + pipeline_common."""
    import subprocess  # noqa: PLC0415

    code = (
        f"import sys; sys.path.insert(0, {str(SCRIPTS_DIR)!r}); "
        "import render_worker_client as rwc; "
        "assert 'numpy' not in sys.modules; "
        "assert 'scipy' not in sys.modules; "
        "assert 'voiceover_master' not in sys.modules; "
        "assert rwc.WORKER_HANDSHAKE_TIMEOUT_SEC > 0; "
        "assert rwc.WORKER_JOB_TIMEOUT_SEC > 0"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"Pure stdlib check failed:\n{proc.stderr}"


def test_find_remotion_cmd_and_can_use_persistent_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[R-02] Verify find_remotion_cmd and can_use_persistent_worker discovery paths."""
    import stat  # noqa: PLC0415
    import pipeline_common  # noqa: PLC0415
    import render_worker_client as rwc  # noqa: PLC0415

    proj = tmp_path / "proj"
    proj.mkdir()

    # Direct node_modules/.bin/remotion
    direct = proj / "node_modules" / ".bin" / "remotion"
    direct.parent.mkdir(parents=True)
    direct.write_text("#!/bin/sh\n", "utf-8")
    assert rwc.find_remotion_cmd(proj) == [str(direct)]

    # Fallback to npx when direct binary absent
    direct.unlink()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    npx_bin = bin_dir / "npx"
    npx_bin.write_text("#!/bin/sh\n", "utf-8")
    npx_bin.chmod(npx_bin.stat().st_mode | stat.S_IXUSR)
    assert rwc.find_remotion_cmd(proj, extra_dirs=[bin_dir]) == [str(npx_bin), "remotion"]

    # RuntimeError when neither direct nor npx exists
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(pipeline_common, "DEFAULT_COMMON_BIN_DIRS", [])
    with pytest.raises(RuntimeError):
        rwc.find_remotion_cmd(proj)

    # can_use_persistent_worker: missing renderer dir -> None
    assert rwc.can_use_persistent_worker(proj) is None

    # Create renderer dir + fake node binary
    (proj / "node_modules" / "@remotion" / "renderer").mkdir(parents=True)
    assert rwc.can_use_persistent_worker(proj) is None  # node still not in PATH

    node_bin = bin_dir / "node"
    node_bin.write_text("#!/bin/sh\n", "utf-8")
    node_bin.chmod(node_bin.stat().st_mode | stat.S_IXUSR)
    assert rwc.can_use_persistent_worker(proj, extra_dirs=[bin_dir]) == str(node_bin)

    # Missing render_worker.mjs -> None
    monkeypatch.setattr(rwc, "SCRIPTS_DIR", tmp_path / "no_scripts")
    assert rwc.can_use_persistent_worker(proj, extra_dirs=[bin_dir]) is None


def test_persistent_render_worker_lifecycle_and_process_group_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[R-01] Verify start_new_session=True, run_job, and SIGTERM->SIGKILL process-group cleanup."""
    import os  # noqa: PLC0415
    import render_worker_client as rwc  # noqa: PLC0415

    # Fake worker written in Python, executed via sys.executable as node_bin
    fake_worker = tmp_path / "render_worker.mjs"
    child_pid_file = tmp_path / "child.pid"
    fake_worker.write_text(
        "import json, os, signal, subprocess, sys, time\n"
        "child_pid_file = os.environ.get('CHILD_PID_FILE')\n"
        "ignore_sigterm = os.environ.get('IGNORE_SIGTERM') == '1'\n"
        "if ignore_sigterm:\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "child = None\n"
        "if child_pid_file:\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN) if ' + repr(ignore_sigterm) + ' else None; "
        "time.sleep(60)'])\n"
        "    open(child_pid_file, 'w').write(str(child.pid))\n"
        "print('non-json banner', flush=True)\n"
        "print('{bad json', flush=True)\n"
        "print(json.dumps({'ready': True, 'pgid': os.getpgid(0)}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'quit':\n"
        "        if child:\n"
        "            child.terminate()\n"
        "        break\n"
        "    if msg.get('type') == 'hang':\n"
        "        time.sleep(60)\n"
        "    print(json.dumps({'ok': True, 'echo': msg.get('id')}), flush=True)\n",
        "utf-8",
    )
    monkeypatch.setattr(rwc, "SCRIPTS_DIR", tmp_path)

    proj = tmp_path / "proj"
    bundle = tmp_path / "bundle"
    proj.mkdir()
    bundle.mkdir()

    # 1. Normal lifecycle: context manager, run_job, graceful close, own process group
    env = dict(os.environ)
    with rwc.PersistentRenderWorker(sys.executable, proj, bundle, env, handshake_timeout_sec=5.0) as w:
        worker_pgid = os.getpgid(w.proc.pid)
        assert worker_pgid == w.proc.pid, "Worker must be leader of its own session/process group"
        assert worker_pgid != os.getpgid(os.getpid())
        res = w.run_job({"id": "s01"}, timeout_sec=5.0)
        assert res == {"ok": True, "echo": "s01"}

    # 2. Job timeout triggers force close -> kills entire process group (SIGTERM -> SIGKILL)
    env_hang = dict(os.environ, CHILD_PID_FILE=str(child_pid_file), IGNORE_SIGTERM="1")
    w2 = rwc.PersistentRenderWorker(sys.executable, proj, bundle, env_hang, handshake_timeout_sec=5.0)
    child_pid = int(child_pid_file.read_text("utf-8").strip())
    with pytest.raises(TimeoutError):
        w2.run_job({"type": "hang"}, timeout_sec=0.15)
    # Give OS a brief moment to reap the SIGKILLed child process
    deadline = time.monotonic() + 2.0
    child_alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            child_alive = False
            break
    assert not child_alive, f"Child process {child_pid} leaked after worker process-group SIGKILL"

    # 3. Handshake failure (non-ready JSON) cleans up process
    bad_worker = tmp_path / "render_worker.mjs"
    bad_worker.write_text("import json; print(json.dumps({'ready': False}), flush=True)\n", "utf-8")
    with pytest.raises(RuntimeError, match="Unexpected worker handshake"):
        rwc.PersistentRenderWorker(sys.executable, proj, bundle, env, handshake_timeout_sec=3.0)

    # 4. Unexpected exit surfaces stderr
    bad_worker.write_text("import sys; sys.stderr.write('boom_err\\n'); sys.exit(1)\n", "utf-8")
    with pytest.raises(RuntimeError, match="boom_err"):
        rwc.PersistentRenderWorker(sys.executable, proj, bundle, env, handshake_timeout_sec=3.0)

    # 5. Graceful close(force=False) timeout falls back to process-group SIGTERM
    stubborn_worker = tmp_path / "render_worker.mjs"
    stubborn_worker.write_text(
        "import json, time\n"
        "print(json.dumps({'ready': True}), flush=True)\n"
        "time.sleep(60)\n",
        "utf-8",
    )
    w3 = rwc.PersistentRenderWorker(sys.executable, proj, bundle, env, handshake_timeout_sec=5.0)
    orig_wait = w3.proc.wait
    calls = {"n": 0}

    def fast_timeout_wait(timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise rwc.subprocess.TimeoutExpired(cmd="fake", timeout=timeout or 5)
        return orig_wait(timeout=timeout)

    monkeypatch.setattr(w3.proc, "wait", fast_timeout_wait)
    w3.close(force=False)
    assert w3.proc.poll() is not None
