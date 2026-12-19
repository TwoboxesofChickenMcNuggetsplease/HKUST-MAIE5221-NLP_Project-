"""Run a local Mid Test host or send an authenticated course-group command."""

from __future__ import annotations

import argparse
import json
import os
import stat
from http.server import HTTPServer
from pathlib import Path, PureWindowsPath
from urllib.parse import urlencode

from pydantic import TypeAdapter

from macp.workspace.__main__ import _http_request
from macp.workspace.midtest_contract import HUMANS, MAX_QUESTION_BYTES, Text
from macp.workspace.midtest_course_specs import SCENARIO_NUMBERS, SCENARIOS
from macp.workspace.midtest_host import PREFIX, MidTestHost
from macp.workspace.midtest_roles import ALL_ROLES
from macp.workspace.service import APIError, WorkspaceRequestHandler

DEFAULT_STATE = Path(".macp/midtest")
DEFAULT_COMPATIBLE_STATE = Path(".macp/midtest-openai-compatible")
DEFAULT_URL = "http://127.0.0.1:8766"
_INPUT_TEXT = TypeAdapter(Text)


def _read_text_file(path: Path) -> str:
    """Read only an explicitly selected, bounded local regular file; preserve its UTF-8."""
    win = PureWindowsPath(path)
    parts = win.parts[1:] if win.anchor else win.parts
    if (win.drive.startswith("\\\\") or (win.drive and not win.root) or not parts
            or any(p == ".." or ":" in p or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved()
                   for p in parts)):
        raise ValueError("Unsafe local input path.")
    path = path.absolute()
    for ancestor in (*reversed(path.parents), path):
        info = ancestor.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Input must not traverse links or reparse points.")
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_QUESTION_BYTES:
        raise ValueError("Expected a bounded regular text file.")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as src:
        opened = os.fstat(src.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            raise ValueError("Input file changed before reading.")
        raw = src.read(MAX_QUESTION_BYTES + 1)
    if len(raw) > MAX_QUESTION_BYTES or raw.startswith(b"\xef\xbb\xbf") or b"\x00" in raw:
        raise ValueError("Expected bounded UTF-8 text without a BOM.")
    return raw.decode("utf-8")


class MidTestHTTPServer(HTTPServer):
    """The same strict Host/Origin/bearer/CSRF handler. No Week 3 runtime or routes."""

    allow_reuse_address = False

    def __init__(self, host: MidTestHost, port: int):
        if not 0 <= port <= 65535:
            raise ValueError("Invalid port.")
        self.call_service = host.request
        super().__init__(("127.0.0.1", port), WorkspaceRequestHandler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.authority}"

    def get_request(self):
        conn, peer = super().get_request()
        conn.settimeout(5)
        return conn, peer


def _parser():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Start 'serve'; then 'create-group --key g1 --name Software --invite member'; "
            "use the returned group_id in 'ask --key q1 --group GROUP_ID --role lead --text QUESTION'."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="Open or create private Mid Test state.")
    serve.add_argument("--state", type=Path, help="Trusted local state directory; defaults by provider and scenario.")
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--scenario", choices=tuple(SCENARIO_NUMBERS), default="software",
                       help="Use this course roster for all groups in this state (default: software).")
    serve.add_argument("--provider", choices=("fake", "b-mock", "hkgai", "openai-compatible"), default="fake",
                       help="Use hkgai for the fixed course gateway or openai-compatible for owner configuration.")
    serve.add_argument("--course-archive", type=Path, help="Local Mid_Test.zip for live role prompts.")
    serve.add_argument("--max-output-tokens", type=int, help="Live output limit per turn (default: 4096).")

    for name in ("create-group", "ask", "answer", "group", "history", "artifact", "receipts"):
        cmd = sub.add_parser(name)
        cmd.add_argument(
            "--state",
            type=Path,
            default=DEFAULT_STATE,
            help="Trusted local operator's state directory (default credential source).",
        )
        cmd.add_argument(
            "--token-file",
            type=Path,
            help="Use a private per-member credential file without opening the operator's token bundle.",
        )
        cmd.add_argument("--url", default=DEFAULT_URL)
        cmd.add_argument("--user", dest="user_id", choices=HUMANS, default="owner")
        if name in ("create-group", "ask", "answer"):
            cmd.add_argument("--key", required=True, help="Per-user idempotency key for this command.")
        if name == "create-group":
            cmd.add_argument("--name", required=True)
            cmd.add_argument("--invite", choices=HUMANS, action="append", default=[])
        else:
            cmd.add_argument("--group", required=True)
        if name in ("ask", "answer"):
            source = cmd.add_mutually_exclusive_group(required=True)
            source.add_argument("--text", help="Literal text to submit, including any surrounding whitespace.")
            source.add_argument("--text-file", type=Path, help="A local UTF-8 file without BOM; preserves CRLF/LF.")
        if name == "ask":
            cmd.add_argument("--role", required=True, choices=ALL_ROLES)
        if name == "answer":
            cmd.add_argument("--reply-to", required=True, help="ID of the scoped role reply.")
        if name in ("history", "receipts"):
            cmd.add_argument("--after", type=int, default=0)
            cmd.add_argument("--limit", type=int, default=32)
        if name == "artifact":
            cmd.add_argument("--artifact-id", required=True)
    return parser


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            scenario_number = SCENARIO_NUMBERS[args.scenario]
            scenario = SCENARIOS[scenario_number]
            adapter = None
            live = args.provider in ("hkgai", "openai-compatible")
            if not live and any(
                v is not None for v in (args.course_archive, args.max_output_tokens)
            ):
                parser.error("Live options require --provider hkgai or openai-compatible.")
            if live:
                from macp.workspace.midtest_live import (
                    configurable_adapter,
                    live_adapter,
                )

                if args.course_archive is None:
                    parser.error(f"--provider {args.provider} requires --course-archive.")
                try:
                    if args.provider == "hkgai":
                        adapter = live_adapter(args.course_archive, args.max_output_tokens, scenario_number=scenario_number)
                    else:
                        adapter = configurable_adapter(
                            args.course_archive, args.max_output_tokens, scenario_number=scenario_number,
                        )
                except ValueError as exc:
                    parser.error(str(exc))
            if args.provider == "b-mock":
                from macp.workspace.midtest_b_bridge import OfflineBGroupAdapter

                adapter = OfflineBGroupAdapter()
            default_state = DEFAULT_COMPATIBLE_STATE if args.provider == "openai-compatible" else DEFAULT_STATE
            if scenario.name != "software":
                default_state = default_state.with_name(f"{default_state.name}-{scenario.name}")
            state = args.state or default_state
            with MidTestHost(state, adapter=adapter, roles=scenario.roles) as host, MidTestHTTPServer(host, args.port) as server:
                print(json.dumps({"api": server.origin, "provider": host.provider, "hkgai": host.hkgai}), flush=True)
                try:
                    server.serve_forever(poll_interval=0.2)
                except KeyboardInterrupt:
                    pass
            return 0
        if args.token_file is None:
            args.token_file = args.state / "member-tokens.json"
        if args.command in ("ask", "answer"):
            args.text = _INPUT_TEXT.validate_python(
                _read_text_file(args.text_file) if args.text_file is not None else args.text
            )
        payload = None
        if args.command == "create-group":
            route, payload = (
                "groups",
                {"name": args.name, "members": args.invite, "idempotency_key": args.key},
            )
        elif args.command == "ask":
            route, payload = (
                "questions",
                {"group_id": args.group, "role": args.role, "text": args.text, "idempotency_key": args.key},
            )
        elif args.command == "answer":
            route, payload = (
                "answers",
                {
                    "group_id": args.group,
                    "reply_to": args.reply_to,
                    "text": args.text,
                    "idempotency_key": args.key,
                },
            )
        else:
            query = {"group_id": args.group}
            if args.command == "artifact":
                query["artifact_id"] = args.artifact_id
            elif args.command in ("history", "receipts"):
                query.update(after=args.after, limit=args.limit)
            route = args.command + "?" + urlencode(query)
        status, response = _http_request(args, "GET" if payload is None else "POST", PREFIX + route, payload)
        print(json.dumps(response, ensure_ascii=True, indent=2))
        return 0 if status == 200 else 1
    except (APIError, OSError, ValueError, KeyError):
        parser.exit(2, "Mid Test command failed; check local host, state path, credentials and arguments.\n")


if __name__ == "__main__":
    raise SystemExit(main())
