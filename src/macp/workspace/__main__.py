"""Local workspace CLI; no changes to the frozen macp CLI or offline demo."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import Sequence
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m macp.workspace",
        description="Authenticated local workspace and recoverable v1 intake.",
        epilog=(
            "Fake admission is not isolated repair acceptance. Real Docker tools, "
            "rendered views, and Week 3 review remain separate gates."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Serve a single-host loopback JSON API.")
    serve.add_argument("--provider", choices=("fake",), default="fake")
    serve.add_argument("--database", type=Path, default=Path(".macp/workspace.sqlite3"))
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--token-file", type=Path, default=Path(".macp/control/member-tokens.json"))
    serve.add_argument("--execution-root", type=Path, default=Path(".macp/workspaces"))
    demo = commands.add_parser("demo", help="Exercise persisted chat, claim and v1 admission.")
    demo.add_argument("--provider", choices=("fake",), default="fake")
    demo.add_argument(
        "--retain-state", type=Path, metavar="NEW_LOCAL_DIR",
        help="For --fixture only: retain this Run and private credentials in a new child of an existing trusted local directory.",
    )
    for entry in (serve, demo):
        entry.add_argument("--fixture", choices=("inclusive-sum",), help="Enable the fixed real-Docker Coder exercise.")
        entry.add_argument("--image", help="Existing trusted local fixture image to resolve by ID (no pull).")
    request = commands.add_parser("request", help="Make an authenticated local API request.")
    request.add_argument("--url", default="http://127.0.0.1:8765")
    request.add_argument("--method", choices=("GET", "POST"), default="GET")
    request.add_argument("--path", default="/v1/bootstrap")
    request.add_argument("--json", default=None, dest="json_body")
    request.add_argument("--token-file", type=Path, default=Path(".macp/control/member-tokens.json"))
    request.add_argument("--user-id", required=True)
    return parser


def _serve(args: argparse.Namespace) -> int:
    from macp.workspace.service import (
        WorkspaceHTTPServer,
        WorkspaceService,
        write_member_tokens,
    )

    if not 0 <= args.port <= 65535:
        raise ValueError("Invalid port.")
    _validate_host_paths(args.database, args.token_file, args.execution_root)
    if getattr(args, "fixture", None):
        from macp.workspace.fixture_host import (
            DEFAULT_IMAGE,
            fixture_paths,
            open_fixture_service,
        )

        fixture_paths(args.database, args.execution_root, args.token_file)
        host = open_fixture_service(args.database, args.execution_root, image=args.image or DEFAULT_IMAGE)
    else:
        host = WorkspaceService(args.database)
    with host as service:
        write_member_tokens(service, args.token_file, execution_root=args.execution_root)
        with WorkspaceHTTPServer(("127.0.0.1", args.port), service) as server:
            print(json.dumps({
                "api": server.origin,
                "token_file": str(args.token_file.resolve()),
                "workspace_id": service.setup.workspace.workspace_id,
                "execution": "fixed_docker_fixture" if args.fixture else "fake_admission_only",
                "image_id": service.origin.image_id if args.fixture else None,
            }), flush=True)
            try:
                server.serve_forever(poll_interval=0.25)
            except KeyboardInterrupt:
                pass
    return 0


def _validate_host_paths(database: Path, token_file: Path, execution_root: Path) -> None:
    """Reject predictable configuration failures before credential provisioning."""
    data_path, token_path, execution_path = (
        database.resolve(), token_file.resolve(), execution_root.resolve()
    )
    if token_path.is_relative_to(execution_path) or data_path.is_relative_to(execution_path):
        raise ValueError("Host database and token files must remain outside execution workspaces.")
    reserved = {data_path, *(Path(str(data_path) + suffix) for suffix in ("-wal", "-shm", ".writer.lock"))}
    if (
        token_path in reserved
        or token_path.is_relative_to(data_path)
        or data_path.is_relative_to(token_path)
    ):
        raise ValueError("The token file cannot overlap host storage paths.")
    for candidate in (database, token_file):
        if candidate.exists() and not candidate.is_file():
            raise ValueError("Host control paths must name regular files.")
        if candidate.is_symlink():
            raise ValueError("Host control files cannot be symbolic links.")
        for parent in candidate.absolute().parents:
            if parent.exists() and not parent.is_dir():
                raise ValueError("A host control file has a non-directory parent.")
    if not database.exists() and token_file.exists():
        raise ValueError("A new workspace cannot overwrite an existing token file.")


def _local_parent(parent: Path) -> bool:
    """Reject mapped drives, network mounts, and storage of unknown locality."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
        drive_type.argtypes, drive_type.restype = (wintypes.LPCWSTR,), wintypes.UINT
        return drive_type(parent.anchor) in (2, 3, 6)  # removable, fixed, RAM disk
    if sys.platform.startswith("linux"):
        # Choose the actual mount containing the existing parent, not just "/".
        local_types = {
            "ext2", "ext3", "ext4", "xfs", "btrfs", "tmpfs", "ramfs", "overlay",
            "zfs", "f2fs", "jfs", "reiserfs", "bcachefs", "vfat", "exfat", "ntfs3",
        }
        matches = []
        with Path("/proc/self/mountinfo").open(encoding="utf-8") as mounts:
            for line in mounts:
                before, after = line.rstrip("\n").split(" - ", 1)
                point = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), before.split()[4]))
                if parent.is_relative_to(point):
                    matches.append((len(point.parts), after.split()[0]))
        return bool(matches and max(enumerate(matches), key=lambda pair: (pair[1][0], pair[0]))[1][1] in local_types)
    # Where no trusted native mount check is available, do not retain credentials.
    return False


def _new_state_path(path: Path) -> Path:
    spelling, win = str(path), PureWindowsPath(path)
    if (
        not path.name or path.name in (".", "..") or ".." in path.parts
        or spelling.startswith(("//", "\\\\")) or win.drive.startswith("\\\\")
        or ":" in spelling.removeprefix(win.drive) or (win.drive and not win.is_absolute())
        or (os.name != "nt" and win.drive) or (os.name == "nt" and win.root and not win.drive)
    ):
        raise ValueError("Choose a new local state directory, not a share, URL or device.")
    target = path.absolute()
    for node in target.parents:
        metadata = node.lstat()
        if (
            not stat.S_ISDIR(metadata.st_mode) or node.is_symlink()
            or getattr(metadata, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        ):
            raise ValueError("The state directory needs an existing, non-linked parent.")
    if os.path.lexists(target) or not _local_parent(target.parent):
        raise ValueError("The state directory must be new, on verified local storage.")
    return target


@contextmanager
def _demo_directory(retain: Path | None):
    if retain is None:
        with tempfile.TemporaryDirectory(prefix="macp-workspace-demo-") as directory:
            yield Path(directory)
        return
    target = _new_state_path(retain)
    target.mkdir(mode=0o700, exist_ok=False)
    identity = target.lstat()
    try:
        yield target
    except Exception:
        # The fixture factory checks Docker/image before creating any host files.
        # Reclaim *only* the same newly reserved, still-empty directory. Never
        # recursively remove state, an existing user directory or a replacement.
        try:
            current = target.lstat()
            if os.path.samestat(current, identity) and stat.S_ISDIR(current.st_mode):
                target.rmdir()
        except OSError:
            pass
        raise


def _demo(args: argparse.Namespace) -> int:
    from macp.workspace.fixture_host import (
        DEFAULT_IMAGE,
        FIXTURE_CRITERIA,
        FIXTURE_OBJECTIVE,
        open_fixture_service,
    )
    from macp.workspace.service import WorkspaceService, write_member_tokens

    retain = getattr(args, "retain_state", None)
    with _demo_directory(retain) as directory:
        database, scratch = directory / "workspace.sqlite3", directory / "scratch"
        token_file = directory / "control" / "member-tokens.json"
        if retain is not None:
            from macp.workspace.fixture_host import fixture_paths

            _validate_host_paths(database, token_file, scratch)
            fixture_paths(database, scratch, token_file)
        host = (open_fixture_service(database, scratch, image=args.image or DEFAULT_IMAGE)
                if args.fixture else WorkspaceService(database))
        with host as service:
            if retain is not None:
                write_member_tokens(service, token_file, execution_root=scratch)
            token = next(iter(service.setup.tokens.values()))
            thread_id = service.setup.thread.thread_id

            def post(path: str, payload: dict[str, object]) -> dict:
                return service.request(token, "POST", path, json.dumps(payload).encode())["data"]

            message = post("/v1/messages", {
                "thread_id": thread_id,
                "body": "Repair the inclusive sum fixture and retain trusted checks.",
                "idempotency_key": "demo-message",
            })
            item = post("/v1/items", {
                "source_message_id": message["message_id"],
                "teammate_id": "teammate_coder",
                "objective": FIXTURE_OBJECTIVE,
                "acceptance_criteria": list(FIXTURE_CRITERIA),
                "idempotency_key": "demo-submit",
            })
            claim = post("/v1/claims", {
                "work_item_id": item["work_item_id"],
                "expected_revision": item["revision"],
                "idempotency_key": "demo-claim",
            })
            replay = post("/v1/claims", {
                "work_item_id": item["work_item_id"],
                "expected_revision": item["revision"],
                "idempotency_key": "demo-claim",
            })
            queued = service.request(
                token, "GET", f"/v1/item?work_item_id={item['work_item_id']}"
            )["data"]
            started = post("/v1/start", {
                "work_item_id": item["work_item_id"],
                "expected_revision": queued["revision"],
                "idempotency_key": "demo-start",
            })
            persisted = service.request(
                token, "GET", f"/v1/item?work_item_id={item['work_item_id']}"
            )["data"]
            events = service.request(token, "GET", "/v1/events")["data"]
            evidence = service.request(
                token, "GET", f"/v1/evidence?work_item_id={item['work_item_id']}"
            )["data"]
            coder_tools = sum(
                entry.kind == "execute" and entry.originating_attempt_id == claim["binding"]["attempt_id"]
                for entry in service.runtime.list_outbox(claim["binding"]["run_id"])
            )
            stages = evidence["coding_stages"]
            captured = bool(stages and (stages[-1]["stage"].get("check_origin") or {}).get("backend") == "docker")
            finals = evidence.get("root_checks", [])
            verified = bool(finals and finals[-1]["root_final_validation"] == "accepted"
                            and finals[-1]["check_origin"]["backend"] == "docker" and evidence["run_state"] == "succeeded")
            print(json.dumps({
                "api_version": "workspace-api/1",
                "work_item_id": item["work_item_id"],
                "claim": claim,
                "same_binding_on_replay": claim["binding"] == replay["binding"],
                "start_command": started["command"],
                "model_requests": started["command"]["model_requests"],
                "worker_decision": started["command"]["decision_kind"],
                "worker_error": started["command"]["error_code"],
                "execution_outcome": persisted["execution_outcome"],
                "waiting_reason": persisted["waiting_reason"],
                "event_count": len(events["events"]),
                "maximum_model_concurrency": service.bridge.controller.max_observed_model_concurrency,
                "coder_tool_requests": coder_tools,
                "tool_requests": sum(entry.kind == "execute" for entry in service.runtime.list_outbox(claim["binding"]["run_id"])),
                "isolated_repair": "root_verified" if verified else "coder_check_recorded" if captured else "not_run",
                "fixture": args.fixture,
                "image_id": service.origin.image_id if args.fixture else None,
                "coding_stages": stages,
                "root_checks": finals,
                "root_task_state": evidence["root_task_state"],
                "run_state": evidence["run_state"],
                "delivery_accepted": False,
                **({"retained_state": str(directory)} if retain is not None else {}),
            }, indent=2))
            return 0 if not args.fixture or (captured and verified) else 1


def _request(args: argparse.Namespace) -> int:
    from macp.workspace.service import (
        CSRF_HEADER_VALUE,
        MAX_REQUEST_BYTES,
        read_member_tokens,
    )

    address = urlsplit(args.url)
    if (
        address.scheme != "http"
        or address.hostname != "127.0.0.1"
        or address.username
        or address.password
        or address.path not in ("", "/")
        or address.query
        or address.fragment
    ):
        raise ValueError("Only an uncredentialed HTTP IPv4 loopback URL is allowed.")
    if not args.path.startswith("/v1/") or args.path.startswith("//"):
        raise ValueError("A workspace API path is required.")
    credentials = read_member_tokens(args.token_file)
    token = credentials["tokens"][args.user_id]
    if not isinstance(token, str) or not token:
        raise ValueError("Invalid member token.")
    headers = {"Authorization": f"Bearer {token}"}
    body = None
    if args.method == "POST":
        if args.json_body is None:
            raise ValueError("POST requires --json.")
        body = json.dumps(json.loads(args.json_body)).encode()
        if len(body) > MAX_REQUEST_BYTES:
            raise ValueError("The request body is too large.")
        headers.update({"Content-Type": "application/json", "X-MACP-CSRF": CSRF_HEADER_VALUE})
    elif args.json_body is not None:
        raise ValueError("GET cannot contain a request body.")
    # A fixed fixture start can wait for a Coder check followed by a separate
    # root check and bounded teardown. Short read timeouts are fine for polling.
    timeout = 240 if args.method == "POST" and args.path == "/v1/start" else 10
    connection = HTTPConnection(address.hostname, address.port or 80, timeout=timeout)
    try:
        connection.request(args.method, args.path, body=body, headers=headers)
        response = connection.getresponse()
        content = response.read(1024 * 1024)
        print(json.dumps(json.loads(content), indent=2))
        return 0 if response.status == 200 else 1
    finally:
        connection.close()


def main(argv: Sequence[str] | None = None) -> int:
    from macp.workspace.fixture_host import FixtureUnavailable

    parser = _parser()
    args = parser.parse_args(argv)
    if getattr(args, "image", None) and not getattr(args, "fixture", None):
        parser.error("--image requires --fixture inclusive-sum")
    if getattr(args, "retain_state", None) is not None and not getattr(args, "fixture", None):
        parser.error("--retain-state requires --fixture inclusive-sum")
    try:
        if args.command == "serve":
            return _serve(args)
        if args.command == "demo":
            return _demo(args)
        return _request(args)
    except FixtureUnavailable as exc:
        parser.exit(1, f"Fixture NOT RUN: {exc}. No host fallback.\n")
    except Exception:  # noqa: BLE001 - no credentials, request body or host traceback.
        parser.exit(1, "Workspace command failed; check local configuration and prerequisites.\n")


if __name__ == "__main__":
    raise SystemExit(main())
