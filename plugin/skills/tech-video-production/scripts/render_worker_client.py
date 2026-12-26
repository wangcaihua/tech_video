#!/usr/bin/env python3
"""Pure-stdlib persistent Remotion render worker client and Remotion CLI discovery.

Shared by `video_pipeline.py` and zero-dependency tools like `stage_gate.py` so
they do not need to import heavy audio/DSP packages (`numpy`, `scipy`, etc.).
"""

from __future__ import annotations

import collections
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:  # pragma: no cover
    sys.path.insert(0, str(SCRIPTS_DIR))
import pipeline_common as pc  # noqa: E402

WORKER_HANDSHAKE_TIMEOUT_SEC = 60.0
WORKER_JOB_TIMEOUT_SEC = 300.0
_PG_SIGTERM_GRACE_SEC = 1.5


def find_remotion_cmd(project_dir: Path, extra_dirs: list[Path] | None = None) -> list[str]:
    """Prefer direct `node_modules/.bin/remotion` (skips npx overhead), falling back to `npx`."""
    bin_dir = project_dir / "node_modules" / ".bin"
    direct_names = ("remotion.cmd", "remotion.exe", "remotion") if sys.platform == "win32" else ("remotion",)
    for name in direct_names:
        direct = bin_dir / name
        if direct.is_file():
            return [str(direct)]
    extra = [str(d) for d in (extra_dirs or [])]
    extra.append(str(project_dir / "node_modules" / ".bin"))
    try:
        npx_bin = pc.find_bin("npx", extra_dirs=extra, project_dir=project_dir)
    except FileNotFoundError as exc:
        raise RuntimeError(str(exc)) from exc
    return [npx_bin, "remotion"]


def can_use_persistent_worker(project_dir: Path, extra_dirs: list[Path] | None = None) -> str | None:
    """Return path to `node` executable if the persistent render worker can be used, else None."""
    if not (SCRIPTS_DIR / "render_worker.mjs").is_file():
        return None
    if not (project_dir / "node_modules" / "@remotion" / "renderer").is_dir():
        return None
    extra = [str(d) for d in (extra_dirs or [])]
    extra.append(str(project_dir / "node_modules" / ".bin"))
    try:
        return pc.find_bin("node", extra_dirs=extra, project_dir=project_dir)
    except FileNotFoundError:
        return None


class PersistentRenderWorker:
    """Manages one persistent Node/@remotion/renderer Chromium worker process."""

    def _drain_stderr(self) -> None:
        stream = self.proc.stderr
        if stream is None:  # pragma: no cover
            return
        try:
            for line in stream:
                self._stderr_lines.append(line.rstrip("\r\n"))
        except (ValueError, OSError):  # pragma: no cover
            pass

    def _drain_stdout(self) -> None:
        stream = self.proc.stdout
        if stream is None:  # pragma: no cover
            self._stdout_queue.put(None)
            return
        try:
            for line in stream:
                self._stdout_queue.put(line)
        except (ValueError, OSError):  # pragma: no cover
            pass
        finally:
            self._stdout_queue.put(None)

    def _read_json_line(self, timeout_sec: float = WORKER_JOB_TIMEOUT_SEC) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_sec
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Persistent render worker timed out after {timeout_sec:.1f}s")
            try:
                raw = self._stdout_queue.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError(f"Persistent render worker timed out after {timeout_sec:.1f}s") from None
            if raw is None:
                recent_err = "\n".join(list(self._stderr_lines)[-20:])[-400:]
                err = recent_err or "worker exited unexpectedly"
                raise RuntimeError(f"Persistent render worker exited: {err}")
            line = raw.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue

    def __init__(
        self,
        node_bin: str,
        project_dir: Path,
        bundle_dir: Path,
        env: dict[str, str],
        recycle_every: int = 12,
        handshake_timeout_sec: float = WORKER_HANDSHAKE_TIMEOUT_SEC,
    ) -> None:
        worker_script = SCRIPTS_DIR / "render_worker.mjs"
        self._close_lock = threading.Lock()
        self._closed = False
        self._stderr_lines: collections.deque[str] = collections.deque(maxlen=200)
        self._stdout_queue: queue.Queue[str | None] = queue.Queue()
        popen_kwargs: dict[str, Any] = {
            "cwd": str(project_dir),
            "env": env,
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "bufsize": 1,
        }
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        self.proc = subprocess.Popen(
            [
                node_bin,
                str(worker_script),
                "--project-dir",
                str(project_dir),
                "--serve-url",
                str(bundle_dir),
                "--recycle-every",
                str(recycle_every),
            ],
            **popen_kwargs,
        )
        self._pgid: int | None = self.proc.pid if os.name == "posix" else None
        self._stderr_thread = threading.Thread(target=self._drain_stderr, name="worker-stderr-drain", daemon=True)
        self._stdout_thread = threading.Thread(target=self._drain_stdout, name="worker-stdout-drain", daemon=True)
        self._stderr_thread.start()
        self._stdout_thread.start()
        try:
            info = self._read_json_line(timeout_sec=handshake_timeout_sec)
            if not info.get("ready"):
                raise RuntimeError(f"Unexpected worker handshake: {info}")
        except BaseException:
            self.close(force=True)
            raise

    def __enter__(self) -> PersistentRenderWorker:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def run_job(self, payload: dict[str, Any], timeout_sec: float = WORKER_JOB_TIMEOUT_SEC) -> dict[str, Any]:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        try:
            return self._read_json_line(timeout_sec=timeout_sec)
        except TimeoutError:
            self.close(force=True)
            raise

    def _terminate_process_group(self, *, grace_sec: float = _PG_SIGTERM_GRACE_SEC) -> None:
        """Terminate worker and all child processes (e.g. headless Chromium) cleanly."""
        if os.name == "posix" and hasattr(os, "killpg"):
            pgid = self._pgid
            if pgid is None:
                return
            try:
                os.killpg(pgid, signal.SIGTERM)
            except (ProcessLookupError, OSError):
                if self.proc.poll() is None:
                    try:
                        self.proc.wait(timeout=grace_sec)
                    except (subprocess.TimeoutExpired, OSError):
                        pass
                return
            if self.proc.poll() is None:
                try:
                    self.proc.wait(timeout=grace_sec)
                except (subprocess.TimeoutExpired, OSError):
                    pass
            else:
                deadline = time.monotonic() + min(grace_sec, 0.25)
                while time.monotonic() < deadline:
                    try:
                        os.killpg(pgid, 0)
                    except (ProcessLookupError, OSError):
                        return
                    time.sleep(0.02)
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
            if self.proc.poll() is None:
                try:
                    self.proc.wait(timeout=3)
                except (subprocess.TimeoutExpired, OSError):  # pragma: no cover
                    pass
        else:  # pragma: no cover - non-POSIX fallback
            if self.proc.poll() is not None:
                return
            try:
                self.proc.terminate()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=grace_sec)
            except (subprocess.TimeoutExpired, OSError):
                pass
            if self.proc.poll() is None:
                try:
                    self.proc.kill()
                except OSError:
                    pass
                try:
                    self.proc.wait(timeout=3)
                except (subprocess.TimeoutExpired, OSError):
                    pass

    def close(self, *, force: bool = False) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            if self.proc.stdin and not self.proc.stdin.closed:
                if not force:
                    try:
                        self.proc.stdin.write('{"type":"quit"}\n')
                        self.proc.stdin.flush()
                    except (BrokenPipeError, OSError, ValueError):  # pragma: no cover
                        pass
                try:
                    self.proc.stdin.close()
                except OSError:  # pragma: no cover
                    pass
            if force:
                self._terminate_process_group(grace_sec=_PG_SIGTERM_GRACE_SEC)
            else:
                try:
                    self.proc.wait(timeout=5)
                except (subprocess.TimeoutExpired, OSError):
                    self._terminate_process_group(grace_sec=_PG_SIGTERM_GRACE_SEC)
            for stream in (self.proc.stdout, self.proc.stderr):
                if stream is not None and not stream.closed:
                    try:
                        stream.close()
                    except OSError:  # pragma: no cover
                        pass
            for thr in (self._stdout_thread, self._stderr_thread):
                if thr.is_alive():
                    thr.join(timeout=1.0)
