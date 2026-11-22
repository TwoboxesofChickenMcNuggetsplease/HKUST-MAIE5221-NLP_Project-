"""Public Week 2 host contract on the original fixture; NOT an isolated repair.

The real broker dispatches three inert handlers. The public test is hashed, not
executed: its chosen exit status tests positive and negative evidence routing.
No candidate is registered before the write; no check ID exists before dispatch.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from macp.contracts.domain import (
    AclEntry,
    Artifact,
    ArtifactRef,
    ResourceId,
    SnapshotRef,
)
from macp.contracts.handoff import OperationObservation
from macp.contracts.ports import JobObservation
from macp.runtime.dispatch import ToolRuntimeConfig
from macp.runtime.engine import stable_id
from macp.runtime.evidence import CandidateEvidence, EvidenceRuntimeConfig
from macp.runtime.publication import (
    ExportedArtifact,
    ExportEvidence,
    ExportRuntimeConfig,
)
from macp.tools.broker import ToolBroker
from macp.tools.registry import ToolDefinition, ToolRegistry
from macp.tools.result import ToolResult
from macp.workspace.coder_demo import DemoPythonArgs, DemoReadArgs, DemoWriteArgs
from macp.workspace.driver import CoderWorkflowConfig, CoderWorkflowStep
from macp.workspace.service import APIError, WorkspaceService

DATA = Path(__file__).resolve().parents[2] / "data"
FIXTURE = DATA / "repair_fixtures" / "inclusive-sum"
CHECK_LABEL = "Synthetic check observation; no process executed."


class ReadArgs(DemoReadArgs):
    resource_id: ResourceId


class WriteArgs(DemoWriteArgs):
    resource_id: ResourceId


class CheckArgs(DemoPythonArgs):
    resource_id: ResourceId


SCHEMAS = {"fs.read": ReadArgs, "fs.write": WriteArgs, "python.exec": CheckArgs}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def snapshot(code, public_test):
    entries = {
        "calculator.py": digest(code),
        "public_tests/test_calculator.py": digest(public_test),
    }
    checksum = digest(json.dumps(entries, sort_keys=True).encode())
    return SnapshotRef(
        snapshot_id=stable_id("snapshot", checksum),
        content_hash=checksum,
        revision="fixture_v1",
    )


class InertPort:
    """Worker-side memory only: no host paths, database handles or subprocesses."""

    def __init__(self, initial, check_exit):
        self.grant = None
        self.code, self.check_exit = initial, check_exit
        self.requests = []
        self.outputs = {}
        registry = ToolRegistry()
        for name, handler in (
            ("fs.read", self.read),
            ("fs.write", self.write),
            ("python.exec", self.check),
        ):
            registry.register(
                ToolDefinition(
                    name=name,
                    description="Inert fixture handler.",
                    parameters=SCHEMAS[name].model_json_schema(),
                    resource_parameter="resource_id",
                    resource_access="write" if name == "fs.write" else "read",
                ),
                handler,
            )
        self.broker = ToolBroker(registry)

    def read(self, resource_id, path):
        assert path == "calculator.py"
        return self.code.decode()

    def write(self, resource_id, path, text):
        assert path == "calculator.py"
        self.code = text.encode()
        operation_id = self.requests[-1].identity.operation_id
        artifact_id = stable_id("artifact", operation_id + digest(self.code))
        self.outputs[artifact_id] = self.code
        return ToolResult(
            operation_id=operation_id, ok=True, exit_code=0, artifact_ids=(artifact_id,)
        )

    def check(self, resource_id, argv, timeout_seconds):
        assert tuple(argv) == (
            "python",
            "-m",
            "pytest",
            "-q",
            "public_tests/test_calculator.py",
        )
        assert timeout_seconds == 30
        return ToolResult(
            operation_id=self.requests[-1].identity.operation_id,
            ok=self.check_exit == 0,
            error_code="synthetic_check_failed" if self.check_exit else None,
            exit_code=self.check_exit,
            stdout=CHECK_LABEL,
            safe_summary=CHECK_LABEL,
        )

    async def submit(self, request):
        self.requests.append(request)
        operation = request.identity.operation_id
        result = self.broker.dispatch(
            operation,
            request.tool_name,
            request.arguments.model_dump(mode="json"),
            self.grant,
        )
        return JobObservation(
            job_id=stable_id("job", operation),
            operation_id=operation,
            fence=request.fence,
            state="ended",
            termination_confirmed=True,
            observed_at=datetime.now(UTC),
            result=OperationObservation.model_validate(result.model_dump()),
        )

    async def inspect(self, _job_id):
        raise AssertionError("A terminal job must not be inspected on replay.")

    async def cancel(self, _job_id, _reason):
        raise AssertionError("This test never requests cancellation.")


@pytest.mark.parametrize(("check_exit", "verdict"), [(0, "accepted"), (1, "rejected")])
def test_public_fixture_from_claim_to_new_export_check_and_private_verdict(
    tmp_path, week02_no_network, check_exit, verdict
):
    initial = (FIXTURE / "initial/calculator.py").read_bytes()
    public_test = (FIXTURE / "public_tests/test_calculator.py").read_bytes()
    manifest = next(
        f
        for f in json.loads((FIXTURE.parent / "manifest.json").read_text())["fixtures"]
        if f["id"] == FIXTURE.name
    )
    assert (digest(initial), digest(public_test)) == (
        manifest["sha256"]["initial/calculator.py"],
        manifest["sha256"][manifest["public_test"]],
    )
    turns = json.loads((DATA / "workspace/coder_inclusive_sum.json").read_text())[
        "turns"
    ]
    port, base = InertPort(initial, check_exit), snapshot(initial, public_test)
    frames = []

    def tool_step(template):
        def render(frame):
            frames.append(frame)
            args = template["args"]
            resources = (
                frame.writable_resources
                if args["tool_name"] == "fs.write"
                else frame.readable_resources
            )
            return json.dumps(
                {
                    "kind": "call_tool",
                    "args": {
                        **args,
                        "arguments": {**args["arguments"], "resource_id": resources[0]},
                    },
                }
            )

        return CoderWorkflowStep(
            template["args"]["tool_name"],
            "v1",
            "call_tool",
            render,
            template["args"]["tool_name"],
        )

    def report(frame):
        frames.append(frame)
        checks = [
            o.operation_id
            for o in frame.context.recent_observations
            if CHECK_LABEL in o.safe_summary
        ]
        assert (
            len(checks) == len(frame.artifact_refs) == 1
            and checks[0] in frame.confirmed_operation_ids
        )
        return json.dumps(
            {
                "kind": "report_result",
                "args": {
                    **turns[-1]["args"],
                    "artifact_ids": [frame.artifact_refs[0].artifact_id],
                    "check_operation_ids": checks,
                },
            }
        )

    workflow = CoderWorkflowConfig(
        "fixture_v1",
        (
            *map(tool_step, turns[:3]),
            CoderWorkflowStep("report", "v1", "report_result", report),
        ),
    )

    def exports():
        return service.bridge.controller.committed_exports(receipt)

    def select_snapshot(_binding):
        records = exports()
        return records[-1].output_snapshot if records else base

    def permits(request, grant):
        args = request.arguments
        if request.tool_name == "python.exec":
            return (
                args.resource_id in grant.readable_resources
                and tuple(args.argv) == tuple(turns[2]["args"]["arguments"]["argv"])
                and args.timeout_seconds == 30
            )
        resources = (
            grant.writable_resources
            if request.tool_name == "fs.write"
            else grant.readable_resources
        )
        return args.resource_id in resources and args.path == "calculator.py"

    tools = ToolRuntimeConfig(
        SCHEMAS,
        dict.fromkeys(SCHEMAS, lambda args, known: args.resource_id in known),
        port,
        select_snapshot,
        permits,
        "fixture_v1",
    )

    def resolve(binding, request, observed):
        (identity,) = observed.result.artifact_ids
        code = port.outputs[identity]
        artifact = Artifact(
            artifact_id=identity,
            content_hash=digest(code),
            owner_id=binding.run.owner_id,
            project_id=binding.run.project_id,
            run_id=request.run_id,
            media_type="text/plain",
            base_revision=request.snapshot,
            creation_attempt_id=request.fence.attempt_id,
            generation=request.fence.generation,
            acl=(
                AclEntry(
                    principal_id=binding.grant.subject_id, rights=("read", "share")
                ),
                AclEntry(principal_id=binding.run.owner_id, rights=("read",)),
                AclEntry(principal_id=root_agent, rights=("read",)),
            ),
        )
        return ExportEvidence(
            identity=request.identity,
            fence=request.fence,
            job_id=observed.job_id,
            run_id=request.run_id,
            session_id=request.session_id,
            grant_id=request.grant_id,
            input_snapshot=request.snapshot,
            output_snapshot=snapshot(code, public_test),
            artifacts=(ExportedArtifact(artifact=artifact, size_bytes=len(code)),),
            workspace_bytes=len(code) + len(public_test),
            source_claim_revision=binding.source.claim_revision,
            source_input_revision=binding.source.input_revision,
        )

    def verify_export(_, request, obs, evidence):
        (value,) = evidence.artifacts
        code = port.outputs[value.artifact.artifact_id]
        return (
            request.tool_name == "fs.write"
            and obs.result.artifact_ids == (value.artifact.artifact_id,)
            and request.snapshot == base
            and evidence.output_snapshot == snapshot(code, public_test)
            and value.artifact.content_hash == digest(code)
            and value.size_bytes == len(code)
        )

    export_policy = ExportRuntimeConfig(
        "fixture_v1", resolve, verify_export, lambda b, r, _o, _e: permits(r, b.grant)
    )

    def capture(binding):
        records = exports()
        if not records:
            return None
        (record,) = records
        ids = tuple(
            item.operation_id
            for item in service.runtime.list_outbox(binding.run.run_id)
            if item.kind == "execute"
            and item.state == "delivered"
            and item.payload.tool_name == "python.exec"
            and item.payload.snapshot == record.output_snapshot
        )
        if not ids:
            return None
        (value,) = record.artifacts
        return CandidateEvidence(
            fixture_id=FIXTURE.name,
            base_snapshot=record.input_snapshot,
            candidate_snapshot=record.output_snapshot,
            changed_files=("calculator.py",),
            artifact_refs=(
                ArtifactRef(
                    artifact_id=value.artifact.artifact_id,
                    content_hash=value.artifact.content_hash,
                ),
            ),
            required_check_ids=ids,
            source_claim_revision=binding.source.claim_revision,
            source_input_revision=binding.source.input_revision,
        )

    def verify_snapshot(_, candidate):
        (ref,) = candidate.artifact_refs
        code = port.outputs[ref.artifact_id]
        return (
            code != initial
            and digest(code) == ref.content_hash
            and candidate.base_snapshot == base
            and candidate.candidate_snapshot == snapshot(code, public_test)
            and candidate.changed_files == ("calculator.py",)
        )

    evidence = EvidenceRuntimeConfig(
        "fixture_v1",
        capture,
        verify_snapshot,
        lambda binding, candidate: (
            binding.source.input_revision == candidate.source_input_revision
        ),
        lambda r, c: (
            r.tool_name == "python.exec"
            and r.snapshot == c.candidate_snapshot
            and permits(r, port.grant)
        ),
    )
    with WorkspaceService(
        tmp_path / "host.sqlite3",
        tools=tools,
        exports=export_policy,
        evidence=evidence,
        workflow=workflow,
    ) as service:
        owner, other = service.setup.members
        token, other_token = (service.setup.tokens[u.user_id] for u in (owner, other))

        def post(route, **body):
            return service.request(
                token, "POST", "/v1/" + route, json.dumps(body).encode()
            )["data"]

        message = post(
            "messages",
            thread_id=service.setup.thread.thread_id,
            body=manifest["objective"],
            idempotency_key="message",
        )
        item = post(
            "items",
            source_message_id=message["message_id"],
            objective=manifest["objective"],
            idempotency_key="item",
        )
        item_id = item["work_item_id"]
        claim = post(
            "claims",
            work_item_id=item_id,
            expected_revision=item["revision"],
            idempotency_key="claim",
        )["command"]
        with service.runtime.transaction() as tx:
            receipt = tx.find_intake(
                service.setup.workspace.project_id, owner.user_id, claim["intake_key"]
            )
        graph = service.bridge.controller.load(receipt)
        port.grant, root_agent = graph.grant, graph.root_session.agent_id
        assert not exports() and not port.requests and not frames
        item = service.request(token, "GET", "/v1/item?work_item_id=" + item_id)["data"]
        start = {
            "work_item_id": item_id,
            "expected_revision": item["revision"],
            "idempotency_key": "start",
        }
        response = post("start", **start)
        assert (
            response["command"]["model_requests"],
            response["command"]["decision_kind"],
        ) == (4, "report_result"), response
        committed = exports()
        assert len(committed) == 1 and [
            len(f.confirmed_operation_ids) for f in frames
        ] == [0, 1, 2, 3]
        assert not any(f.artifact_refs for f in frames[:3])
        assert [r.tool_name for r in port.requests] == list(SCHEMAS)
        assert [r.snapshot for r in port.requests] == [
            base,
            base,
            committed[0].output_snapshot,
        ]
        assert committed[0].output_snapshot != base
        assert (
            digest(port.code) == manifest["sha256"]["solutions/correct/calculator.py"]
        )
        route = "/v1/evidence?work_item_id=" + item_id
        view = service.request(token, "GET", route)["data"]
        (result,) = view["coding_stages"]
        assert result["stage"]["verdict"] == verdict
        assert (
            result["handoff"]["artifact_refs"][0]["artifact_id"]
            == committed[0].artifacts[0].artifact.artifact_id
        )
        assert (
            result["handoff"]["checks"][0]["operation_id"]
            == port.requests[2].identity.operation_id
        )
        assert result["handoff"]["checks"][0]["exit_code"] == check_exit
        assert (
            view["isolation_acceptance"] == "not_established"
            and view["delivery_accepted"] is False
        )
        if not check_exit:
            assert (view["root_task_state"], view["run_state"]) == ("queued", "active")
        with pytest.raises(APIError) as denied:
            service.request(other_token, "GET", route)
        assert denied.value.status == 403
        events = service.request(other_token, "GET", "/v1/events")["data"]["events"]
        assert any(
            e["kind"] == "runtime_coding_stage" and e["payload"]["verdict"] == verdict
            for e in events
        )
        assert all(
            private not in json.dumps(events)
            for private in (
                CHECK_LABEL,
                frames[-1].artifact_refs[0].artifact_id,
                port.requests[2].identity.operation_id,
            )
        )
        assert post("start", **start) == response
        assert len(port.requests) == 3 and len(frames) == 4
