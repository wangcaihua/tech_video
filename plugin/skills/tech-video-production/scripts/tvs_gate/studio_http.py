"""Local Style Studio HTTP server and style profile loader."""

from __future__ import annotations

import argparse
import hmac
import http.server
import json
import re
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any, Callable

from .common import (
    MAX_STYLE_FILE_BYTES,
    STYLE_STUDIO_HTML,
    USER_STYLES_DIR,
    _import_style_store,
    _require_style_store,
    pc,
)


def _fallback_validate_style_name(raw: str) -> tuple[str | None, str | None]:
    safe = re.sub(r"[^a-zA-Z0-9_-]", "-", (raw or "").strip())
    if not safe or not re.search(r"[a-zA-Z0-9]", safe):
        return None, "Invalid style name: must contain at least one letter or digit."
    if len(safe) > 64:
        return None, "Invalid style name: exceeds maximum length of 64."
    if safe.lower() == "active_style":
        return None, f"Invalid style name: '{safe}' is reserved."
    return safe, None


def _read_bounded_json(path: Path, max_bytes: int) -> dict[str, Any]:
    size = path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"Style profile file exceeds maximum size ({max_bytes} bytes): {path}")
    return json.loads(path.read_text("utf-8"))


def load_style_profile(
    profile_ref: str,
    styles_dir: Path | None = None,
    *,
    user_styles_dir: Path | None = None,
    max_style_file_bytes: int | None = None,
    import_style_store: Callable[[], Any | None] | None = None,
) -> dict[str, Any]:
    """Loads a saved 13-dimension style profile by name (~/.config/tech-video-studio/styles/<name>.json) or .json path."""
    raw = (profile_ref or "").strip()
    if not raw:
        raise ValueError("Invalid style profile name: must not be empty.")

    max_bytes = max_style_file_bytes if max_style_file_bytes is not None else MAX_STYLE_FILE_BYTES
    p = Path(raw)

    # Path traversal check BEFORE touching filesystem
    if ".." in p.parts:
        raise ValueError(f"Invalid style profile reference (path traversal): {profile_ref!r}")

    is_path_ref = "/" in raw or "\\" in raw or raw.lower().endswith(".json")
    if is_path_ref:
        if p.suffix.lower() != ".json":
            raise ValueError(f"Invalid style profile path (must end with .json): {profile_ref!r}")
        if not p.is_file():
            raise ValueError(f"Style profile file not found: {profile_ref!r}")
        return _read_bounded_json(p, max_bytes)

    loader = import_style_store if import_style_store is not None else _import_style_store
    ss = loader()
    if ss is not None:
        safe_name, err = ss.validate_style_name(raw, allow_builtin=True)
    else:
        safe_name, err = _fallback_validate_style_name(raw)
    if err is not None or safe_name is None:
        raise ValueError(err or f"Invalid style name: {profile_ref!r}")

    base_dir = styles_dir if styles_dir is not None else (user_styles_dir if user_styles_dir is not None else USER_STYLES_DIR)
    cand = pc.safe_child_path(base_dir, f"{safe_name}.json")
    if cand.is_file():
        return _read_bounded_json(cand, max_bytes)
    raise FileNotFoundError(
        f"Style profile '{profile_ref}' not found (checked {p} and {cand}). "
        f"Run `stage_gate.py studio` to create and save custom style profiles."
    )


def _inject_studio_token(html_text: str, token: str) -> bytes:
    """Inject CSRF meta tag and window.__STUDIO_TOKEN__ right before </head>."""
    snippet = (
        f'<meta name="studio-token" content="{token}" />\n'
        f'<script>window.__STUDIO_TOKEN__ = "{token}";</script>\n'
    )
    if "</head>" in html_text:
        return html_text.replace("</head>", snippet + "</head>", 1).encode("utf-8")
    return (snippet + html_text).encode("utf-8")


def create_studio_server(
    styles_dir: Path,
    html_path: Path = STYLE_STUDIO_HTML,
    port: int = 8765,
    *,
    max_style_file_bytes: int | None = None,
    inject_fn: Callable[[str, str], bytes] | None = None,
    require_style_store: Callable[[], Any] | None = None,
) -> tuple[http.server.ThreadingHTTPServer, str]:
    """Build a CSRF-protected local ThreadingHTTPServer backed by shared StyleStore."""
    if not html_path.is_file():
        raise FileNotFoundError(f"Style Studio HTML not found: {html_path}")
    req_ss = require_style_store if require_style_store is not None else _require_style_store
    ss = req_ss()
    max_bytes = max_style_file_bytes if max_style_file_bytes is not None else MAX_STYLE_FILE_BYTES
    token_injector = inject_fn if inject_fn is not None else _inject_studio_token

    styles_dir.mkdir(parents=True, exist_ok=True)
    store = ss.StyleStore(styles_dir=styles_dir, app_html_path=html_path)
    studio_token = secrets.token_urlsafe(24)
    html_cache_lock = threading.Lock()
    html_bytes_cache: dict[str, tuple[int, str, bytes] | None] = {"entry": None}

    def _get_injected_html_bytes() -> bytes:
        try:
            mtime_ns = html_path.stat().st_mtime_ns
        except OSError:
            mtime_ns = -1
        with html_cache_lock:
            entry = html_bytes_cache["entry"]
            if entry is not None and entry[0] == mtime_ns and entry[1] == studio_token:
                return entry[2]
        rendered = token_injector(store.read_app_html(), studio_token)
        with html_cache_lock:
            html_bytes_cache["entry"] = (mtime_ns, studio_token, rendered)
        return rendered

    class _Handler(http.server.BaseHTTPRequestHandler):
        timeout = 15

        def _send_security_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")

        def _send_json(self, code: int, payload: Any) -> None:
            if code >= 400:
                err_detail = payload.get("error") if isinstance(payload, dict) else payload
                method = getattr(self, "command", "UNKNOWN")
                path = getattr(self, "path", "")
                print(
                    f"[stage_gate:studio] WARN status={code} method={method} path={path} error={err_detail}",
                    file=sys.stderr,
                )
            raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self._send_security_headers()
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, fmt: str, *a: Any) -> None:
            return

        def _allowed_hosts(self) -> set[str]:
            actual_port = self.server.server_address[1]
            return {f"127.0.0.1:{actual_port}", f"localhost:{actual_port}"}

        def _check_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in self._allowed_hosts():
                self._send_json(403, {"error": "invalid_host"})
                return False
            return True

        def _check_csrf(self, *, require_json: bool) -> bool:
            if not self._check_host():
                return False
            allowed_hosts = self._allowed_hosts()
            origin = (self.headers.get("Origin") or "").strip().lower()
            if origin and origin not in {f"http://{h}" for h in allowed_hosts}:
                self._send_json(403, {"error": "invalid_origin"})
                return False
            req_token = (self.headers.get("X-Studio-Token") or "").strip()
            if not hmac.compare_digest(req_token, studio_token):
                self._send_json(403, {"error": "invalid_token"})
                return False
            if require_json:
                ctype = (self.headers.get("Content-Type") or "").strip().lower()
                if not ctype.startswith("application/json"):
                    self._send_json(403, {"error": "invalid_content_type"})
                    return False
            return True

        def _read_json_body(self) -> dict[str, Any] | None:
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len) if raw_len is not None else -1
            except ValueError:
                self._send_json(400, {"error": "invalid_content_length"})
                return None
            if length <= 0:
                self._send_json(400, {"error": "empty_body"})
                return None
            if length > max_bytes:
                self._send_json(413, {"error": "payload_too_large"})
                return None
            try:
                raw_bytes = self.rfile.read(length)
            except OSError as exc:
                print(
                    f"[stage_gate:studio] WARN request body read error ({type(exc).__name__}): {exc}",
                    file=sys.stderr,
                )
                try:
                    self._send_json(400, {"error": "read_error"})
                except OSError:
                    pass
                return None
            try:
                body = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": "invalid_json"})
                return None
            if not isinstance(body, dict):
                self._send_json(400, {"error": "expected_json_object"})
                return None
            return body

        def do_GET(self) -> None:
            if not self._check_host():
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in {"/", "/index.html"}:
                html_bytes = _get_injected_html_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self._send_security_headers()
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
                return
            if parsed.path == "/api/styles":
                self._send_json(
                    200,
                    {
                        "stylesDir": str(styles_dir),
                        "styles": store.list_custom_styles(),
                        "activeStyle": store.read_active_style(),
                    },
                )
                return
            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if not self._check_host():
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path not in {"/api/styles", "/api/apply"}:
                self._send_json(404, {"error": "not_found"})
                return
            if not self._check_csrf(require_json=True):
                return
            body = self._read_json_body()
            if body is None:
                return

            if parsed.path == "/api/styles":
                safe_name, name_err = ss.validate_style_name(
                    str(body.get("name") or ""), allow_builtin=False
                )
                if name_err is not None or safe_name is None:
                    self._send_json(400, {"error": name_err or "invalid_name"})
                    return
                clean_dims, dims_err = ss.validate_dimensions(body.get("dimensions"))
                if dims_err is not None or clean_dims is None:
                    self._send_json(400, {"error": dims_err or "invalid_dimensions"})
                    return
                try:
                    dst, profile = store.save_style(safe_name, clean_dims)
                except OSError as exc:
                    self._send_json(500, {"error": f"Failed to save style: {exc}"})
                    return
                self._send_json(200, {"ok": True, "path": str(dst), "profile": profile})
                return

            # POST /api/apply
            safe_name, name_err = ss.validate_style_name(
                str(body.get("name") or ""), allow_builtin=True
            )
            if name_err is not None or safe_name is None:
                self._send_json(400, {"error": name_err or "invalid_name"})
                return
            clean_dims, dims_err = ss.validate_dimensions(body.get("dimensions"))
            if dims_err is not None or clean_dims is None:
                self._send_json(400, {"error": dims_err or "invalid_dimensions"})
                return
            project_dir = str(body.get("projectDir") or body.get("project_dir") or "")
            try:
                result, apply_err = store.apply_style(safe_name, clean_dims, project_dir=project_dir)
            except OSError as exc:
                self._send_json(500, {"error": f"Failed to apply style: {exc}"})
                return
            if apply_err is not None or result is None:
                self._send_json(400, {"error": apply_err or "apply_failed"})
                return
            self._send_json(200, result)

        def do_DELETE(self) -> None:
            if not self._check_host():
                return
            parsed = urllib.parse.urlparse(self.path)
            if not parsed.path.startswith("/api/styles/"):
                self._send_json(404, {"error": "not_found"})
                return
            if not self._check_csrf(require_json=False):
                return
            name = urllib.parse.unquote(parsed.path[len("/api/styles/"):])
            safe_name, name_err = ss.validate_style_name(name, allow_builtin=False)
            if name_err is not None or safe_name is None:
                self._send_json(400, {"error": name_err or "invalid_name"})
                return
            try:
                store.delete_style(safe_name)
            except OSError as exc:
                self._send_json(500, {"error": f"Failed to delete style: {exc}"})
                return
            self._send_json(200, {"ok": True, "deleted": safe_name})

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server.daemon_threads = True
    return server, studio_token


def cmd_studio(
    args: argparse.Namespace,
    *,
    user_styles_dir: Path | None = None,
    style_studio_html: Path | None = None,
    server_factory: Callable[..., tuple[http.server.ThreadingHTTPServer, str]] | None = None,
) -> None:
    """Starts a zero-dependency local HTTP server for the WYSIWYG Style Studio with native disk persistence."""
    default_dir = user_styles_dir if user_styles_dir is not None else USER_STYLES_DIR
    html_p = style_studio_html if style_studio_html is not None else STYLE_STUDIO_HTML
    factory = server_factory if server_factory is not None else create_studio_server
    styles_dir = Path(args.styles_dir).expanduser().resolve() if args.styles_dir else default_dir
    server, _token = factory(styles_dir=styles_dir, html_path=html_p, port=args.port)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    print(f"[stage_gate:studio] WYSIWYG Style Studio running at {url} (saving to {styles_dir})", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
