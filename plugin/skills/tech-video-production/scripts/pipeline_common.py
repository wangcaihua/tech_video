#!/usr/bin/env python3
"""Shared stdlib utilities for Tech Video Studio pipeline scripts.

Provides shot-id path-traversal validation, atomic file writes, cross-platform
advisory file locking, spoken-unit counting, pronunciation dictionary loading,
and binary discovery so `voiceover_master.py`, `video_pipeline.py`, and
`stage_gate.py` do not drift or duplicate boilerplate.
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

SHOT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

DEFAULT_COMMON_BIN_DIRS = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"]


def validate_shot_id(raw_id: Any) -> str:
    """Validate shot ID against strict safe charset to prevent path traversal."""
    if not isinstance(raw_id, str):
        raise ValueError(f"Invalid shot id (expected non-empty str): {raw_id!r}")
    sid = raw_id.strip()
    if not SHOT_ID_RE.match(sid):
        raise ValueError(
            f"Invalid shot id {raw_id!r}: must match {SHOT_ID_RE.pattern} (no slashes, dots, or spaces)"
        )
    return sid


def safe_child_path(base_dir: Path, filename: str) -> Path:
    """Resolve `base_dir / filename` and assert it stays strictly inside `base_dir`."""
    base_resolved = base_dir.resolve()
    target = (base_resolved / filename).resolve()
    if not target.is_relative_to(base_resolved) or target == base_resolved:
        raise ValueError(f"Path traversal blocked: {filename!r} escapes {base_resolved}")
    return target


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write bytes via same-directory temp file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Atomically write UTF-8 text to `path`."""
    atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(path: Path, obj: Any, *, indent: int = 2, ensure_ascii: bool = False) -> None:
    """Atomically serialize `obj` as JSON to `path`."""
    payload = json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent) + "\n"
    atomic_write_text(path, payload)


def count_spoken_units(text: str, *, minimum: float = 0.0) -> float:
    """Count approximate spoken units: CJK=1.0, English word=1.5, number token=1.0."""
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    words = len(re.findall(r"[A-Za-z]+", text))
    nums = len(re.findall(r"\d+", text))
    total = float(cjk) + float(words) * 1.5 + float(nums)
    return max(minimum, total)


def load_pronunciation_dict(dict_path: Path | None) -> dict[str, str]:
    """Load pronunciation dictionary JSON, ignoring metadata keys starting with '_'."""
    if not dict_path or not dict_path.is_file():
        return {}
    raw = json.loads(dict_path.read_text("utf-8"))
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if not k.startswith("_") and isinstance(v, str)}


@contextmanager
def file_lock(lock_path: Path, timeout_sec: float | None = 30.0) -> Iterator[TextIO]:
    """Cross-platform advisory exclusive file lock yielding the open lock file handle.

    Callers may either ignore the yielded handle (`with file_lock(p):`) or perform
    in-lock reads/writes directly on it (`fh.seek(0); ...; fh.flush()`) to remain safe
    under Windows mandatory file locking.

    When `timeout_sec` is positive, polls with non-blocking lock attempts and short
    backoff, raising `TimeoutError` if the lock cannot be acquired in time. When
    `timeout_sec` is `None` or `<= 0`, waits blocking indefinitely.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        blocking = timeout_sec is None or timeout_sec <= 0
        if blocking:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            elif msvcrt is not None:  # pragma: no cover
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        else:
            deadline = time.monotonic() + float(timeout_sec)
            backoff = 0.01
            while True:
                try:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    elif msvcrt is not None:  # pragma: no cover
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if fcntl is not None and not isinstance(exc, BlockingIOError) and exc.errno not in (
                        errno.EACCES,
                        errno.EAGAIN,
                        errno.EWOULDBLOCK,
                    ):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(
                            f"Timed out waiting for file lock {lock_path} after {float(timeout_sec):.2f}s"
                        ) from exc
                    time.sleep(min(backoff, remaining))
                    backoff = min(backoff * 1.5, 0.05)
        try:
            yield fh
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:  # pragma: no cover
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def find_bin(name: str, extra_dirs: list[str] | None = None, *, project_dir: Path | None = None) -> str:
    """Locate an executable across extra dirs, PATH, common dirs, and Remotion compositor packages."""
    candidates: list[str] = []
    if extra_dirs:
        candidates.extend(extra_dirs)
    env_path = os.environ.get("PATH", "")
    if env_path:
        candidates.extend(env_path.split(os.pathsep))
    candidates.extend(DEFAULT_COMMON_BIN_DIRS)

    for d in candidates:
        if not d:
            continue
        p = Path(d) / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)

    hit = shutil.which(name)
    if hit:
        return hit

    if name in ("ffmpeg", "ffprobe"):
        search_roots: list[Path] = []
        if project_dir:
            search_roots.append(project_dir)
        search_roots.append(Path.cwd())
        for root in search_roots:
            comp_glob = root / "node_modules" / "@remotion"
            if comp_glob.is_dir():
                for comp in comp_glob.glob("compositor-*"):
                    p = comp / name
                    if p.is_file() and os.access(p, os.X_OK):
                        return str(p)
    raise FileNotFoundError(f"Required executable '{name}' not found in PATH or extra_dirs.")
