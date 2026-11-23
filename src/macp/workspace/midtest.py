"""Run a local Mid Test host or send an authenticated software-group command."""

from __future__ import annotations

import argparse
import json
from http.server import HTTPServer
from pathlib import Path
from urllib.parse import urlencode

from macp.workspace.__main__ import _http_request
from macp.workspace.midtest_contract import HUMANS, ROLES
from macp.workspace.midtest_host import PREFIX, MidTestHost
from macp.workspace.service import APIError, WorkspaceRequestHandler

DEFAULT_STATE = Path(".macp/midtest")
DEFAULT_URL = "http://127.0.0.1:8766"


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
    serve = sub.add_parser("serve", help="Open or create private Mid Test state (fake only).")
    serve.add_argument("--state", type=Path, default=DEFAULT_STATE)
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--provider", choices=("fake",), default="fake")

    for name in ("create-group", "ask", "answer", "group", "history", "artifact"):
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
            cmd.add_argument("--text", required=True)
        if name == "ask":
            cmd.add_argument("--role", required=True, choices=ROLES)
        if name == "answer":
            cmd.add_argument("--reply-to", required=True, help="ID of the scoped role reply.")
        if name == "history":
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
            with MidTestHost(args.state) as host, MidTestHTTPServer(host, args.port) as server:
                print(json.dumps({"api": server.origin, "provider": "fake", "hkgai": "not_run"}), flush=True)
                try:
                    server.serve_forever(poll_interval=0.2)
                except KeyboardInterrupt:
                    pass
            return 0
        if args.token_file is None:
            args.token_file = args.state / "member-tokens.json"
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
            elif args.command == "history":
                query.update(after=args.after, limit=args.limit)
            route = args.command + "?" + urlencode(query)
        status, response = _http_request(args, "GET" if payload is None else "POST", PREFIX + route, payload)
        print(json.dumps(response, ensure_ascii=True, indent=2))
        return 0 if status == 200 else 1
    except (APIError, OSError, ValueError, KeyError):
        parser.exit(2, "Mid Test command failed; check local host, state path, credentials and arguments.\n")


if __name__ == "__main__":
    raise SystemExit(main())
