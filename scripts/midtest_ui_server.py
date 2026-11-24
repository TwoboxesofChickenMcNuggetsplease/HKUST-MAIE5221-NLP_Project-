"""Same-origin UI server and loopback proxy for the Mid Test workbench.

The browser only talks to this process. This process adds the workspace owner
Bearer token server-side and forwards JSON requests to the local Mid Test
backend. The browser never receives the owner token or the provider API key,
and the provider key is never read or logged here.

Run:
    python scripts/midtest_ui_server.py \
        --token-file .macp/control/member-tokens.json

Then open http://127.0.0.1:8770/.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
from collections.abc import Sequence
from http import HTTPStatus
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

API_VERSION = "midtest-ui-proxy/1"
CSRF_HEADER_VALUE = "workspace-v1"
MAX_REQUEST_BYTES = 262_144
MAX_RESPONSE_BYTES = 2_097_152
DEFAULT_UPSTREAM = "http://127.0.0.1:8766"
DEFAULT_PORT = 8770
DEFAULT_TIMEOUT = 240.0

_STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ttf": "font/ttf",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'self'; "
        "img-src 'self' data:; "
        "style-src 'self'; "
        "script-src 'self'; "
        "connect-src 'self'; "
        "font-src 'self'; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    ),
}


class ConfigurationError(ValueError):
    """A startup value is unsafe or unusable."""


def _parse_upstream(raw: str) -> tuple[str, str, int]:
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"}:
        raise ConfigurationError("--upstream must use http:// or https://.")
    if not parts.hostname:
        raise ConfigurationError("--upstream must include a host.")
    if parts.username or parts.password:
        raise ConfigurationError("--upstream must not contain user information.")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ConfigurationError("--upstream must not contain a path, query or fragment.")
    host = parts.hostname
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ConfigurationError(
            "Only a loopback Mid Test backend is accepted for --upstream."
        )
    if host == "localhost" and parts.scheme == "http":
        # The bundled host listens on IPv4 and validates its exact Host header.
        host = "127.0.0.1"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return parts.scheme, host, port


def _read_tokens(path: Path) -> dict[str, str]:
    try:
        raw = path.read_bytes()
    except OSError:
        return {}
    if len(raw) > MAX_REQUEST_BYTES:
        return {}
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(document, dict):
        return {}
    tokens = document.get("tokens", document)
    if not isinstance(tokens, dict):
        return {}
    result: dict[str, str] = {}
    for user_id, token in tokens.items():
        if (
            isinstance(user_id, str)
            and isinstance(token, str)
            and 0 < len(token) <= 256
            and not any(character.isspace() for character in token)
        ):
            result[user_id] = token
    return result


def _pick_token(
    token_file: Path, user_id: str | None
) -> tuple[str | None, str | None]:
    tokens = _read_tokens(token_file)
    if not tokens:
        return None, None
    if user_id:
        token = tokens.get(user_id)
        return (user_id, token) if token else (None, None)
    # Mid Test provisions owner/member/outsider; model settings are owner-only.
    if "owner" in tokens:
        return "owner", tokens["owner"]
    selected = next(iter(tokens.items()))
    return selected


def _json_error(code: str) -> bytes:
    return json.dumps(
        {"api_version": API_VERSION, "error": {"code": code}},
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")


class MidtestUIHandler(BaseHTTPRequestHandler):
    server_version = "MidtestUI/1.0"
    sys_version = ""

    # Configured by the factory.
    static_root: Path
    upstream_scheme: str
    upstream_host: str
    upstream_port: int
    upstream_timeout: float
    token_file: Path
    requested_user_id: str | None
    authority: str
    origin: str

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, _json_error("method_not_allowed"))

    def do_DELETE(self) -> None:
        self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, _json_error("method_not_allowed"))

    def do_OPTIONS(self) -> None:
        self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, _json_error("cors_disabled"))

    # ---- logging ---------------------------------------------------------

    def log_message(self, _format: str, *_args: object) -> None:
        # Never pass this to the default logger: request headers and bodies
        # may contain the owner token or provider key.
        return

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        safe_path = urlsplit(self.path).path
        print(f"{self.command} {safe_path} -> {code}", file=sys.stderr, flush=True)

    # ---- dispatch --------------------------------------------------------

    def _dispatch(self, method: str) -> None:
        try:
            if not self._same_origin():
                self._send_json(HTTPStatus.FORBIDDEN, _json_error("origin_denied"))
                return
            path = urlsplit(self.path).path
            if path == "/__ui/health":
                if method != "GET":
                    self._send_json(
                        HTTPStatus.METHOD_NOT_ALLOWED,
                        _json_error("method_not_allowed"),
                    )
                    return
                self._health()
                return
            if path.startswith("/v1/"):
                self._proxy(method, path)
                return
            if method not in {"GET", "HEAD"}:
                self._send_json(
                    HTTPStatus.METHOD_NOT_ALLOWED,
                    _json_error("method_not_allowed"),
                )
                return
            self._static(path, head=method == "HEAD")
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # noqa: BLE001 - never leak internals to the browser
            self._send_json(HTTPStatus.BAD_GATEWAY, _json_error("proxy_error"))

    def _same_origin(self) -> bool:
        port = self.server.server_port
        allowed_hosts = {
            self.authority,
            f"localhost:{port}",
            f"[::1]:{port}",
        }
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0] not in allowed_hosts:
            return False
        allowed_origins = {f"http://{host}" for host in allowed_hosts}
        origins = self.headers.get_all("Origin") or []
        return len(origins) <= 1 and (not origins or origins[0] in allowed_origins)

    # ---- health ----------------------------------------------------------

    def _health(self) -> None:
        selected_user, token = _pick_token(self.token_file, self.requested_user_id)
        payload: dict[str, object] = {
            "ok": True,
            "upstream": f"{self.upstream_scheme}://{self.upstream_host}:{self.upstream_port}",
            "owner_token": "configured" if token else "missing",
            "user_id": selected_user if token else None,
        }
        if token:
            try:
                # Reading provider settings is owner-only, makes no model call and
                # proves both reachability and owner scope. 409 is a valid answer
                # in fixed-provider mode; it still proves the host is reachable.
                status, _body, _ctype = self._upstream_request(
                    "GET",
                    "/v1/midtest/provider-config",
                    token,
                    b"",
                    content_type=None,
                    timeout=3.0,
                )
                payload["backend"] = "ok" if status < 500 else "error"
                payload["auth"] = "denied" if status in {401, 403} else "ok"
            except (OSError, TimeoutError, ValueError):
                payload["backend"] = "offline"
                payload["auth"] = "unknown"
        self._send_json(HTTPStatus.OK, json.dumps(payload).encode("utf-8"))

    # ---- proxy -----------------------------------------------------------

    def _proxy(self, method: str, path: str) -> None:
        if method not in {"GET", "POST"}:
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, _json_error("method_not_allowed"))
            return
        if self.headers.get("Transfer-Encoding") is not None:
            self._send_json(HTTPStatus.BAD_REQUEST, _json_error("transfer_encoding_denied"))
            return

        _, token = _pick_token(self.token_file, self.requested_user_id)
        if not token:
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE, _json_error("owner_token_unavailable")
            )
            return

        body = b""
        content_type = None
        if method == "POST":
            lengths = self.headers.get_all("Content-Length") or []
            if len(lengths) != 1 or not lengths[0].isdigit():
                self._send_json(
                    HTTPStatus.LENGTH_REQUIRED, _json_error("content_length_required")
                )
                return
            length = int(lengths[0])
            if not 0 < length <= MAX_REQUEST_BYTES:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE, _json_error("request_too_large")
                )
                return
            body = self.rfile.read(length)
            if len(body) != length:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, _json_error("incomplete_request")
                )
                return
            content_type = "application/json"

        target = self.path
        if not target.startswith("/v1/"):
            target = path
        try:
            status, payload, upstream_type = self._upstream_request(
                method, target, token, body, content_type=content_type
            )
        except (OSError, TimeoutError, ValueError):
            self._send_json(
                HTTPStatus.BAD_GATEWAY, _json_error("upstream_unavailable")
            )
            return

        if upstream_type and "json" not in upstream_type.lower():
            self._send_json(
                HTTPStatus.BAD_GATEWAY, _json_error("invalid_upstream_response")
            )
            return
        self._send_json(status, payload)

    def _upstream_request(
        self,
        method: str,
        target: str,
        token: str,
        body: bytes,
        *,
        content_type: str | None,
        timeout: float | None = None,
    ) -> tuple[int, bytes, str | None]:
        connection_class = (
            HTTPConnection if self.upstream_scheme == "http" else HTTPSConnection
        )
        connection = connection_class(
            self.upstream_host,
            self.upstream_port,
            timeout=timeout or self.upstream_timeout,
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Host": f"{self.upstream_host}:{self.upstream_port}",
        }
        if method == "POST":
            headers["Content-Type"] = content_type or "application/json"
            headers["X-MACP-CSRF"] = CSRF_HEADER_VALUE
            headers["Content-Length"] = str(len(body))
        try:
            connection.request(method, target, body=body if method == "POST" else None, headers=headers)
            response = connection.getresponse()
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise ValueError("upstream response too large")
            return response.status, payload, response.getheader("Content-Type")
        finally:
            connection.close()

    # ---- static ----------------------------------------------------------

    def _static(self, path: str, *, head: bool) -> None:
        if "\x00" in path or "\\" in path:
            self._send_json(HTTPStatus.BAD_REQUEST, _json_error("invalid_path"))
            return
        relative = "index.html" if path in {"", "/"} else path.lstrip("/")
        candidate = (self.static_root / relative).resolve()
        try:
            candidate.relative_to(self.static_root)
        except ValueError:
            self._send_json(HTTPStatus.NOT_FOUND, _json_error("not_found"))
            return
        if not candidate.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, _json_error("not_found"))
            return

        content_type = _STATIC_TYPES.get(candidate.suffix.lower())
        if content_type is None:
            content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        data = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header(
            "Cache-Control",
            "no-store" if candidate.suffix.lower() == ".html" else "no-cache",
        )
        for key, value in _SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()
        if not head:
            self.wfile.write(data)

    # ---- responses -------------------------------------------------------

    def _send_json(self, status: int, payload: bytes) -> None:
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        for key, value in _SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)


class MidtestUIServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        static_root: Path,
        upstream: str,
        token_file: Path,
        user_id: str | None,
        upstream_timeout: float,
    ) -> None:
        scheme, host, port = _parse_upstream(upstream)
        self.static_root = static_root.resolve()
        self.upstream_scheme = scheme
        self.upstream_host = host
        self.upstream_port = port
        self.token_file = token_file
        self.requested_user_id = user_id
        self.upstream_timeout = upstream_timeout

        class BoundHandler(MidtestUIHandler):
            """Per-server handler so parallel tests cannot share secrets/paths."""

            authority = ""
            origin = ""

        BoundHandler.static_root = self.static_root
        BoundHandler.upstream_scheme = scheme
        BoundHandler.upstream_host = host
        BoundHandler.upstream_port = port
        BoundHandler.upstream_timeout = upstream_timeout
        BoundHandler.token_file = token_file
        BoundHandler.requested_user_id = user_id

        super().__init__(server_address, BoundHandler)
        bound_host, bound_port = self.server_address[:2]
        display_host = "127.0.0.1" if bound_host in {"0.0.0.0", "::"} else bound_host
        self.authority = f"{display_host}:{bound_port}"
        self.origin = f"http://{self.authority}"
        BoundHandler.authority = self.authority
        BoundHandler.origin = self.origin


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="midtest_ui_server.py",
        description="Serve the pixel workbench and proxy same-origin JSON to a loopback Mid Test backend.",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Use 0 for an OS-assigned port.")
    parser.add_argument("--upstream", default=DEFAULT_UPSTREAM)
    parser.add_argument(
        "--state",
        type=Path,
        default=Path(".macp/midtest-openai-compatible"),
        help=(
            "Mid Test state directory. The proxy reads member-tokens.json there. "
            "Use .macp/midtest for the fixed hkgai preset."
        ),
    )
    parser.add_argument(
        "--token-file",
        type=Path,
        default=None,
        help=(
            "Explicit member token file. The owner token is read server-side only. "
            "Defaults to <state>/member-tokens.json."
        ),
    )
    parser.add_argument(
        "--user-id",
        default=None,
        help="Member to act as. Defaults to the first entry in the token file.",
    )
    parser.add_argument(
        "--upstream-timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help="Seconds to wait for the backend. Default 240; model calls may take over 90s.",
    )
    parser.add_argument(
        "--static-dir",
        type=Path,
        default=_project_root() / "web",
        help="Directory containing index.html.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        print("Refusing to bind a non-loopback host.", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65_535:
        print("--port must be between 0 and 65535.", file=sys.stderr)
        return 2
    if not 0 < args.upstream_timeout <= 900:
        print("--upstream-timeout must be between 0 and 900 seconds.", file=sys.stderr)
        return 2
    static_dir = args.static_dir.resolve()
    if not (static_dir / "index.html").is_file():
        print(f"Missing {static_dir / 'index.html'}.", file=sys.stderr)
        return 2
    try:
        _parse_upstream(args.upstream)
    except ConfigurationError as error:
        print(str(error), file=sys.stderr)
        return 2

    state_dir = args.state
    if not state_dir.is_absolute():
        state_dir = (_project_root() / state_dir).resolve()
    token_file = args.token_file or (state_dir / "member-tokens.json")
    if not token_file.is_absolute():
        token_file = (_project_root() / token_file).resolve()
    selected_user, token = _pick_token(token_file, args.user_id)
    if not token:
        print(
            f"No usable owner token in {token_file}. The UI will start, but /v1 "
            "requests return owner_token_unavailable until the file exists. "
            "Start the Mid Test backend with the matching --state first.",
            file=sys.stderr,
        )
    else:
        print(
            f"Using workspace member {selected_user!r} from {token_file} (token not printed).",
            file=sys.stderr,
        )

    try:
        server = MidtestUIServer(
            (args.host, args.port),
            static_root=static_dir,
            upstream=args.upstream,
            token_file=token_file,
            user_id=args.user_id,
            upstream_timeout=args.upstream_timeout,
        )
    except OSError as error:
        print(f"Cannot bind: {error}", file=sys.stderr)
        return 2

    print(
        f"Pixel Software Works: http://{server.authority}/  ->  {args.upstream}",
        file=sys.stderr,
    )
    print(
        "Browser requests are same-origin; the owner token stays in this process.",
        file=sys.stderr,
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
