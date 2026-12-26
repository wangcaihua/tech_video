"""Shared pure-stdlib storage and validation for Tech Video Studio Style Studio.

Used by both the native MCP App server (`mcp/style_studio_server.py`) and the
local CLI HTTP server (`skills/tech-video-production/scripts/stage_gate.py studio`).
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None  # type: ignore[assignment]

USER_STYLES_DIR = Path.home() / ".config" / "tech-video-studio" / "styles"

MAX_STYLE_NAME_LENGTH = 64
MAX_STYLE_FILE_BYTES = 1024 * 1024  # 1 MiB
MAX_ACTIVE_CACHE_ENTRIES = 32

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema" / "style_dimensions.json"

_FALLBACK_VALID_DIMENSIONS: dict[str, set[str]] = {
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

_FALLBACK_BUILTIN_PRESET_NAMES: frozenset[str] = frozenset(
    {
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
    }
)

_FALLBACK_CHART_PALETTES: dict[str, Any] = {
    "categorical": ["#3B82F6", "#10B981", "#F59E0B", "#F43F5E", "#A855F7", "#06B6D4"],
    "diverging": ["#2563EB", "#38BDF8", "#94A3B8", "#FBBF24", "#F97316", "#E11D48"],
    "sequential": {
        "default": ["#60A5FA", "#3B82F6", "#2563EB", "#1D4ED8", "#38BDF8", "#93C5FD"],
        "electric-blue": ["#60A5FA", "#3B82F6", "#2563EB", "#1D4ED8", "#38BDF8", "#93C5FD"],
        "chalk-cyan": ["#58C4DD", "#22D3EE", "#06B6D4", "#0891B2", "#5CD0B3", "#67E8F9"],
        "editorial-red": ["#FB7185", "#F43F5E", "#E11D48", "#BE123C", "#FDA4AF", "#9F1239"],
        "warm-amber": ["#FCD34D", "#FBBF24", "#F59E0B", "#D97706", "#B45309", "#FDE68A"],
        "terminal-green": ["#34D399", "#10B981", "#059669", "#047857", "#6EE7B7", "#2DD4BF"],
        "monochrome": ["#F4F4F5", "#D4D4D8", "#A1A1AA", "#71717A", "#52525B", "#27272A"],
    },
}

RESERVED_STYLE_NAMES: frozenset[str] = frozenset({"active_style"})

logger = logging.getLogger("tech_video_studio.style_studio")


def _load_style_schema(
    schema_path: Path = SCHEMA_PATH,
) -> tuple[dict[str, set[str]], frozenset[str], dict[str, Any]]:
    """Load authoritative 13-dimension schema & palettes with built-in fallback."""
    try:
        raw = json.loads(schema_path.read_text("utf-8"))
        raw_dims = raw.get("validDimensions")
        raw_presets = raw.get("builtinPresetNames")
        raw_palettes = raw.get("chartPalettes")
        if (
            not isinstance(raw_dims, dict)
            or not raw_dims
            or not all(
                isinstance(k, str)
                and isinstance(v, list)
                and v
                and all(isinstance(item, str) for item in v)
                for k, v in raw_dims.items()
            )
            or not isinstance(raw_presets, list)
            or not all(isinstance(p, str) for p in raw_presets)
            or not isinstance(raw_palettes, dict)
        ):
            raise ValueError("Invalid style_dimensions.json structure")
        return (
            {k: set(v) for k, v in raw_dims.items()},
            frozenset(raw_presets),
            dict(raw_palettes),
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.warning("Falling back to built-in style schema (%s): %s", schema_path, exc)
        return (
            {k: set(v) for k, v in _FALLBACK_VALID_DIMENSIONS.items()},
            _FALLBACK_BUILTIN_PRESET_NAMES,
            dict(_FALLBACK_CHART_PALETTES),
        )


VALID_DIMENSIONS, BUILTIN_PRESET_NAMES, CHART_PALETTES = _load_style_schema()


def _safe_name(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "-", (raw or "").strip())


def validate_style_name(raw: str, *, allow_builtin: bool = False) -> tuple[str | None, str | None]:
    """Sanitize and validate a style profile name."""
    safe = _safe_name(raw)
    if not safe or not re.search(r"[a-zA-Z0-9]", safe):
        return None, "Invalid style name: must contain at least one letter or digit."
    if len(safe) > MAX_STYLE_NAME_LENGTH:
        return None, f"Invalid style name: exceeds maximum length of {MAX_STYLE_NAME_LENGTH}."
    lower = safe.lower()
    if lower in RESERVED_STYLE_NAMES:
        return None, f"Invalid style name: '{safe}' is reserved."
    if not allow_builtin and lower in BUILTIN_PRESET_NAMES:
        return None, f"Invalid style name: '{safe}' is a built-in preset name."
    return safe, None


def validate_dimensions(dimensions: Any) -> tuple[dict[str, str] | None, str | None]:
    """Strictly validate a 13-dimension style dict for write operations."""
    if not isinstance(dimensions, dict) or not dimensions:
        return None, "Invalid dimensions: must be a non-empty JSON object."
    cleaned: dict[str, str] = {}
    for key, val in dimensions.items():
        if key not in VALID_DIMENSIONS:
            return None, f"Invalid dimension key: '{key}'."
        if not isinstance(val, str) or val not in VALID_DIMENSIONS[key]:
            return None, f"Invalid value for dimension '{key}': {val!r}."
        cleaned[key] = val
    return cleaned, None


def sanitize_dimensions(dimensions: Any) -> dict[str, str]:
    """Filter and normalize a raw dimensions mapping on read."""
    if not isinstance(dimensions, dict):
        return {}
    return {
        key: val
        for key, val in dimensions.items()
        if key in VALID_DIMENSIONS and isinstance(val, str) and val in VALID_DIMENSIONS[key]
    }


def validate_project_dir(project_dir: str) -> tuple[Path | None, str | None]:
    """Validate that project_dir is an existing project directory (never / or $HOME)."""
    proj = Path(project_dir).expanduser().resolve()
    home = Path.home().resolve()
    if proj == home or proj == proj.parent:
        return None, f"Refusing to modify unsafe directory: {proj}"
    if not proj.is_dir():
        return None, f"Project directory does not exist: {proj}"
    has_storyboard = (proj / "src" / "data" / "storyboard.json").is_file()
    has_package = (proj / "package.json").is_file()
    if not (has_storyboard or has_package):
        return (
            None,
            f"Directory does not look like a video project (missing src/data/storyboard.json or package.json): {proj}",
        )
    return proj, None


def _check_path_within_project(target: Path, proj: Path) -> str | None:
    """Reject symlinks on target or ancestor dirs escaping the validated project root."""
    if target.is_symlink():
        return f"Refusing to write through symlink: {target}"
    try:
        if not target.parent.resolve().is_relative_to(proj):
            return f"Refusing to follow symlink escaping project directory: {target.parent}"
    except OSError as exc:  # pragma: no cover
        return f"Failed to resolve project path {target}: {exc}"
    return None


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    """Atomically write raw bytes to disk using NamedTemporaryFile + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write JSON to disk using NamedTemporaryFile + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


@contextmanager
def _file_lock(lock_path: Path, timeout_sec: float = 30.0) -> Iterator[None]:
    """Cross-platform advisory file lock with bounded timeout (fcntl on POSIX, msvcrt on Windows)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        if fcntl is not None:
            deadline = time.monotonic() + max(0.0, timeout_sec)
            delay = 0.005
            while True:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                        raise  # pragma: no cover
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(
                            f"Timed out after {timeout_sec:.2f}s waiting for file lock: {lock_path}"
                        ) from exc
                    time.sleep(min(delay, remaining))
                    delay = min(delay * 1.5, 0.05)
        elif msvcrt is not None:
            retry_errnos = {
                errno.EACCES,
                errno.EAGAIN,
                errno.EWOULDBLOCK,
                getattr(errno, "EDEADLK", errno.EACCES),
            }
            deadline = time.monotonic() + max(0.0, timeout_sec)
            delay = 0.005
            while True:
                lock_file.seek(0)
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in retry_errnos:
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(
                            f"Timed out after {timeout_sec:.2f}s waiting for file lock: {lock_path}"
                        ) from exc
                    time.sleep(min(delay, remaining))
                    delay = min(delay * 1.5, 0.05)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)


class StyleStore:
    """Thread-safe storage manager for Style Studio profiles and HTML resource."""

    def __init__(self, styles_dir: Path, app_html_path: Path) -> None:
        self.styles_dir = styles_dir
        self.app_html_path = app_html_path
        self._lock = threading.Lock()
        self._cache_epoch: int = 0
        self._style_cache: dict[Path, tuple[int, int, dict[str, Any]]] = {}
        self._active_cache: OrderedDict[Path, tuple[int, int, dict[str, Any] | None]] = (
            OrderedDict()
        )
        self._html_cache: tuple[int, str] | None = None

    def read_app_html(self) -> str:
        """Read Style Studio HTML with mtime_ns caching."""
        try:
            st = self.app_html_path.stat()
        except OSError:
            with self._lock:
                self._html_cache = None
            return "<html><body><h3>style_studio_app.html not found</h3></body></html>"

        with self._lock:
            if self._html_cache is not None and self._html_cache[0] == st.st_mtime_ns:
                return self._html_cache[1]

        try:
            content = self.app_html_path.read_text("utf-8")
        except OSError as exc:  # pragma: no cover
            logger.warning("Failed to read app HTML %s: %s", self.app_html_path, exc)
            return "<html><body><h3>style_studio_app.html not found</h3></body></html>"

        with self._lock:
            self._html_cache = (st.st_mtime_ns, content)
        return content

    def list_custom_styles(self) -> list[dict[str, Any]]:
        """List saved custom styles with stat guard, 1 MiB cap, and (mtime_ns, size) cache."""
        self.styles_dir.mkdir(parents=True, exist_ok=True)
        entries: list[tuple[int, Path, int]] = []
        seen_paths: set[Path] = set()

        for path in self.styles_dir.glob("*.json"):
            if path.name == "active_style.json":
                continue
            try:
                st = path.stat()
            except (FileNotFoundError, OSError) as exc:
                logger.warning("Skipping vanished/unreadable style file %s: %s", path, exc)
                continue
            if st.st_size > MAX_STYLE_FILE_BYTES:
                logger.warning(
                    "Skipping oversized style file %s (%d bytes > %d)",
                    path,
                    st.st_size,
                    MAX_STYLE_FILE_BYTES,
                )
                continue
            seen_paths.add(path)
            entries.append((st.st_mtime_ns, path, st.st_size))

        with self._lock:
            read_epoch = self._cache_epoch
            for cached_path in list(self._style_cache.keys()):
                if cached_path not in seen_paths:
                    self._style_cache.pop(cached_path, None)

        entries.sort(key=lambda item: item[0], reverse=True)
        items: list[dict[str, Any]] = []
        for mtime_ns, path, size in entries:
            with self._lock:
                cached = self._style_cache.get(path)
            if cached is not None and cached[0] == mtime_ns and cached[1] == size:
                obj = cached[2]
            else:
                try:
                    raw_obj = json.loads(path.read_text("utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    logger.warning("Skipping invalid style JSON %s: %s", path, exc)
                    continue
                if (
                    not isinstance(raw_obj, dict)
                    or not isinstance(raw_obj.get("name"), str)
                    or not raw_obj["name"].strip()
                    or not isinstance(raw_obj.get("dimensions"), dict)
                ):
                    logger.warning(
                        "Skipping malformed style JSON %s: missing valid name or dimensions", path
                    )
                    continue
                obj = {**raw_obj, "dimensions": sanitize_dimensions(raw_obj["dimensions"])}
                with self._lock:
                    if self._cache_epoch == read_epoch:
                        self._style_cache[path] = (mtime_ns, size, obj)

            items.append({**obj, "dimensions": dict(obj["dimensions"])})
        return items

    def _read_cached_json_file(
        self, path: Path, label: str, *, project_storyboard: bool = False
    ) -> dict[str, Any] | None:
        try:
            st = path.stat()
        except OSError:
            with self._lock:
                self._active_cache.pop(path, None)
            return None
        if st.st_size > MAX_STYLE_FILE_BYTES:
            logger.warning(
                "Skipping oversized %s %s (%d bytes > %d)",
                label,
                path,
                st.st_size,
                MAX_STYLE_FILE_BYTES,
            )
            with self._lock:
                self._active_cache.pop(path, None)
            return None
        with self._lock:
            cached = self._active_cache.get(path)
            if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                self._active_cache.move_to_end(path)
                return cached[2]
            read_epoch = self._cache_epoch
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read %s %s: %s", label, path, exc)
            return None
        if not isinstance(data, dict):
            parsed: dict[str, Any] | None = None
        elif project_storyboard:
            raw_dims = data.get("styleDimensions")
            parsed = {
                "styleProfile": data.get("styleProfile"),
                "styleDimensions": sanitize_dimensions(raw_dims)
                if isinstance(raw_dims, dict)
                else None,
            }
        else:
            parsed = data
        with self._lock:
            if self._cache_epoch == read_epoch:
                self._active_cache[path] = (st.st_mtime_ns, st.st_size, parsed)
                self._active_cache.move_to_end(path)
                while len(self._active_cache) > MAX_ACTIVE_CACHE_ENTRIES:
                    self._active_cache.popitem(last=False)
        return parsed

    def read_active_style(self, project_dir: str = "") -> dict[str, Any] | None:
        """Read active 13-dimension style from project storyboard.json or global active_style.json."""
        if project_dir.strip():
            proj, proj_err = validate_project_dir(project_dir)
            if proj_err is not None or proj is None:
                logger.warning(
                    "Ignoring invalid project_dir '%s' while reading active style: %s",
                    project_dir,
                    proj_err,
                )
            else:
                sb = proj / "src" / "data" / "storyboard.json"
                sym_err = _check_path_within_project(sb, proj)
                if sym_err is not None:
                    logger.warning(
                        "Refusing to read project storyboard (symlink guard): %s", sym_err
                    )
                elif sb.is_file():
                    data = self._read_cached_json_file(
                        sb, "project storyboard", project_storyboard=True
                    )
                    if (
                        isinstance(data, dict)
                        and isinstance(data.get("styleProfile"), str)
                        and data["styleProfile"].strip()
                        and isinstance(data.get("styleDimensions"), dict)
                    ):
                        return {
                            "schemaVersion": "2.0",
                            "name": data["styleProfile"],
                            "dimensions": dict(data["styleDimensions"]),
                            "source": str(sb),
                        }

        active_p = self.styles_dir / "active_style.json"
        if active_p.is_file():
            data = self._read_cached_json_file(active_p, "active style")
            if (
                isinstance(data, dict)
                and isinstance(data.get("name"), str)
                and data["name"].strip()
            ):
                result = dict(data)
                if isinstance(result.get("dimensions"), dict):
                    result["dimensions"] = sanitize_dimensions(result["dimensions"])
                return result
            if data is not None:
                logger.warning(
                    "Ignoring malformed active style %s: missing valid 'name' field", active_p
                )
        return None

    def save_style(self, safe_name: str, dimensions: dict[str, str]) -> tuple[Path, dict[str, Any]]:
        """Persist a validated custom style profile atomically under a per-style lock."""
        self.styles_dir.mkdir(parents=True, exist_ok=True)
        profile: dict[str, Any] = {
            "schemaVersion": "2.0",
            "name": safe_name,
            "dimensions": dict(dimensions),
            "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        dst = self.styles_dir / f"{safe_name}.json"
        lock_path = self.styles_dir / ".locks" / f"style-{safe_name}.lock"
        with _file_lock(lock_path):
            _atomic_write_json(dst, profile)
        with self._lock:
            self._cache_epoch += 1
            self._style_cache.pop(dst, None)
        logger.info("Saved style '%s' to %s", safe_name, dst)
        return dst, profile

    def delete_style(self, safe_name: str) -> None:
        """Delete a saved custom style profile under a per-style lock."""
        dst = self.styles_dir / f"{safe_name}.json"
        lock_path = self.styles_dir / ".locks" / f"style-{safe_name}.lock"
        with _file_lock(lock_path):
            dst.unlink(missing_ok=True)
        with self._lock:
            self._cache_epoch += 1
            self._style_cache.pop(dst, None)
        logger.info("Deleted style '%s' (%s)", safe_name, dst)

    def apply_style(
        self, safe_name: str, dimensions: dict[str, str], project_dir: str = ""
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Apply a 13-dimension style globally and optionally patch a validated project."""
        proj: Path | None = None
        if project_dir.strip():
            proj, err = validate_project_dir(project_dir)
            if err is not None:
                logger.warning("Rejected project_dir '%s': %s", project_dir, err)
                return None, err

        sb: Path | None = None
        out_profile: Path | None = None
        if proj is not None:
            sb = proj / "src" / "data" / "storyboard.json"
            sym_err = _check_path_within_project(sb, proj)
            if sym_err is not None:
                logger.warning("Symlink guard blocked storyboard patch: %s", sym_err)
                return None, sym_err
            if not sb.is_file():
                out_profile = proj / "style_profile.json"
                prof_sym_err = _check_path_within_project(out_profile, proj)
                if prof_sym_err is not None:
                    logger.warning("Symlink guard blocked style_profile write: %s", prof_sym_err)
                    return None, prof_sym_err

        profile: dict[str, Any] = {
            "schemaVersion": "2.0",
            "name": safe_name,
            "dimensions": dict(dimensions),
            "appliedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }

        active_p = self.styles_dir / "active_style.json"
        active_lock = self.styles_dir / ".locks" / "active_style.lock"
        try:
            self.styles_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # pragma: no cover
            logger.warning("Failed to prepare styles dir %s: %s", self.styles_dir, exc)
            return None, f"Failed to write active_style.json ({active_p}): {exc}"

        patched_storyboard: str | None = None
        if proj is not None and sb is not None:
            target = sb if sb.is_file() else out_profile
            assert target is not None
            is_storyboard = target == sb
            lock_hash = hashlib.sha256(str(target).encode("utf-8")).hexdigest()[:16]
            project_lock = self.styles_dir / ".locks" / f"{lock_hash}.lock"
            prev_target_bytes: bytes | None = None
            try:
                with _file_lock(project_lock):
                    if is_storyboard:
                        prev_target_bytes = sb.read_bytes()
                        board = json.loads(prev_target_bytes.decode("utf-8"))
                        if not isinstance(board, dict):
                            return None, f"Invalid storyboard.json: expected JSON object in {sb}"
                        board["styleProfile"] = safe_name
                        board["styleDimensions"] = dict(dimensions)
                        _atomic_write_json(sb, board)
                    else:
                        if target.is_file():
                            prev_target_bytes = target.read_bytes()
                        _atomic_write_json(target, profile)

                    # Write active_style.json AFTER project validation/write succeeds.
                    # Lock order is always project_lock -> active_lock (no deadlock, no lost-update rollback).
                    try:
                        with _file_lock(active_lock):
                            _atomic_write_json(active_p, profile)
                    except OSError as exc:
                        logger.warning("Failed to write active style %s: %s", active_p, exc)
                        # Restore project target while still holding project_lock.
                        try:
                            if prev_target_bytes is None:
                                target.unlink(missing_ok=True)
                            else:
                                _atomic_write_bytes(target, prev_target_bytes)
                        except OSError as restore_exc:  # pragma: no cover
                            logger.warning("Failed to restore %s: %s", target, restore_exc)
                        return None, f"Failed to write active_style.json ({active_p}): {exc}"
            except (OSError, json.JSONDecodeError) as exc:
                if is_storyboard:
                    logger.warning("Failed to patch storyboard %s: %s", sb, exc)
                    return None, f"Failed to patch storyboard.json ({sb}): {exc}"
                logger.warning("Failed to write %s: %s", target, exc)
                return None, f"Failed to write {target}: {exc}"
            patched_storyboard = str(target)
        else:
            try:
                with _file_lock(active_lock):
                    _atomic_write_json(active_p, profile)
            except OSError as exc:
                logger.warning("Failed to write active style %s: %s", active_p, exc)
                return None, f"Failed to write active_style.json ({active_p}): {exc}"

        with self._lock:
            self._cache_epoch += 1
            self._active_cache.pop(active_p, None)
            if sb is not None:
                self._active_cache.pop(sb, None)

        logger.info("Applied style '%s' (project=%s)", safe_name, patched_storyboard or "global")
        return {
            "ok": True,
            "activeStyle": profile,
            "activePath": str(active_p),
            "patchedProjectFile": patched_storyboard,
        }, None
