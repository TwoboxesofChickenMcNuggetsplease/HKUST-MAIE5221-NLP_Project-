"""Small same-origin views over Member A's authenticated workspace API."""

from __future__ import annotations

import argparse
import json
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from macp.workspace.service import WorkspaceService

VIEW_TYPE = "application/vnd.macp.workbench+json"


def _text(value: object) -> str:
    return escape(str(value), quote=True) if value is not None else "None recorded"


def _fields(pairs: list[tuple[str, object]]) -> str:
    return "<dl>" + "".join(
        f"<dt>{_text(key)}</dt><dd>{_text(value)}</dd>" for key, value in pairs
    ) + "</dl>"


def _board(items: list[dict]) -> str:
    rows = []
    for item in items:
        identity = _text(item["work_item_id"])
        fields = _fields([(key, item.get(field)) for key, field in (
            ("Owner", "owner_id"), ("Stage", "stage"), ("Delivery", "delivery_state"),
            ("Execution", "execution_outcome"), ("Waiting reason", "waiting_reason"),
            ("Cleanup", "cleanup_status"), ("Input revision", "input_revision"),
        )])
        cancel = ""
        if (item["delivery_state"] in {"todo", "in_progress"} and not item["cancel_requested"]
                and item["execution_outcome"] not in {"succeeded", "failed", "cancelled"}):
            cancel = (f' <button data-cancel="{identity}" data-revision="{_text(item["revision"])}">'
                      'Cancel task</button>')
        rows.append(f'<article><h3>{_text(item["objective"])}</h3><small>{identity}</small>'
                    f'{fields}<button data-inspect="{identity}">View evidence</button>{cancel}</article>')
    return "".join(rows) or "<p>No work items.</p>"


def _evidence(data: dict) -> str:
    rows = [_fields([("Work item", data["work_item_id"]), ("Run status", data.get("run_state")),
                     ("Root task", data.get("root_task_state")),
                     ("Human delivery accepted", "Yes" if data["delivery_accepted"] else "No")])]
    for coding in data.get("coding_stages", []):
        stage, handoff = coding["stage"], coding["handoff"]
        candidate = stage["candidate_snapshot"]
        rows.extend(['<section aria-label="Coder handoff"><h3>Coder handoff</h3>', _fields([
            ("Run", stage["run_id"]), ("Verdict", stage["verdict"]),
            ("Candidate", candidate["snapshot_id"]), ("Candidate hash", candidate["content_hash"]),
            ("Handoff", handoff["handoff_id"]), ("Summary", handoff["summary"]),
        ])])
        for artifact in handoff["artifact_refs"]:
            rows.extend(['<section aria-label="Patch"><h4>Patch</h4>', _fields([
                ("Artifact", artifact["artifact_id"]), ("Content hash", artifact["content_hash"]),
            ]), "</section>"])
        for check in handoff["checks"]:
            rows.extend(['<section aria-label="Coder check"><h4>Coder check</h4>',
                         _check(check["operation_id"], check, stage["check_origin"]), "</section>"])
        rows.append("</section>")
    for check in data.get("root_checks", []):
        rows.extend(['<section aria-label="Root validation"><h3>Root validation</h3>',
                     _fields([("Verdict", check["root_final_validation"])]),
                     _check(check["operation_id"], check["observation"], check["check_origin"]), "</section>"])
    return "".join(rows)


def _check(operation: str, observation: dict, origin: dict | None) -> str:
    source = origin or {}
    return _fields([("Operation", operation), ("Backend", source.get("backend")), ("Image", source.get("image_id")),
                    ("Exit code", observation["exit_code"])]) + (
        f'<details><summary>Captured output</summary><pre>{_text(observation.get("stdout", ""))}'
        f'\n{_text(observation.get("stderr", ""))}</pre></details>'
    )


def _control_view(status: dict) -> str:
    """Render only the current reader's status and host-issued delivery target."""
    item = status["item"]
    attrs = f'data-work="{_text(item["work_item_id"])}" data-revision="{_text(item["revision"])}"'
    parts = [_fields([("Acknowledged input revision", status["acknowledged_input_revision"]),
                      ("Input SHA-256", status["input_sha256"])])]
    review = status["review"]
    if review:
        parts.extend(["<h3>Reviewer assessment</h3>", _fields([
            ("Advisory outcome", review["claimed_outcome"]), ("Reviewer task", review["reviewer_task_id"]),
            ("Review request", review["review_request_id"]), ("Reviewed snapshot", review["snapshot_sha256"]),
        ])])
    receipt = status["last_delivery_review"]
    if receipt:
        parts.append(_fields([("Human decision", receipt["decision"]), ("Decision receipt", receipt["review_id"])]))
    reason = item["waiting_reason"]
    if item["cancel_requested"] or item["cleanup_status"] in {"pending", "blocked"}:
        if item["cleanup_status"] != "acknowledged":
            parts.append("<p>Wait for confirmed cleanup before starting replacement work.</p>")
    elif reason == "corrected_workflow_requires_new_item" and status["root_state"] in {"succeeded", "failed", "cancelled"}:
        parts.append("<p>Create a linked work item for the revised requirements.</p>")
    elif status["root_state"] in {"active", "paused"} and item["delivery_state"] in {"in_progress", "in_review"}:
        parts.append(f'<form data-command="clarifications" {attrs}><label>Task clarification'
                     '<textarea name="body" required maxlength="512"></textarea></label>'
                     '<button>Submit clarification</button></form>')
        if reason == "input_superseded_resume_fresh_pair" or (
            reason == "waiting_for_human" and status["input_revision"] > max(1, status["acknowledged_input_revision"])
        ):
            parts.append(f'<button data-command="resume" {attrs}>Request resume</button>')
        elif reason in {"superseded_tool_requires_reconciliation",
                        "input_superseded_outcome_unresolved_cancel_then_linked_item"}:
            parts.append("<p>Request cancellation and wait for confirmed cleanup.</p>")
        elif reason in {"input_superseded_budget_insufficient_cancel_then_linked_item",
                        "input_superseded_revision_limit_cancel_then_linked_item"}:
            parts.append("<p>Cancel this task and confirm cleanup before creating a linked task.</p>")
    target = status["delivery_target"]
    if (target and item["delivery_state"] in {"in_progress", "in_review"} and not item["cancel_requested"]
            and item["cleanup_status"] not in {"pending", "blocked"}):
        coder = target["coder_check_operation_ids"]
        root = target["root_check_operation_ids"]
        payload = {
            "input_revision": status["input_revision"], "input_sha256": status["input_sha256"],
            "candidate_sha256": target["candidate_sha256"], "snapshot_sha256": target["snapshot_sha256"],
            "check_operation_ids": [*coder, *root],
        }
        parts.extend(["<h3>Reviewed delivery</h3>", _fields([
            ("Candidate SHA-256", target["candidate_sha256"]), ("Snapshot SHA-256", target["snapshot_sha256"]),
            ("Coder checks", ", ".join(coder)), ("Independent root checks", ", ".join(root)),
        ])])
        for decision in ("accept", "reject"):
            parts.append(f'<button data-command="delivery-reviews" data-decision="{decision}" '
                         f'data-target="{_text(json.dumps(payload))}" {attrs}>{decision.title()} delivery</button>')
    return "".join(parts)


def render_view(path: str, data: Any) -> dict:
    if path == "/v1/bootstrap":
        people = ", ".join(_text(p["display_name"]) for p in data["members"])
        return {"thread": data["thread"]["thread_id"], "html": (
            f'<h1>{_text(data["workspace"]["name"])}</h1><p>{_text(data["channel"]["name"])}'
            f' / {_text(data["thread"]["title"])}</p><p>Members: {people}</p>')}
    if path == "/v1/teammates":
        return {"html": ", ".join(_text(agent["name"]) + " (" + _text(agent["role"]) + ")" for agent in data)}
    if path == "/v1/items":
        return {"html": _board(data)}
    if path == "/v1/item":
        return {"html": _fields([
            ("Work item", data["work_item_id"]), ("Source message", data["source_message_id"]),
            ("Owner", data["owner_id"]), ("Stage", data["stage"]),
            ("Execution", data["execution_outcome"]), ("Delivery", data["delivery_state"]),
            ("Waiting reason", data["waiting_reason"]), ("Cleanup", data["cleanup_status"]),
            ("Claim revision", data["claim_revision"]), ("Input revision", data["input_revision"]),
        ])}
    if path == "/v1/messages":
        return {"html": "".join(f'<li><b>{_text(m["sender_id"])}</b> {_text(m["body"])}</li>'
                                for m in data), "cursor": data[-1]["sequence"] if data else None}
    if path == "/v1/events":
        return {"cursor": data["next_cursor"], "html": "".join(
            f'<li data-sequence="{_text(e["sequence"])}"><details><summary>{_text(e["sequence"])} · '
            f'{_text(e["kind"])}</summary><pre>{_text(json.dumps(e["payload"], ensure_ascii=False, sort_keys=True))}'
            '</pre></details></li>'
            for e in data["events"])}
    if path == "/v1/evidence":
        return {"html": _evidence(data)}
    if path == "/v1/status":
        return {"html": _control_view(data)}
    raise ValueError("Unsupported workspace view.")


HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Workspace</title>
<link rel="stylesheet" href="/workbench.css"><script defer src="/workbench.js"></script></head>
<body><header><strong>MACP Workspace</strong><button id="logout" hidden>Sign out</button></header>
<main><form id="login"><label>Member token <input type="password" id="token" required
autocomplete="off" maxlength="256"></label> <button>Open workspace</button></form>
<p id="status" role="status" aria-live="polite"></p><div id="workspace" hidden>
<section id="intro"></section><p><strong>Teammates</strong> <span id="roster"></span></p>
<button id="refresh">Refresh</button><div class="columns"><section><h2>Thread</h2>
<ol id="messages"></ol><form id="compose"><label>Message<textarea id="body" maxlength="12000"
required></textarea></label><button>Send message</button></form><h2>Activity</h2><ol id="events"></ol>
</section><section><h2>Task board</h2><div id="board"></div>
<h2>Selected task</h2><div id="selection"></div>
<div id="evidence" aria-live="polite">Select a work item.</div>
</section></div></div></main></body></html>"""

CSS = """body{font:16px/1.5 Inter,Arial,sans-serif;margin:0;color:#172b34;background:#fafbf9}
header,main{padding:1rem 4vw}header{display:flex;justify-content:space-between;border-bottom:1px solid #bbc6c3}
main{max-width:1200px;margin:auto}.columns{display:grid;grid-template-columns:1fr 1fr;gap:2rem}
section,article,dd,li{min-width:0;overflow-wrap:anywhere}article{padding:1em;border:1px solid #bdc9c8}
button,input,textarea{font:inherit;padding:.35em .6em}button{cursor:pointer}textarea{display:block;
width:95%;min-height:3em}dt{font-weight:bold}dd{margin:0 0 .35em}ul,ol{padding-left:1.5rem}
pre,li{white-space:pre-wrap}pre{font-size:.85rem}h1,h2,h3,h4{line-height:1.2}
@media(max-width:720px){.columns{grid-template-columns:1fr}}"""

JS = """
'use strict';
const byId = id => document.getElementById(id);
let current = null;
function signOut(message = '') {
  if (current) current.abort.abort();
  current = null;
  for (const id of ['intro','roster','messages','events','board','selection','evidence']) byId(id).replaceChildren();
  byId('workspace').hidden = byId('logout').hidden = true;
  byId('token').value = byId('body').value = '';
  byId('login').hidden = false;
  byId('status').textContent = message;
}
async function request(session, path, body) {
  const headers = {Authorization: 'Bearer ' + session.token};
  if (body) {
    headers['Content-Type'] = 'application/json';
    headers['X-MACP-CSRF'] = 'workspace-v1';
  } else headers.Accept = 'application/vnd.macp.workbench+json';
  const response = await fetch(path, {method: body ? 'POST' : 'GET', headers,
    body: body ? JSON.stringify(body) : undefined, signal: session.abort.signal, cache:'no-store'});
  if (current !== session) throw new Error('Session changed.');
  if (!response.ok) {
    const error = new Error('Request failed (' + response.status + ').');
    error.status = response.status;
    throw error;
  }
  return (await response.json()).data;
}
async function changes(session, path, cursor) {
  let html = '';
  for (let page = 0; page < 10; page++) {
    const separator = path.includes('?') ? '&' : '?';
    const result = await request(session, path + separator + 'limit=100&after=' + cursor);
    if (result.cursor === null || result.cursor === cursor) break;
    if (!Number.isSafeInteger(result.cursor) || result.cursor < cursor) throw new Error('Invalid cursor.');
    cursor = result.cursor;
    html += result.html;
  }
  return {html, cursor};
}
async function refresh(s) {
  if (s.busy || current !== s) return;
  s.busy = true;
  try {
    const setup = await request(s,'/v1/bootstrap');
    const roster = await request(s,'/v1/teammates');
    const board = await request(s,'/v1/items');
    const thread = encodeURIComponent(setup.thread);
    const messages = await changes(s,'/v1/messages?thread_id='+thread,s.messages);
    const events = await changes(s,'/v1/events',s.events);
    const selected = s.selected;
    let selection = '';
    let detail = 'Select a work item.';
    if (selected) {
      const query = '?work_item_id='+encodeURIComponent(selected);
      try {
        selection = (await request(s,'/v1/item'+query)).html;
        selection += (await request(s,'/v1/status'+query)).html;
        detail = (await request(s,'/v1/evidence'+query)).html;
      } catch (error) {
        if (error.status !== 403) throw error;
        detail = selection ? 'Evidence is private.' : 'Task is unavailable.';
      }
    }
    if (current !== s) return;
    for (const [id, html] of [['intro',setup.html],['roster',roster.html],['board',board.html]]) {
      if (s.rendered[id] !== html) {
        byId(id).innerHTML = html;
        s.rendered[id] = html;
      }
    }
    byId('messages').insertAdjacentHTML('beforeend',messages.html);
    byId('events').insertAdjacentHTML('beforeend',events.html);
    if (s.selected === selected) {
      for (const [id, html] of [['selection',selection],['evidence',detail]]) {
        if (s.rendered[id] !== html) {
          byId(id).innerHTML = html;
          s.rendered[id] = html;
        }
      }
    }
    Object.assign(s,{thread:setup.thread,messages:messages.cursor,events:events.cursor});
    byId('workspace').hidden = false;
    byId('status').textContent = 'Connected · Event cursor ' + s.events;
  } catch (error) {
    if (current !== s) return;
    if (error.status === 401 || error.status === 403) signOut('Access denied. Sign in again.');
    else {
      byId('evidence').replaceChildren();
      byId('selection').replaceChildren();
      delete s.rendered.evidence;
      delete s.rendered.selection;
      byId('status').textContent = 'Connection interrupted. Retrying from the last cursor.';
    }
  } finally { s.busy = false; }
}
byId('login').onsubmit = event => {
  event.preventDefault();
  const token = byId('token').value;
  signOut();
  current = {token,abort:new AbortController(),messages:0,events:0,selected:null,rendered:{}};
  byId('login').hidden = true;
  byId('logout').hidden = false;
  refresh(current);
};
byId('board').onclick = async event => {
  const cancel = event.target.closest('[data-cancel]');
  if (cancel && current && confirm('Cancel this task?')) {
    const s = current, id = cancel.dataset.cancel, revision = Number(cancel.dataset.revision);
    if (!s.cancel || s.cancel.work_item_id !== id || s.cancel.expected_revision !== revision)
      s.cancel = {work_item_id:id,expected_revision:revision,idempotency_key:crypto.randomUUID()};
    cancel.disabled = true;
    try {
      await request(s,'/v1/cancel',s.cancel);
      if (s === current) { s.cancel = null; await refresh(s); }
    } catch (error) {
      if (s === current) {
        byId('status').textContent = error.status === 403 ? 'Cancellation denied.' : 'Cancellation was not confirmed.';
        cancel.disabled = false;
      }
    }
    return;
  }
  const item = event.target.closest('[data-inspect]');
  if (!item || !current) return;
  current.selected = item.dataset.inspect;
  delete current.rendered.evidence;
  delete current.rendered.selection;
  byId('selection').replaceChildren();
  byId('evidence').textContent = 'Loading evidence...';
  refresh(current);
};
byId('compose').onsubmit = async event => {
  event.preventDefault();
  const s = current, value = byId('body').value;
  if (!s || !value.trim() || s.sending) return;
  if (!s.pending || s.pending.body !== value)
    s.pending = {thread_id:s.thread,body:value,idempotency_key:crypto.randomUUID()};
  s.sending = true;
  try {
    await request(s,'/v1/messages',s.pending);
    if (current !== s) return;
    s.pending = null;
    if (byId('body').value === value) byId('body').value = '';
    await refresh(s);
  } catch (error) {
    if (current === s) {
      if (error.status === 401 || error.status === 403) signOut('Access denied. Sign in again.');
      else byId('status').textContent = 'Message was not confirmed. Retry to check delivery.';
    }
  } finally { s.sending = false; }
};
byId('logout').onclick = () => signOut();
async function submitControl(element) {
  const s = current;
  if (!s || s.selected !== element.dataset.work || s.submitting) return;
  const command = element.dataset.command;
  const body = {work_item_id:s.selected, expected_revision:Number(element.dataset.revision)};
  if (command === 'clarifications') {
    body.body = element.elements.body.value;
    if (!body.body.trim()) return;
  } else if (command === 'delivery-reviews') {
    Object.assign(body, JSON.parse(element.dataset.target), {decision:element.dataset.decision});
    if (!confirm(element.textContent + ' for this candidate?')) return;
  }
  const signature = JSON.stringify([command,body]);
  if (s.control?.signature !== signature) s.control = {signature,key:crypto.randomUUID()};
  body.idempotency_key = s.control.key;
  s.submitting = true;
  try {
    await request(s,'/v1/'+command,body);
    if (current !== s) return;
    s.control = null;
    if (command === 'clarifications' && element.elements.body.value === body.body) element.reset();
    await refresh(s);
  } catch (error) {
    if (current !== s) return;
    if (error.status === 401) { signOut('Session expired.'); return; }
    await refresh(s);
    if (current === s) byId('status').textContent = error.status === 409
      ? 'Action unavailable for this revision. Check the current task status.'
      : error.status === 403 ? 'This action requires additional access.'
      : 'Action was not confirmed. Retry to check its receipt.';
  } finally { s.submitting = false; }
}
byId('selection').onsubmit = event => {
  const form = event.target.closest('form[data-command]');
  if (form) { event.preventDefault(); submitControl(form); }
};
byId('selection').onclick = event => {
  const button = event.target.closest('button[data-command]');
  if (button) submitControl(button);
};
byId('refresh').onclick = () => current && refresh(current);
setInterval(() => { if (current) refresh(current); }, 3500);
"""


def workbench_server(service: Any, port: int = 0) -> Any:
    from macp.workspace.service import WorkspaceHTTPServer, WorkspaceRequestHandler

    assets = {"/": ("text/html", HTML), "/workbench.js": ("text/javascript", JS),
              "/workbench.css": ("text/css", CSS)}

    class Handler(WorkspaceRequestHandler):
        def do_GET(self) -> None:
            if self.path not in assets:
                super().do_GET()
                return
            if (self.headers.get_all("Host") != [self.server.authority]
                    or self.headers.get("Sec-Fetch-Site") == "cross-site"
                    or self.headers.get_all("Origin", []) not in ([], [self.server.origin])):
                self.send_error(403)
                return
            mime, content = assets[self.path]
            body = content.encode()
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                             "style-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                             "base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _reply(self, status: int, payload: dict) -> None:
            path = urlsplit(self.path).path
            if (status == 200 and self.command == "GET" and self.headers.get("Accept") == VIEW_TYPE
                    and path in {"/v1/bootstrap", "/v1/teammates", "/v1/items", "/v1/item", "/v1/messages",
                                 "/v1/events", "/v1/evidence", "/v1/status"}):
                payload = {**payload, "data": render_view(path, payload["data"])}
            super()._reply(status, payload)

    server = WorkspaceHTTPServer(("127.0.0.1", port), service)
    server.RequestHandlerClass = Handler
    return server


def open_workbench(state: Path, image: str | None = None, review_mode: str = "off") -> WorkspaceService:
    from macp.workspace.service import WorkspaceService, read_member_tokens

    if review_mode != "off" and not image:
        raise ValueError("--review-mode requires the retained fixture image.")
    db = state / "workspace.sqlite3"
    tokens = state / "control/member-tokens.json"
    if not db.is_file() or not tokens.is_file():
        raise ValueError("Existing workspace database and member control file required.")

    read_member_tokens(tokens)
    if image:
        from macp.workspace.fixture_host import fixture_paths, open_fixture_service

        scratch = state / "scratch"
        vault = fixture_paths(db, scratch, tokens)
        if not scratch.is_dir() or not (vault / "fixture-vault.sqlite3").is_file():
            raise ValueError("Existing fixture state required.")
        return open_fixture_service(db, scratch, image=image, review_mode=review_mode)
    if db.with_name(db.name + ".fixture-data").exists():
        raise ValueError("Supply the pinned --image for this retained fixture.")
    return WorkspaceService(db)


def main() -> None:
    parser = argparse.ArgumentParser(description="View an existing local workspace using its member credentials.")
    parser.add_argument("--state", type=Path, required=True, help="Existing retained workspace directory.")
    parser.add_argument("--image", help="Pinned Docker image ID for a retained inclusive-sum fixture.")
    parser.add_argument("--review-mode", choices=("off", "accept", "request_changes"), default="off",
                        help="Use the same scripted review mode as the retained fixture.")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("Port must be between 0 and 65535.")
    try:
        host = open_workbench(args.state, args.image, args.review_mode)
    except ValueError as exc:
        parser.error(str(exc))
    with host as service, workbench_server(service, args.port) as server:
        print(server.origin, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
