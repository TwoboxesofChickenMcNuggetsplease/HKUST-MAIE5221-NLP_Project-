"""Serve the local Multitask workbench without starting a course host."""

from __future__ import annotations

import argparse
import json
import re
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from macp.workspace.live_generic import (
    MAX_QUESTION_BYTES,
    RUN_ID,
    LiveGenericRuns,
    RunProblem,
)
from macp.workspace.live_plan import MAX_SKILL_BYTES, Skill, parse_skill

HOST = "127.0.0.1"
PORT = 8773
_MAX_POST_BYTES = 6 * (MAX_QUESTION_BYTES + MAX_SKILL_BYTES) + 1024
_RUN_PREFIX = rf"/api/runs/(?P<run_id>{RUN_ID.pattern})"
_RUN_PATH = re.compile(
    _RUN_PREFIX
    + r"(?:/(?P<kind>download|export)"
    + r"|/steps/(?P<step>[A-Za-z][A-Za-z0-9_-]{0,63})"
    + r"|/files/(?P<file>[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.[A-Za-z0-9]{1,12}))?"
)
_SUBMIT_FIELDS = {
    "question",
    "run_id",
    "skill",
    "preview",
    "provider_revision",
    "hybrid",
    "max_roles",
    "max_steps",
    "output_extension",
    "max_rounds",
    "max_calls",
    "quality_review",
    "session_id",
    "artifact_version",
}
_ACTION_FIELDS = {
    # Required keys and permitted extras. Never forward arbitrary keyword arguments.
    "confirm": (set(), {"tool_grants", "web_sources"}),
    "cancel": (set(), set()),
    "resume": (set(), {"provider_revision"}),
    "retry": ({"step_id"}, {"provider_revision", "acknowledge_unknown"}),
}
_ACTION_PATH = re.compile(_RUN_PREFIX + "/(" + "|".join(_ACTION_FIELDS) + ")")
_ATTACHMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.[A-Za-z0-9]{1,12}")
_ASSETS = {
    "/": ("workbench.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "font-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate request fields.")
    return fields


def _examples() -> list[dict]:
    """Only project-owned documents, never arbitrary paths from a request."""
    folder = PROJECT_ROOT / "configs" / "macp" / "multitask"
    examples = []
    for path in sorted(folder.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        item = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(item, dict)
            or set(item) != {"id", "title", "description", "question", "skill"}
            or item["id"] != path.stem
            or not isinstance(parse_skill(item["skill"]), Skill)
        ):
            raise ValueError("Invalid workbench example document.")
        examples.append(item)
    return examples


class WorkbenchHandler(BaseHTTPRequestHandler):
    server: LiveGenericServer
    timeout = 10.0
    server_version = "LocalWorkbench"
    sys_version = ""

    def log_message(self, format: str, *args) -> None:
        # Neither the raw request target nor any request data belongs in a log.
        return

    def _send(
        self, status: int, mime: str, data: bytes, *, filename: str | None = None
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                _CSP if filename is None else "sandbox; default-src 'none'",
            )
            self.send_header("Referrer-Policy", "no-referrer")
            if filename is not None:
                self.send_header(
                    "Content-Disposition", f'attachment; filename="{filename}"'
                )
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        except (ConnectionError, TimeoutError):
            # A tab can close during a poll; the independent run is not canceled or replayed.
            pass

    def _reply_json(self, status: int, data: dict) -> None:
        self._send(
            status,
            "application/json; charset=utf-8",
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
        )

    def _problem(self, status: int, code: str, message: str) -> None:
        self._reply_json(status, {"error": {"code": code, "message": message}})

    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ) -> None:
        self._problem(
            code, "invalid_http_request", "This HTTP request is not supported."
        )

    def _local(self, *, write: bool = False) -> bool:
        expected = f"{HOST}:{self.server.server_port}"
        origins = self.headers.get_all("Origin")
        if self.headers.get_all("Host") != [expected] or (
            (write or origins is not None) and origins != [f"http://{expected}"]
        ):
            self._problem(
                403,
                "local_origin_required",
                "Open the workbench directly at its 127.0.0.1 address.",
            )
            return False
        return True

    def do_GET(self) -> None:
        if not self._local():
            return
        asset = self.server.assets.get(self.path)
        if asset is not None:
            mime, data = asset
            self._send(200, mime, data)
            return
        if self.path == "/api/examples":
            self._reply_json(200, {"examples": self.server.examples})
            return
        if self.path == "/api/provider-config":
            self._reply_json(200, self.server.runs.configuration())
            return
        try:
            runs = self.server.runs
            if self.path == "/api/sessions":
                self._reply_json(200, {"sessions": runs.history()})
                return
            match = _RUN_PATH.fullmatch(self.path)
            if match is not None:
                run_id = match["run_id"]
                if match["kind"] == "download":
                    download = runs.download(run_id)
                elif match["kind"] == "export":
                    download = runs.attachment(run_id, "export")
                elif match["step"]:
                    download = runs.attachment(run_id, "steps", match["step"])
                elif match["file"]:
                    download = runs.attachment(run_id, "files", match["file"])
                else:
                    result = runs.status(run_id)
                    if result is not None:
                        self._reply_json(200, result)
                        return
                    download = None
                if download is not None and _ATTACHMENT_NAME.fullmatch(download[0]):
                    filename, data = download
                    self._send(200, "application/octet-stream", data, filename=filename)
                    return
        except RunProblem as exc:
            self._problem(exc.status, exc.code, exc.message)
            return
        except OSError:
            self._problem(
                500,
                "local_storage_error",
                "Could not read the local run record. Nothing was resubmitted.",
            )
            return
        self._problem(404, "not_found", "No matching run or attachment is available.")

    do_HEAD = do_GET

    def do_POST(self) -> None:
        # An unread POST body can reset the connection on Windows, losing a
        # rejection such as 403. Consume only a bounded body; do not decode
        # or act on it until the origin, route and CSRF checks have passed.
        lengths = self.headers.get_all("Content-Length")
        if (
            self.headers.get_all("Transfer-Encoding")
            or not lengths
            or len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,7}", lengths[0])
        ):
            self._problem(
                400,
                "invalid_body_length",
                "The request length could not be determined.",
            )
            return
        length = int(lengths[0])
        if length > _MAX_POST_BYTES:
            self._problem(
                413,
                "request_body_too_large",
                "The request exceeds the workbench limit.",
            )
            return
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                self._problem(
                    408,
                    "incomplete_request",
                    "The request was incomplete and was not sent.",
                )
                return
        except (ConnectionError, TimeoutError):
            self._problem(
                408,
                "incomplete_request",
                "The question was not fully received and was not sent.",
            )
            return
        if not self._local(write=True):
            return
        operation = _ACTION_PATH.fullmatch(self.path)
        if not operation and self.path not in ("/api/runs", "/api/provider-config"):
            self._problem(404, "not_found", "This route is not supported.")
            return
        if self.path == "/api/provider-config" and self.headers.get_all(
            "X-MACP-CSRF"
        ) != ["workspace-v1"]:
            self._problem(
                403, "csrf_required", "Save settings from this workbench only."
            )
            return
        if self.headers.get_content_type() != "application/json":
            self._problem(415, "json_required", "The request must be JSON.")
            return
        try:
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            self._problem(400, "invalid_json", "Could not read the UTF-8 JSON input.")
            return
        if not isinstance(body, dict):
            self._problem(400, "invalid_fields", "Expected a JSON object.")
            return
        try:
            if self.path == "/api/provider-config":
                self._reply_json(200, self.server.runs.configure(body))
                return
            if operation:
                run_id, action = operation.groups()
                required, optional = _ACTION_FIELDS[action]
                if not required <= body.keys() <= required | optional:
                    self._problem(
                        400, "invalid_fields", "Invalid fields for this operation."
                    )
                    return
                if action == "confirm":
                    started, state = self.server.runs.confirm(run_id, **body)
                else:
                    started, state = self.server.runs.control(run_id, action, **body)
            elif {"question", "run_id"} <= body.keys() <= _SUBMIT_FIELDS:
                started, state = self.server.runs.submit(**body)
            else:
                self._problem(
                    400, "invalid_fields", "Invalid fields for this operation."
                )
                return
        except RunProblem as exc:
            self._problem(exc.status, exc.code, exc.message)
        except OSError:
            self._problem(
                500,
                "local_storage_error",
                "Could not save a local record. Check the run status before trying again.",
            )
        else:
            self._reply_json(HTTPStatus.ACCEPTED if started else HTTPStatus.OK, state)


class LiveGenericServer(ThreadingHTTPServer):
    """Serve only explicit UI assets and safe run APIs, never a state directory."""

    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, runs: LiveGenericRuns, *, port: int = PORT) -> None:
        if port in (8770, 8771, 8772):
            raise ValueError("The course entry points are reserved.")
        self.runs = runs
        self.examples = _examples()
        web = PROJECT_ROOT / "web" / "live-generic"
        self.assets = {
            path: (mime, (web / name).read_bytes())
            for path, (name, mime) in _ASSETS.items()
        }
        font = web.parent / "assets" / "fonts" / "PressStart2P-Regular.ttf"
        self.assets["/pixel.ttf"] = ("font/ttf", font.read_bytes())
        super().__init__((HOST, port), WorkbenchHandler)

    def handle_error(self, request, client_address) -> None:
        # Do not let BaseServer dump a traceback containing local/provider input.
        print(
            "Local workbench request failed; check its run status before submitting again.",
            file=sys.stderr,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port",
        type=int,
        default=PORT,
        help="Loopback port. Non-default ports use a separate local run store.",
    )
    port = parser.parse_args().port
    if not 1024 <= port <= 65535 or port in (8770, 8771, 8772):
        parser.error("Choose an unreserved port from 1024 to 65535.")
    store = "live-generic" if port == PORT else f"live-generic-{port}"
    runs = LiveGenericRuns(PROJECT_ROOT / ".macp" / store)
    try:
        with LiveGenericServer(runs, port=port) as server:
            print(
                f"http://{HOST}:{server.server_port}  -  MACP Multitask",
                flush=True,
            )
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except OSError:
        print(
            f"Cannot start the local workbench. Check that {HOST}:{port} is free and UI assets exist.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
