"""Authenticated, single-owner loopback API for the additive workspace.

This is a bounded local control endpoint, not an Internet-facing web server.
It owns no second scheduler and never launches workers on reads or chat writes.
Rendered views are a separate Week 2/3 consumer of these JSON DTOs.
"""

from __future__ import annotations

import json
import os
import select
import socket
import stat
import threading
from collections.abc import Mapping
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, TypeAdapter, ValidationError

from macp.adapters.provider_usage import TurnFailure
from macp.contracts.domain import RunId
from macp.runtime.coder_proposals import CoderProposalHooks
from macp.runtime.dispatch import ToolRuntimeConfig
from macp.runtime.engine import RuntimeBlocked
from macp.runtime.evidence import EvidenceRuntimeConfig
from macp.runtime.host_wait import external_call, servicing_controls
from macp.runtime.publication import ExportRuntimeConfig
from macp.storage.sqlite_store import SQLiteStore, StoreError
from macp.workspace.bridge import WorkspaceBridge
from macp.workspace.control_queue import OwnerQueue, QueueUnavailable
from macp.workspace.control_views import bound_run, export_work, work_status
from macp.workspace.driver import CoderWorkflowConfig
from macp.workspace.host_notes import ConfirmNote, EditNote, HostNotes, WithdrawNote
from macp.workspace.models import (
    CancelWorkItem,
    ClaimWorkItem,
    ClarifyWorkItem,
    PostMessage,
    ResumeByRun,
    ReviewDelivery,
    StartWorkItem,
    SubmitWorkItem,
    WorkItemId,
)
from macp.workspace.resume_control import ResumeWorkItem
from macp.workspace.store import (
    WorkspaceAuthorizationError,
    WorkspaceConflictError,
    WorkspaceStore,
)

API_VERSION = "workspace-api/1"
MAX_REQUEST_BYTES = 65536
CSRF_HEADER_VALUE = "workspace-v1"
_OWNER_POLL_INTERVAL = 0.025
_DEADLINE_SWEEP_INTERVAL = 0.5


class _WindowsTokenSecurity:
    """Create and inspect token handles with a protected owner/SYSTEM-only DACL.

    File handles are opened exclusively and the descriptor is supplied at
    CreateFileW, before any credential bytes exist. No inherited ACL, reparse
    point, hardlink, directory, or differently owned file is accepted.
    """

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.ctypes, self.types = ctypes, wintypes
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.security = ctypes.WinDLL("advapi32", use_last_error=True)

        class SecurityAttributes(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.DWORD),
                ("descriptor", wintypes.LPVOID),
                ("inherit_handle", wintypes.BOOL),
            ]

        class TokenUser(ctypes.Structure):
            _fields_ = [("sid", wintypes.LPVOID), ("attributes", wintypes.DWORD)]

        class AclSize(ctypes.Structure):
            _fields_ = [
                ("ace_count", wintypes.DWORD),
                ("bytes_used", wintypes.DWORD),
                ("bytes_free", wintypes.DWORD),
            ]

        class AceHeader(ctypes.Structure):
            _fields_ = [("kind", wintypes.BYTE), ("flags", wintypes.BYTE), ("size", wintypes.WORD)]

        class FileInformation(ctypes.Structure):
            _fields_ = [
                ("attributes", wintypes.DWORD),
                ("created", wintypes.FILETIME),
                ("accessed", wintypes.FILETIME),
                ("written", wintypes.FILETIME),
                ("volume", wintypes.DWORD),
                ("size_high", wintypes.DWORD),
                ("size_low", wintypes.DWORD),
                ("links", wintypes.DWORD),
                ("index_high", wintypes.DWORD),
                ("index_low", wintypes.DWORD),
            ]

        self.SecurityAttributes = SecurityAttributes
        self.TokenUser, self.AclSize, self.AceHeader = TokenUser, AclSize, AceHeader
        self.FileInformation = FileInformation
        pointer = wintypes.LPVOID
        pointer_ref = ctypes.POINTER(pointer)
        handle_ref = ctypes.POINTER(wintypes.HANDLE)
        dword_ref = ctypes.POINTER(wintypes.DWORD)
        functions = (
            (self.kernel.GetCurrentProcess, (), wintypes.HANDLE),
            (self.kernel.CloseHandle, (wintypes.HANDLE,), wintypes.BOOL),
            (self.kernel.LocalFree, (pointer,), pointer),
            (self.kernel.CreateFileW, (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                ctypes.POINTER(SecurityAttributes), wintypes.DWORD, wintypes.DWORD,
                wintypes.HANDLE), wintypes.HANDLE),
            (self.kernel.GetFileInformationByHandle,
                (wintypes.HANDLE, ctypes.POINTER(FileInformation)), wintypes.BOOL),
            (self.security.OpenProcessToken,
                (wintypes.HANDLE, wintypes.DWORD, handle_ref), wintypes.BOOL),
            (self.security.GetTokenInformation,
                (wintypes.HANDLE, ctypes.c_int, pointer, wintypes.DWORD, dword_ref), wintypes.BOOL),
            (self.security.ConvertSidToStringSidW,
                (pointer, ctypes.POINTER(wintypes.LPWSTR)), wintypes.BOOL),
            (self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW,
                (wintypes.LPCWSTR, wintypes.DWORD, pointer_ref, dword_ref), wintypes.BOOL),
            (self.security.GetSecurityInfo,
                (wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, pointer_ref,
                 pointer_ref, pointer_ref, pointer_ref, pointer_ref), wintypes.DWORD),
            (self.security.GetSecurityDescriptorControl,
                (pointer, ctypes.POINTER(wintypes.WORD), dword_ref), wintypes.BOOL),
            (self.security.GetAclInformation,
                (pointer, pointer, wintypes.DWORD, ctypes.c_int), wintypes.BOOL),
            (self.security.GetAce, (pointer, wintypes.DWORD, pointer_ref), wintypes.BOOL),
        )
        for function, arguments, result in functions:
            function.argtypes = arguments
            function.restype = result
        self.user_sid = self._current_sid()

    def _check(self, result: object) -> None:
        if not result:
            raise self.ctypes.WinError(self.ctypes.get_last_error())

    def _sid_text(self, sid: object) -> str:
        output = self.types.LPWSTR()
        self._check(self.security.ConvertSidToStringSidW(sid, self.ctypes.byref(output)))
        try:
            return output.value
        finally:
            self.kernel.LocalFree(self.ctypes.cast(output, self.types.LPVOID))

    def _current_sid(self) -> str:
        token = self.types.HANDLE()
        self._check(self.security.OpenProcessToken(
            self.kernel.GetCurrentProcess(), 0x0008, self.ctypes.byref(token)
        ))
        try:
            required = self.types.DWORD()
            self.security.GetTokenInformation(token, 1, None, 0, self.ctypes.byref(required))
            if not required.value:
                raise OSError("Cannot establish the token-file owner.")
            buffer = self.ctypes.create_string_buffer(required.value)
            self._check(self.security.GetTokenInformation(
                token, 1, buffer, required, self.ctypes.byref(required)
            ))
            return self._sid_text(self.ctypes.cast(
                buffer, self.ctypes.POINTER(self.TokenUser)
            ).contents.sid)
        finally:
            self.kernel.CloseHandle(token)

    def verify(self, handle: object) -> None:
        info = self.FileInformation()
        self._check(self.kernel.GetFileInformationByHandle(handle, self.ctypes.byref(info)))
        if info.attributes & (0x10 | 0x400) or info.links != 1:
            raise PermissionError("A token file must be a private regular non-linked file.")
        owner, dacl, descriptor = (self.types.LPVOID() for _ in range(3))
        error = self.security.GetSecurityInfo(
            handle, 1, 0x00000001 | 0x00000004,
            self.ctypes.byref(owner), None, self.ctypes.byref(dacl), None,
            self.ctypes.byref(descriptor),
        )
        if error:
            raise self.ctypes.WinError(error)
        try:
            control, revision = self.types.WORD(), self.types.DWORD()
            self._check(self.security.GetSecurityDescriptorControl(
                descriptor, self.ctypes.byref(control), self.ctypes.byref(revision)
            ))
            if not dacl or not control.value & 0x1000 or self._sid_text(owner) != self.user_sid:
                raise PermissionError("The token-file owner or protected ACL is unsafe.")
            size = self.AclSize()
            self._check(self.security.GetAclInformation(
                dacl, self.ctypes.byref(size), self.ctypes.sizeof(size), 2
            ))
            if size.ace_count != 2:
                raise PermissionError("The token-file ACL must contain only owner and SYSTEM.")
            allowed = set()
            for index in range(size.ace_count):
                ace = self.types.LPVOID()
                self._check(self.security.GetAce(dacl, index, self.ctypes.byref(ace)))
                header = self.ctypes.cast(ace, self.ctypes.POINTER(self.AceHeader)).contents
                if header.kind != 0 or header.flags or header.size < 20:
                    raise PermissionError("The token-file ACL contains an unsafe entry.")
                mask = self.ctypes.cast(ace.value + 4, self.ctypes.POINTER(self.types.DWORD)).contents.value
                sid = self._sid_text(self.types.LPVOID(ace.value + 8))
                if mask != 0x001F01FF or sid not in {self.user_sid, "S-1-5-18"}:
                    raise PermissionError("The token-file ACL grants unexpected access.")
                allowed.add(sid)
            if allowed != {self.user_sid, "S-1-5-18"}:
                raise PermissionError("The token-file ACL is incomplete.")
        finally:
            self.kernel.LocalFree(descriptor)

    def open(self, target: Path, *, create: bool):
        import msvcrt

        descriptor = self.types.LPVOID()
        handle = None
        attributes = None
        if create:
            self._check(self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                f"O:{self.user_sid}D:P(A;;FA;;;{self.user_sid})(A;;FA;;;SY)",
                1, self.ctypes.byref(descriptor), None,
            ))
            attributes = self.SecurityAttributes(
                self.ctypes.sizeof(self.SecurityAttributes), descriptor, False
            )
        try:
            handle = self.kernel.CreateFileW(
                str(target), 0x80000000 | 0x00020000 | (0x40000000 if create else 0), 0,
                self.ctypes.byref(attributes) if attributes else None,
                1 if create else 3, 0x80 | 0x00200000, None,
            )
            if handle == self.ctypes.c_void_p(-1).value:
                handle = None
                error = self.ctypes.get_last_error()
                if error in (80, 183):
                    raise FileExistsError("The token file already exists.")
                raise self.ctypes.WinError(error)
            self.verify(handle)
            descriptor_number = msvcrt.open_osfhandle(
                handle, os.O_BINARY | (os.O_WRONLY if create else os.O_RDONLY)
            )
            handle = None  # ownership transferred to the CRT descriptor
            return os.fdopen(descriptor_number, "w" if create else "r", encoding="utf-8")
        finally:
            if handle is not None:
                self.kernel.CloseHandle(handle)
            if descriptor:
                self.kernel.LocalFree(descriptor)


def _open_private_token_file(target: Path, *, create: bool):
    if os.name == "nt":
        return _WindowsTokenSecurity().open(target, create=create)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY
    descriptor = os.open(target, flags | os.O_NOFOLLOW, 0o600)
    try:
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
            or metadata.st_nlink != 1
        ):
            raise PermissionError("The token file must be private to its owner.")
        handle = os.fdopen(descriptor, "w" if create else "r", encoding="utf-8")
        descriptor = -1
        return handle
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def read_member_tokens(token_file: Path) -> dict[str, Any]:
    """Verify ownership/ACL on the opened handle before reading credential bytes."""
    with _open_private_token_file(token_file.absolute(), create=False) as handle:
        content = handle.read(MAX_REQUEST_BYTES + 1)
    if len(content) > MAX_REQUEST_BYTES:
        raise ValueError("The member token file is too large.")
    value = json.loads(content)
    if not isinstance(value, dict):
        raise TypeError("The member token file is invalid.")
    return value


class APIError(Exception):
    """A deliberately small public error without request values or secrets."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def json_value(value: Any) -> Any:
    """Convert immutable contract DTOs, without exposing object internals."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, (tuple, list)):
        return [json_value(item) for item in value]
    if isinstance(value, Mapping):
        return {key: json_value(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError("Unsupported API response type.")


class WorkspaceService:
    """Compose both stores on the HTTP server's one synchronous owner thread."""

    def __init__(
        self, database: Path, *, tools: ToolRuntimeConfig | None = None,
        evidence: EvidenceRuntimeConfig | None = None,
        workflow: CoderWorkflowConfig | None = None,
        exports: ExportRuntimeConfig | None = None,
        proposals: CoderProposalHooks | None = None,
        frozen_empty_notes: bool = False,
    ) -> None:
        # Trusted embedding only. HTTP clients and the CLI cannot enable these
        # policies, register schemas, inject evidence, or select an executor.
        self.runtime = SQLiteStore(
            database, tool_argument_models={} if tools is None else tools.argument_models
        )
        try:
            self.workspace = WorkspaceStore(database)
            self.setup = self.workspace.bootstrap()
            self.bridge = WorkspaceBridge(
                self.runtime, self.workspace, tools=tools, evidence=evidence,
                workflow=workflow, exports=exports, proposals=proposals,
            )
            if not frozen_empty_notes:
                self.bridge.note_host = HostNotes(self.workspace)
            self._configure_host()
            self.bridge.reconcile_pending()
            self.workspace.reconcile_starts()
            self.workspace.reconcile_resumes()
        except BaseException:
            if hasattr(self, "workspace"):
                self.workspace.close()
            self.runtime.close()
            raise

    def __enter__(self) -> WorkspaceService:  # noqa: PYI034 - Support Python 3.10.
        return self

    def _configure_host(self) -> None:
        """Trusted hosts may attach read-only receipt resolvers before recovery."""

    def _start_workflow(self, work_item_id: str):
        return self.bridge.dispatch_workflow(work_item_id)

    def _resume(self, member, request):
        from macp.workspace.continue_host import advance, resolve

        command, first = self.workspace.begin_resume(
            member, request, resolve=lambda actor, work_id: resolve(self, actor, work_id))
        if first:
            try:
                result = advance(self, member, command)
            except Exception:  # noqa: BLE001 - an unknown external effect is not replayable.
                self.workspace.finish_resume(command.command_id, "uncertain", None, "resume_outcome_unknown")
                if self.workspace.get_item(member, request.work_item_id).cancel_requested:
                    self.bridge.cancel(request.work_item_id)
                raise APIError(HTTPStatus.SERVICE_UNAVAILABLE, "resume_outcome_unknown") from None
            command = self.workspace.finish_resume(command.command_id, result.state, result.model_requests, result.error_code)
            if self.workspace.get_item(member, request.work_item_id).cancel_requested:
                self.bridge.cancel(request.work_item_id)
        return {"command": command, "item": self.workspace.get_item(member, request.work_item_id)}

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        try:
            self.workspace.close()
        finally:
            self.runtime.close()

    def request(
        self,
        token: str,
        method: str,
        target: str,
        body: bytes = b"",
    ) -> dict[str, Any]:
        """Authenticate before routing; host identity cannot come from JSON."""
        try:
            member = self.workspace.authenticate(token)
        except (WorkspaceAuthorizationError, ValueError):
            raise APIError(HTTPStatus.UNAUTHORIZED, "authentication_required") from None
        try:
            parts = urlsplit(target)
            if parts.scheme or parts.netloc or parts.fragment:
                raise APIError(HTTPStatus.BAD_REQUEST, "invalid_request_target")
            query = parse_qs(parts.query, keep_blank_values=True, strict_parsing=True)
            if method == "GET":
                if body:
                    raise APIError(HTTPStatus.BAD_REQUEST, "unexpected_request_body")
                result = self._read(member, parts.path, query)
            elif method == "POST":
                if query:
                    raise APIError(HTTPStatus.BAD_REQUEST, "unexpected_query")
                if parts.path in {"/v1/start", "/v1/resume"}:
                    if getattr(self, "_dispatch_active", False):
                        raise APIError(HTTPStatus.CONFLICT, "dispatch_already_active")
                    self._dispatch_active = True
                    try:
                        result = self._write(member, parts.path, body)
                    finally:
                        self._dispatch_active = False
                else:
                    result = self._write(member, parts.path, body)
            else:
                raise APIError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed")
            return {"api_version": API_VERSION, "data": json_value(result)}
        except APIError:
            raise
        except WorkspaceAuthorizationError:
            raise APIError(HTTPStatus.FORBIDDEN, "scope_denied") from None
        except WorkspaceConflictError:
            raise APIError(HTTPStatus.CONFLICT, "revision_or_idempotency_conflict") from None
        except TurnFailure as exc:
            if exc.code in {"note_read_unauthorized", "note_edit_unauthorized", "note_scope_mismatch"}:
                raise APIError(HTTPStatus.FORBIDDEN, "scope_denied") from None
            if exc.code in {"note_version_conflict", "note_not_active", "note_limit_exceeded"}:
                raise APIError(HTTPStatus.CONFLICT, exc.code) from None
            if exc.code == "empty_note":
                raise APIError(HTTPStatus.BAD_REQUEST, "invalid_request") from None
            if not exc.code.startswith("note_"):
                raise
            raise APIError(HTTPStatus.SERVICE_UNAVAILABLE, "private_notes_unavailable") from None
        except (ValidationError, ValueError, TypeError, KeyError):
            raise APIError(HTTPStatus.BAD_REQUEST, "invalid_request") from None
        except (StoreError, RuntimeBlocked):
            raise APIError(HTTPStatus.SERVICE_UNAVAILABLE, "runtime_unavailable") from None

    @staticmethod
    def _query(
        query: dict[str, list[str]], allowed: set[str]
    ) -> dict[str, str]:
        if set(query) - allowed or any(len(values) != 1 for values in query.values()):
            raise APIError(HTTPStatus.BAD_REQUEST, "invalid_query")
        return {key: values[0] for key, values in query.items()}

    def _read(self, member: Any, path: str, query: dict[str, list[str]]) -> Any:
        if path in {"/v1/notes", "/v1/note-receipts"}:
            host = self.bridge.note_host
            if host is None:
                raise APIError(HTTPStatus.CONFLICT, "pilot_notes_frozen_empty")
            if path == "/v1/notes":
                values = self._query(query, {"teammate_id"})
                return host.read(member, values["teammate_id"])
            values = self._query(query, {"work_item_id"})
            return host.receipts(member, values["work_item_id"])
        if path == "/v1/bootstrap":
            self._query(query, set())
            setup = self.workspace.describe(member)
            # Token material is never part of an authenticated read DTO either.
            result = json_value(setup)
            result.pop("tokens", None)
            return result
        if path == "/v1/items":
            self._query(query, set())
            return self.workspace.list_items(member, member.workspace_id)
        if path == "/v1/teammates":
            self._query(query, set())
            return self.workspace.roster(member, member.workspace_id)
        if path == "/v1/item":
            values = self._query(query, {"work_item_id"})
            return self.workspace.get_item(member, values["work_item_id"])
        if path == "/v1/evidence":
            values = self._query(query, {"work_item_id"})
            return self.bridge.evidence_view(member, values["work_item_id"])
        if path in {"/v1/status", "/v1/export"}:
            values = self._query(query, {"work_item_id", "run_id"})
            if len(values) != 1:
                raise APIError(HTTPStatus.BAD_REQUEST, "invalid_query")
            if "run_id" in values:
                item_id = self.workspace.visible_item_by_run(member, TypeAdapter(RunId).validate_python(values["run_id"])).work_item_id
            else:
                item_id = TypeAdapter(WorkItemId).validate_python(values["work_item_id"])
            reader = work_status if path == "/v1/status" else export_work
            return reader(self, member, item_id)
        if path in ("/v1/messages", "/v1/events"):
            allowed = {"after", "limit"}
            if path == "/v1/messages":
                allowed.add("thread_id")
            values = self._query(query, allowed)
            after, limit = int(values.get("after", "0")), int(values.get("limit", "100"))
            if not 0 <= after <= 2**63 - 1 or not 1 <= limit <= 100:
                raise APIError(HTTPStatus.BAD_REQUEST, "invalid_cursor")
            if path == "/v1/messages":
                return self.workspace.list_messages(
                    member, values["thread_id"], after=after, limit=limit
                )
            return self.workspace.list_events(
                member, member.workspace_id, after=after, limit=limit
            )
        raise APIError(HTTPStatus.NOT_FOUND, "endpoint_not_found")

    def _write(self, member: Any, path: str, body: bytes) -> Any:
        if not body or len(body) > MAX_REQUEST_BYTES:
            raise APIError(HTTPStatus.BAD_REQUEST, "invalid_request_body")
        note_commands = {"/v1/notes/confirm": ConfirmNote, "/v1/notes/edit": EditNote,
                         "/v1/notes/withdraw": WithdrawNote}
        if path in note_commands:
            host = self.bridge.note_host
            if host is None:
                raise APIError(HTTPStatus.CONFLICT, "pilot_notes_frozen_empty")
            # Concurrent control requests may be serviced while a provider is in
            # flight. An acknowledged withdrawal must not race a prebuilt prompt.
            if getattr(self, "_dispatch_active", False) or self.bridge.controller._model_active:
                raise APIError(HTTPStatus.CONFLICT, "note_change_requires_idle_dispatch")
            return host.apply(member, path.rsplit("/", 1)[1], note_commands[path].model_validate_json(body))
        if path == "/v1/messages":
            return self.workspace.post(member, PostMessage.model_validate_json(body))
        if path == "/v1/items":
            return self.workspace.submit(member, SubmitWorkItem.model_validate_json(body),
                                         root_state=self._work_root_state)
        if path == "/v1/clarifications":
            item = self.workspace.clarify(member, ClarifyWorkItem.model_validate_json(body),
                                          root_state=self._work_root_state)
            if self.bridge.controller.fixed_review:
                self.bridge.project_review_supersession(item.work_item_id)
            return item  # The stable write receipt; status separately shows subsequent projections.
        if path == "/v1/delivery-reviews":
            return self.workspace.review_delivery(member, ReviewDelivery.model_validate_json(body),
                                                  resolve_target=self.bridge.delivery_target)
        if path == "/v1/resume":
            request = TypeAdapter(ResumeWorkItem | ResumeByRun).validate_json(body)
            if isinstance(request, ResumeByRun):
                item = self.workspace.visible_item_by_run(member, request.run_id)
                request = ResumeWorkItem(work_item_id=item.work_item_id, expected_revision=request.expected_revision,
                                         idempotency_key=request.idempotency_key)
            return self._resume(member, request)
        if path == "/v1/claims":
            command = self.workspace.claim(member, ClaimWorkItem.model_validate_json(body))
            bindings = self.workspace.bindings(command.work_item_id)
            # An existing admitted receipt is a read, not fresh execution
            # authority. Replay must not revive expired or cancelled work.
            binding = bindings[0] if bindings else None
            if binding is None and self.workspace.authorize_command(command.command_id):
                binding = self.bridge.reconcile(command.command_id)
            return {"command": self.workspace.command(command.command_id), "binding": binding}
        if path == "/v1/start":
            command, first = self.workspace.begin_start(
                member, StartWorkItem.model_validate_json(body)
            )
            if first:
                try:
                    if self.bridge.workflow is None:
                        turn = external_call(lambda: self.bridge.dispatch_fake(command.work_item_id))
                        state = "applied"
                        record = turn.request_record
                        model_requests = record.request_attempts if record is not None else 0
                        decision_kind = None if turn.decision is None else turn.decision.kind
                        error_code = turn.error_code
                    else:
                        result = self._start_workflow(command.work_item_id)
                        state, model_requests = result.state, result.model_requests
                        decision_kind, error_code = result.decision_kind, result.error_code
                except Exception:  # noqa: BLE001 - uncertain starts never silently retry.
                    item = self.workspace.work_item(command.work_item_id)
                    if item is not None and item.cancel_requested:
                        self.bridge.cancel(item.work_item_id)
                    self.workspace.finish_start(
                        command.command_id, state="uncertain", model_requests=None,
                        decision_kind=None, error_code="dispatch_outcome_unknown",
                    )
                    raise APIError(HTTPStatus.SERVICE_UNAVAILABLE, "dispatch_outcome_unknown") from None
                command = self.workspace.finish_start(
                    command.command_id, state=state,
                    model_requests=model_requests,
                    decision_kind=decision_kind,
                    error_code=error_code,
                )
                item = self.workspace.work_item(command.work_item_id)
                if item.cancel_requested:
                    self.bridge.cancel(item.work_item_id)
                elif self.bridge.workflow is not None and state == "applied":
                    claim = self.workspace.command_for_item(command.work_item_id)
                    if self.workspace.authorize_input(claim.command_id, for_dispatch=False, input_revision=item.input_revision):
                        self.bridge.project_status(command.work_item_id)
            return {
                "command": command,
                "item": self.workspace.get_item(member, command.work_item_id),
            }
        if path == "/v1/cancel":
            item = self.workspace.cancel(member, CancelWorkItem.model_validate_json(body))
            self.bridge.cancel(item.work_item_id)
            return self.workspace.get_item(member, item.work_item_id)
        raise APIError(HTTPStatus.NOT_FOUND, "endpoint_not_found")

    def _work_root_state(self, member, work_item_id):
        run = bound_run(self, member, work_item_id)
        return run.state if run else None


def write_member_tokens(
    service: WorkspaceService,
    token_file: Path,
    *,
    execution_root: Path,
) -> None:
    """Persist freshly provisioned tokens exclusively, outside agent workspaces.

    POSIX creation uses mode 0600. Windows creation supplies a protected DACL
    permitting only the current user and SYSTEM, before any secret is written.
    Existing files are not overwritten or used to rotate a user's credentials.
    """
    target = token_file.absolute()
    if target.resolve().is_relative_to(execution_root.resolve()):
        raise ValueError("Member tokens cannot be stored in an execution workspace.")
    if not service.setup.tokens:
        if not target.is_file():
            raise ValueError("The existing workspace requires its original token file.")
        saved = read_member_tokens(target)
        if saved.get("workspace_id") != service.setup.workspace.workspace_id:
            raise ValueError("The token file belongs to another workspace.")
        for member in service.setup.members:
            if member.enabled:
                authenticated = service.workspace.authenticate(saved["tokens"][member.user_id])
                if authenticated.user_id != member.user_id:
                    raise ValueError("The member token file does not match its identities.")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with _open_private_token_file(target, create=True) as handle:
        json.dump(
            {
                "api_version": API_VERSION,
                "workspace_id": service.setup.workspace.workspace_id,
                "tokens": dict(service.setup.tokens),
            },
            handle,
            ensure_ascii=True,
            indent=2,
        )
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


class WorkspaceHTTPServer(ThreadingHTTPServer):
    """Socket workers only parse HTTP; one owner performs ALL authenticated state changes.

    A synchronous POST still returns its durable observation. In-flight I/O pumps
    other authenticated requests *outside* transactions, without a second writer,
    execution slot, scheduler or database connection.
    """

    allow_reuse_address = False

    def __init__(
        self,
        address: tuple[str, int],
        service: WorkspaceService,
    ) -> None:
        if address[0] != "127.0.0.1":
            raise ValueError("The workspace API binds only to IPv4 loopback.")
        self.service = service
        super().__init__(address, WorkspaceRequestHandler)
        self._owners = OwnerQueue()
        self._clients = threading.BoundedSemaphore(32)
        self._next_deadline_sweep = monotonic()
        self.service.bridge.on_owner = self._owners.call
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.authority}"

    def get_request(self) -> tuple[socket.socket, Any]:
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address

    def process_request(self, request: socket.socket, client_address: Any) -> None:
        if not self._clients.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._clients.release()
            raise

    def process_request_thread(self, request: socket.socket, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._clients.release()

    def _poll_controls(self) -> None:
        # serve_forever's owner may be inside a start/resume. Accept at most one
        # additional socket without blocking it on request parsing (e.g. slow input).
        if select.select([self], [], [], 0)[0]:
            self._handle_request_noblock()
        self._owners.poll()

    def call_service(self, token: str, method: str, path: str, body: bytes) -> dict:
        def run():
            # Only executions may yield. A cancel/inspect request must finish
            # before another cancel can recursively reconcile the same job.
            execute = method == "POST" and path in {"/v1/start", "/v1/resume"}
            with servicing_controls(self._poll_controls if execute else None):
                return self.service.request(token, method, path, body)

        try:
            return self._owners.call(run)
        except QueueUnavailable:
            raise APIError(HTTPStatus.SERVICE_UNAVAILABLE, "host_unavailable") from None

    def server_close(self) -> None:
        if hasattr(self, "_owners"):
            self._owners.close()
            self.service.bridge.on_owner = None
        super().server_close()

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        # A parsed request can arrive just after socket acceptance; service the
        # owner queue promptly even without a second incoming connection.
        super().serve_forever(poll_interval=min(poll_interval, _OWNER_POLL_INTERVAL))

    def service_actions(self) -> None:
        """Owner-thread, model-free deadline maintenance, independent of reads."""
        self._owners.poll()
        if monotonic() >= self._next_deadline_sweep:
            self.service.bridge.maintain_deadlines()
            self._next_deadline_sweep = monotonic() + _DEADLINE_SWEEP_INTERVAL


class WorkspaceRequestHandler(BaseHTTPRequestHandler):
    """No cookie authentication, CORS, static files, logging, or HTML rendering."""

    server: WorkspaceHTTPServer
    server_version = "MACPWorkspace/1"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def log_message(self, _format: str, *_args: Any) -> None:
        # Request targets and headers may contain accidental secrets.
        return

    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ) -> None:
        # BaseHTTPRequestHandler otherwise renders HTTP parser errors as HTML.
        self._reply(code, {"api_version": API_VERSION, "error": "invalid_http_request"})

    def _reply(self, status: int, payload: dict[str, Any]) -> None:
        content = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(content)
        self.close_connection = True

    def _handle(self) -> None:
        body_consumed = False
        try:
            if self.headers.get_all("Host") != [self.server.authority]:
                raise APIError(HTTPStatus.FORBIDDEN, "host_denied")
            if self.headers.get("Transfer-Encoding") is not None:
                raise APIError(HTTPStatus.BAD_REQUEST, "transfer_encoding_denied")
            authorization = self.headers.get_all("Authorization", [])
            if len(authorization) != 1 or not authorization[0].startswith("Bearer "):
                raise APIError(HTTPStatus.UNAUTHORIZED, "authentication_required")
            token = authorization[0][7:]
            if not token or len(token) > 256 or any(character.isspace() for character in token):
                raise APIError(HTTPStatus.UNAUTHORIZED, "authentication_required")
            origins = self.headers.get_all("Origin", [])
            if origins and origins != [self.server.origin]:
                raise APIError(HTTPStatus.FORBIDDEN, "origin_denied")
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                raise APIError(HTTPStatus.FORBIDDEN, "origin_denied")
            body = b""
            if self.command == "POST":
                if self.headers.get_all("X-MACP-CSRF") != [CSRF_HEADER_VALUE]:
                    raise APIError(HTTPStatus.FORBIDDEN, "csrf_header_required")
                if self.headers.get_content_type() != "application/json":
                    raise APIError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "json_required")
                lengths = self.headers.get_all("Content-Length", [])
                if len(lengths) != 1 or not lengths[0].isdigit():
                    raise APIError(HTTPStatus.LENGTH_REQUIRED, "content_length_required")
                length = int(lengths[0])
                if not 0 < length <= MAX_REQUEST_BYTES:
                    raise APIError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request_too_large")
                body = self.rfile.read(length)
                body_consumed = True
                if len(body) != length:
                    raise APIError(HTTPStatus.BAD_REQUEST, "incomplete_request")
            elif self.headers.get("Content-Length") not in (None, "0"):
                raise APIError(HTTPStatus.BAD_REQUEST, "unexpected_request_body")
            result = self.server.call_service(token, self.command, self.path, body)
            self._reply(HTTPStatus.OK, result)
        except APIError as exc:
            # On Windows, closing with an unread, small POST body can reset the
            # socket before the peer receives its denial. Drain only a declared
            # bounded body under the existing five-second socket deadline.
            lengths = self.headers.get_all("Content-Length", [])
            if (
                not body_consumed
                and self.command == "POST"
                and len(lengths) == 1
                and lengths[0].isdigit()
                and 0 < int(lengths[0]) <= MAX_REQUEST_BYTES
                and self.headers.get("Transfer-Encoding") is None
            ):
                try:
                    self.rfile.read(int(lengths[0]))
                except (TimeoutError, ConnectionError, OSError):
                    self.close_connection = True
                    return
            self._reply(exc.status, {"api_version": API_VERSION, "error": exc.code})
        except (TimeoutError, ConnectionError, OSError):
            self.close_connection = True
        except Exception:  # noqa: BLE001 - never expose host paths or bearer secrets.
            self._reply(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"api_version": API_VERSION, "error": "host_unavailable"},
            )

    do_GET = _handle
    do_POST = _handle
    do_OPTIONS = _handle
    do_PUT = _handle
    do_DELETE = _handle
