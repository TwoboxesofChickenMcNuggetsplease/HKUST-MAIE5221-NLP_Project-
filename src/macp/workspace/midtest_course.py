"""Run the six course tasks with the authenticated MACP Mid Test host and fixed HKGAI model."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

from macp.workspace.midtest import _read_text_file
from macp.workspace.midtest_b_bridge import LiveBGroupAdapter
from macp.workspace.midtest_b_receipt import COURSE_MODEL
from macp.workspace.midtest_course_specs import ROLE_PROTOCOL, SCENARIOS, TASKS, Task
from macp.workspace.midtest_host import PREFIX, MidTestHost
from macp.workspace.midtest_live import _windows_key
from macp.workspace.service import APIError, read_member_tokens

_TASK_BLOCK = re.compile(r"^```text\r?\n(.*?)\r?\n```[ \t]*\r?$", re.MULTILINE | re.DOTALL)
_ROLE_BLOCK = re.compile(
    r"^## [^\n]*\(([a-z_]+)\)[ \t]*\n\s*```text[ \t]*\n(.*?)\n```[ \t]*$", re.MULTILINE | re.DOTALL,
)
_FILE_BLOCK = re.compile(r"^@@FILE ([^\n]+)\n(.*?)^@@END[ \t]*$", re.MULTILINE | re.DOTALL)
_REUSE = re.compile(r"^@@REUSE ([^\n]+)$", re.MULTILINE)
_CONTROL_LINE = re.compile(r"^@@(?:FILE|END|REUSE)\b", re.MULTILINE)


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def dump_new(path: Path, data) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def read_course(root: Path) -> tuple[dict, dict, dict]:
    prompts, questions, hashes = {}, {}, {}
    for number, scenario in SCENARIOS.items():
        matching = [folder for folder in root.iterdir() if re.fullmatch(
            rf"scenario_{number}_{scenario.topic}(?: \d+)?", folder.name
        ) and folder.is_dir()]
        if len(matching) != 1:
            raise ValueError(f"Expected one input folder for scenario {number}.")
        folder = matching[0]
        role_path = folder / "01_role_initialization.md"
        original_roles = _read_text_file(role_path)
        hashes[str(role_path.relative_to(root))] = sha256(original_roles)
        found = _ROLE_BLOCK.findall(original_roles.replace("\r\n", "\n"))
        if tuple(role for role, _ in found) != scenario.roles or any(not body.strip() for _, body in found):
            raise ValueError(f"Scenario {number} does not define the exact course roster.")
        prompts[number] = {role: text + ROLE_PROTOCOL for role, text in found}
        for index, filename in enumerate(("02_task_1.md", "03_task_2.md"), 1):
            task_path = folder / filename
            original_task = _read_text_file(task_path)
            hashes[str(task_path.relative_to(root))] = sha256(original_task)
            matches = _TASK_BLOCK.findall(original_task)
            if len(matches) != 1 or not matches[0].strip():
                raise ValueError(f"Invalid task in scenario {number}.")
            questions[f"S{number}T{index}"] = matches[0]
    hashes["README.md"] = sha256(_read_text_file(root / "README.md"))
    return prompts, questions, hashes


def parse_outputs(reply: str, expected: tuple[str, ...], reusable: dict[str, str] | None = None) -> dict[str, str]:
    """Never trust model-supplied paths. Keep complete allowlisted files only."""
    text = reply.replace("\r\n", "\n")
    blocks = list(_FILE_BLOCK.finditer(text))
    remainder = _FILE_BLOCK.sub("", text)
    files = [(match[1], match[2].rstrip("\n") + "\n") for match in blocks]
    if _CONTROL_LINE.search(_REUSE.sub("", remainder)) or any(_CONTROL_LINE.search(content) for _, content in files):
        raise ValueError("Response contains an incomplete or nested file directive.")
    for match in _REUSE.finditer(remainder):
        if reusable is None or match[1] not in reusable:
            raise ValueError("Response requested an unavailable candidate.")
        files.append((match[1], reusable[match[1]]))
    if sorted(name for name, _ in files) != sorted(expected):
        raise ValueError("Response did not contain exactly the required files.")
    for name, content in files:
        if len(content.encode("utf-8")) > 14500 or len(content.strip()) < 80 or "\x00" in content:
            raise ValueError("Artifact is missing content or outside the bounded UTF-8 format.")
        if name.endswith(".html") and not (
            content.lstrip().lower().startswith("<!doctype html>") and content.rstrip().lower().endswith("</html>")
        ):
            raise ValueError("Expected a complete standalone HTML file.")
    return dict(files)


def file_instruction(names: tuple[str, ...]) -> str:
    return f"\nRequired files: {', '.join(names)}. Each: @@FILE exact-name on its own line, full contents, @@END on its own line. No code fences."


def write_outputs(folder: Path, files: dict[str, str]) -> list[dict]:
    folder.mkdir()
    result = []
    for name, content in files.items():
        path = folder / name
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        result.append({"file": name, "sha256": sha256(content), "bytes": len(content.encode("utf-8"))})
    return result


class ProviderUnavailable(RuntimeError):
    """Do not substitute a provider or continue after a connection/authentication failure."""


class Batch:
    def __init__(self, output: Path, revision: str, sources: dict, repair_notes: dict) -> None:
        self.output = output
        self.revision = revision
        self.sources = sources
        self.repair_notes = repair_notes

    def event(self, kind: str, *, issue: bool = False, **details) -> None:
        row = {"time_utc": datetime.now(UTC).isoformat(), "revision": self.revision, "event": kind, **details}
        # Separate ledgers also avoid overlapping writes for independent reruns.
        events = f"events-{self.revision}.jsonl"
        issues = f"issues-{self.revision}.jsonl"
        for target in (events, issues) if issue else (events,):
            with (self.output / target).open("a", encoding="utf-8") as log:
                log.write(json.dumps(row, ensure_ascii=False) + "\n")

    def request(self, host: MidTestHost, token: str, method: str, route: str, body: dict | None = None) -> dict:
        self.event("tool_call", tool="MACP MidTestHost.request", method=method, route=route)
        result = host.request(token, method, PREFIX + route, json.dumps(body).encode() if body is not None else b"")
        return result["data"]

    def history(self, host: MidTestHost, token: str, group_id: str, route: str, field: str) -> list:
        result = []
        after = 0
        while True:
            query = urlencode({"group_id": group_id, "after": after, "limit": 32})
            page = self.request(host, token, "GET", f"{route}?{query}")[field]
            result.extend(page)
            if len(page) < 32:
                return result
            after = page[-1]["sequence"]

    def task(self, host: MidTestHost, token: str, group: dict, task_id: str, original: str) -> dict:
        spec: Task = TASKS[task_id]
        folder = self.output / task_id / self.revision
        folder.mkdir(parents=True)
        lead, producer, reviewer, fourth = group["roles"]
        group_id = group["group_id"]
        source_context = self.sources.get(task_id, "")
        handoffs, failed = [], []
        self.event("course_task_started", task=task_id, group_id=group_id, exact_prompt_sha256=sha256(original),
                   continuing_prior_task=task_id.endswith("2"))

        def turn(stage: str, role: str, directive: str, *, opener: bool = False) -> str | None:
            message = directive if opener else f"HARNESS {task_id} {stage}: {directive}"
            note = self.repair_notes.get(f"{task_id}.{stage}")
            if note and not opener:
                message += "\nRecorded repair instruction: " + note
            entry = {"task": task_id, "stage": stage, "group_id": group_id, "target_role": role,
                     "target_role_id": group["roles"][role],
                     "origin": "original_course_request" if opener else "harness_stage_assignment",
                     "visible_predecessor_reply_ids": handoffs.copy(), "prompt_sha256": sha256(message)}
            if len(message) > 2048:
                self.event("harness_prompt_over_limit", issue=True, **entry, chars=len(message))
                failed.append(stage)
                return None
            self.event("role_assignment", **entry)
            try:
                data = self.request(host, token, "POST", "questions", {
                    "group_id": group_id, "role": role, "text": message,
                    "idempotency_key": f"{task_id}-{self.revision}-{stage}",
                })
            except APIError as exc:
                self.event("host_rejected_turn", issue=True, **entry, status=exc.status, code=exc.code)
                failed.append(stage)
                return None
            dump_new(folder / f"{stage}.json", {**entry, **data})
            receipt = data["receipt"]
            message_id = data["input"]["message_id"]
            if not data["reply"]:
                self.event("provider_turn_without_reply", issue=True, **entry, input_message_id=message_id,
                           receipt=receipt)
                failed.append(stage)
                if receipt["outcome"] == "connect_not_sent" or receipt["http_status"] in (401, 403):
                    raise ProviderUnavailable(task_id)
                return None
            reply_id = data["reply"]["message_id"]
            self.event("team_synthesis" if stage == "synthesis" else "role_reply", **entry,
                       input_message_id=message_id, reply_id=reply_id, receipt=receipt)
            handoffs.append(reply_id)
            print(f"{task_id}/{stage}: {role}, HTTP {receipt['http_status']}, {receipt['usage']['completion_tokens']} tokens",
                  flush=True)
            return data["reply"]["text"]

        turn("opening", lead, original, opener=True)
        production = spec.production
        if source_context:
            production += "\nVerified public source observations (use only supported claims):\n" + source_context
        if spec.draft_html:
            production += file_instruction((spec.draft_html,))
        proposal = turn("production", producer, production)
        candidate = {}
        if spec.draft_html and proposal:
            try:
                candidate = parse_outputs(proposal, (spec.draft_html,))
            except ValueError as exc:
                self.event("candidate_format_error", issue=True, task=task_id, detail=str(exc))
            else:
                self.event("candidate_exported", task=task_id, files=write_outputs(folder / "candidate", candidate))
        turn("review", reviewer, spec.review)
        synth_role = fourth
        if spec.marketing:
            turn("handoff", fourth, spec.marketing)
            synth_role = lead
        assign = spec.synthesis + file_instruction(spec.files)
        if candidate:
            assign += (f"\nPrefer a line @@REUSE {spec.draft_html} for the existing file unless review found a blocker."
                       " Avoid reprinting unchanged HTML; include the requested notes as a separate file block.")
        reply = turn("synthesis", synth_role, assign)
        outputs = []
        if reply:
            try:
                parsed = parse_outputs(reply, spec.files, candidate)
            except ValueError as exc:
                self.event("delivery_format_error", issue=True, task=task_id, detail=str(exc))
                failed.append("artifact_export")
            else:
                outputs = write_outputs(folder / "artifacts", parsed)
        result = {"task": task_id, "group_id": group_id, "revision": self.revision,
                  "status": "artifact_candidate" if outputs and not failed else "incomplete",
                  "failed_stages": failed, "reply_ids": handoffs, "files": outputs}
        dump_new(folder / "result.json", result)
        self.event("task_attempt_finished", issue=bool(failed), **result)
        return result

    def run_scenario(self, number: int, prompts: dict, questions: dict, key: str, limit: int, tasks: list) -> list:
        state_path = self.output / "private-host-state" / f"S{number}"
        old_state = state_path.exists()
        scenario = SCENARIOS[number]
        adapter = LiveBGroupAdapter(prompts, key, limit, enable_thinking=False)
        with MidTestHost(state_path, adapter=adapter, roles=scenario.roles) as host:
            token = read_member_tokens(host.token_file)["tokens"]["owner"]
            group = self.request(host, token, "POST", "groups", {
                "name": scenario.topic, "idempotency_key": f"course-S{number}-group",
            })
            self.event("group_bound" if old_state else "group_and_roles_created", scenario=number, **group,
                       sent_system_prompt_sha256={role: sha256(text) for role, text in prompts.items()})
            group_id = group["group_id"]
            try:
                result = [self.task(host, token, group, task, questions[task]) for task in tasks]
            finally:
                dump_new(self.output / f"S{number}-{self.revision}-history.json", self.history(
                    host, token, group_id, "history", "messages"))
                dump_new(self.output / f"S{number}-{self.revision}-receipts.json", self.history(
                    host, token, group_id, "receipts", "receipts"))
        return result


def map_file(path: Path | None, valid_keys: set[str], limit: int) -> dict[str, str]:
    if path is None:
        return {}
    data = json.loads(_read_text_file(path))
    if not isinstance(data, dict) or not set(data) <= valid_keys or any(
        not isinstance(value, str) or not 0 < len(value) <= limit for value in data.values()
    ):
        raise ValueError("Invalid course notes map.")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--course-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="Directory under the checkout's ignored .macp.")
    parser.add_argument("--sources", type=Path, help="Verified public source notes; never fetched by the model.")
    parser.add_argument("--repair-notes", type=Path, help="Explicit repair instructions keyed by TASK.stage.")
    parser.add_argument("--revision", default="r1")
    parser.add_argument("--tasks", nargs="+", choices=tuple(TASKS), default=list(TASKS))
    parser.add_argument("--max-output-tokens", type=int, default=6144)
    args = parser.parse_args()
    if not re.fullmatch(r"r[1-9][0-9]{0,3}", args.revision):
        parser.error("Use a fresh revision of the form r1, r2, etc.")
    output = args.output.resolve()
    if (Path.cwd() / ".macp").resolve() not in output.parents:
        parser.error("Use a dedicated output under the checkout's .macp directory.")
    try:
        root = args.course_root.resolve(strict=True)
        prompts, questions, hashes = read_course(root)
        sources = map_file(args.sources, set(TASKS), 1500)
        notes = map_file(args.repair_notes, {f"{task}.{stage}" for task in TASKS for stage in (
            "production", "review", "handoff", "synthesis")}, 320)
        key = os.environ.get("HKGAI_API_KEY") or _windows_key()
        if not key:
            raise ValueError("No configured HKGAI credential.")
        tasks = [task for task in TASKS if task in args.tasks]
        output.mkdir(parents=True, exist_ok=True)
        for task in tasks:
            if (output / task / args.revision).exists():
                raise ValueError("Attempt already exists; choose a new revision for that task.")
            previous = task[:3] + "1"
            if task.endswith("2") and previous not in tasks and not (output / previous).is_dir():
                raise ValueError("The first task must already have run in this group.")
        batch = Batch(output, args.revision, sources, notes)
        dump_new(output / f"manifest-{args.revision}.json", {
            "provider": "hkgai", "model": COURSE_MODEL, "enable_thinking": False,
            "max_output_tokens": args.max_output_tokens, "inputs_sha256": hashes,
            "sources_sha256": {task: sha256(value) for task, value in sources.items()},
            "tasks": tasks, "role_scheduling": "bounded harness; no fabricated human replies or model tools",
        })
        results = []
        for number in SCENARIOS:
            selected = [task for task in tasks if task.startswith(f"S{number}")]
            if selected:
                results += batch.run_scenario(number, prompts[number], questions, key, args.max_output_tokens, selected)
        dump_new(output / f"results-{args.revision}.json", results)
        return 0 if all(item["status"] == "artifact_candidate" for item in results) else 2
    except ProviderUnavailable:
        print("HKGAI unavailable; live tasks stopped without provider substitution.", flush=True)
        return 3
    except (OSError, ValueError) as exc:
        parser.exit(4, f"Course runner setup or archive error: {type(exc).__name__}\n")


if __name__ == "__main__":
    raise SystemExit(main())
