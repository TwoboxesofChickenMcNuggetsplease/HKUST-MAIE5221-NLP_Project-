"""Opt-in workspace host for the frozen repair exercises.

Only the model responses are scripted. Production has one execution backend,
the local Docker image resolved by ID; no HTTP or model input selects commands,
source trees, image names, results or a replacement executor.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path

from macp.contracts.domain import (
    AclEntry,
    ArtifactRef,
    BudgetRequest,
    derive_operation_id,
)
from macp.runtime.coder_proposals import CoderProposalHooks, read_patch
from macp.runtime.dispatch import ToolDispatchBlocked, ToolRuntimeConfig
from macp.runtime.evidence import CandidateEvidence, CheckOrigin, EvidenceRuntimeConfig
from macp.runtime.fixture_catalog import fixture_spec, scripted_fixture
from macp.runtime.fixture_vault import VaultPlan, VaultScope
from macp.runtime.pilot_fixture_patch import prepare_fixture_patch
from macp.runtime.pilot_fixture_port import (
    FixtureExecutorPort,
    fixture_argument_models,
    fixture_request_allowed,
)
from macp.runtime.pilot_fixture_vault import FixtureVault
from macp.runtime.publication import ExportEvidence, ExportRuntimeConfig
from macp.sandbox.docker import DockerAvailability
from macp.workspace.driver import CoderWorkflowConfig, CoderWorkflowStep
from macp.workspace.models import ClaimWorkItem, SubmitWorkItem
from macp.workspace.service import MAX_REQUEST_BYTES, APIError, WorkspaceService

FIXTURE_ID = "inclusive-sum"
FIXTURE_ARGUMENT_MODELS = fixture_argument_models(FIXTURE_ID)  # Original single-fixture API.
FIXTURE_OBJECTIVE = "Repair inclusive_sum so that it includes every input number."
FIXTURE_CRITERIA = ("Provide captured checks for the requested repair.",)
DEFAULT_IMAGE = "macp-sandbox:week2"
PILOT_BUDGET = BudgetRequest(max_model_calls=14, max_tokens=65536)
PILOT_WALL_SECONDS = 600
PILOT_MODES = ("single", "coder_reviewer")
_TRANSCRIPT = (
    Path(__file__).resolve().parents[3]
    / "tests/data/workspace/coder_inclusive_sum.json"
)


class FixtureUnavailable(RuntimeError):
    """A safe local prerequisite diagnostic, never an execution result."""


def _docker_metadata(binary: Path, *args: str, endpoint: str | None = None) -> str:
    env = None
    if endpoint is not None:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith("DOCKER_")
        }
        env["DOCKER_HOST"] = endpoint
    try:
        probe = subprocess.run(
            [str(binary), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=False,
            text=True,
            env=env,
        )
        if probe.returncode == 0 and len(probe.stdout) < 1024:
            return probe.stdout.strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return ""


def _availability(binary: Path, endpoint: str) -> DockerAvailability:
    info = _docker_metadata(
        binary,
        "version",
        "--format",
        "{{.Client.Version}} {{.Server.Version}}",
        endpoint=endpoint,
    )
    versions = info.split()
    if len(versions) == 2 and all(
        re.fullmatch(r"[0-9][A-Za-z0-9._+-]{0,80}", version) for version in versions
    ):
        return DockerAvailability(versions[0], versions[1], None, True)
    return DockerAvailability(None, None, None, False)


def local_docker_executor(image: str = DEFAULT_IMAGE):
    """Read-only local preflight: no start, build, pull or host interpreter."""
    if not isinstance(image, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,254}", image
    ):
        raise FixtureUnavailable("invalid_local_image_reference")
    executable = shutil.which("docker")
    if executable is None:
        raise FixtureUnavailable("local_docker_client_unavailable")
    binary = Path(executable).resolve(strict=True)
    endpoint = (
        None if os.environ.get("DOCKER_CONTEXT") else os.environ.get("DOCKER_HOST")
    ) or _docker_metadata(
        binary, "context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}'
    )
    if not endpoint:
        raise FixtureUnavailable("local_docker_context_unavailable")
    if not (
        endpoint.startswith("unix:///")
        or endpoint.lower().startswith("npipe:////./pipe/")
    ):
        raise FixtureUnavailable("nonlocal_docker_endpoint_denied")
    availability = _availability(binary, endpoint)
    if not availability.usable:
        raise FixtureUnavailable("local_docker_engine_unavailable")
    image_id = _docker_metadata(
        binary, "image", "inspect", "--format", "{{.Id}}", image, endpoint=endpoint
    )
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
        raise FixtureUnavailable("local_fixture_image_unavailable")
    from macp.runtime.pilot_fixture_docker import LocalFixtureDocker

    return LocalFixtureDocker(
        image_id, endpoint, docker_bin=binary, availability=availability
    )


def _workflow(version: str, fixture_id: str = FIXTURE_ID, pilot_mode: str | None = None) -> CoderWorkflowConfig:
    script = scripted_fixture(fixture_id)
    turns = script.turns

    def tool_step(template):
        args = template["args"]
        name = args["tool_name"]

        def render(frame):
            resources = (
                frame.writable_resources
                if name == "fs.write"
                else frame.readable_resources
            )
            (resource,) = resources
            return json.dumps(
                {
                    "kind": "call_tool",
                    "args": {
                        "tool_name": name,
                        "arguments": {**args["arguments"], "resource_id": resource,
                                      **({"text": script.rework_text} if name == "fs.write" and frame.revision_round else {})},
                    },
                }
            )

        return CoderWorkflowStep(name, "v1", "call_tool", render, name)

    def publish(frame):
        if frame.base_snapshot_id is None:
            raise ValueError("A verified fixture base and check are required.")
        return json.dumps({
            "kind": "publish_artifact",
            "args": {**turns[3]["args"], "base_revision": frame.base_snapshot_id,
                     **({"text": script.reviewed_rework_patch if pilot_mode else script.rework_patch}
                        if frame.revision_round else {})},
        })

    def result_step(template):
        def render(frame):
            # Resolve references from authorized records, not predicted IDs or stdout.
            (artifact,) = frame.artifact_refs
            (check,) = frame.confirmed_check_ids
            args = {
                **template["args"], "artifact_ids": [artifact.artifact_id],
                "check_operation_ids": [check],
            }
            if template["kind"] == "submit_handoff":
                args.update(target_task_id=frame.root_task_id, target_agent_id=frame.root_agent_id)
            return json.dumps({"kind": template["kind"], "args": args})

        return CoderWorkflowStep(template["kind"], "v1", template["kind"], render)

    return CoderWorkflowConfig(
        version,
        (
            *map(tool_step, turns[:3]),
            CoderWorkflowStep("publish_artifact", "v1", "publish_artifact", publish),
            *map(result_step, turns[5:] if pilot_mode == "single" else turns[4:]),
        ),
    )


def fixture_paths(
    database: Path, execution_root: Path, token_file: Path | None = None
) -> Path:
    """Control files, sealed bytes and disposable execution trees must be disjoint."""
    database, execution_root = (
        Path(database).absolute(),
        Path(execution_root).absolute(),
    )
    vault = database.with_name(database.name + ".fixture-data")
    files = [
        database,
        *(Path(str(database) + ext) for ext in ("-wal", "-shm", ".writer.lock")),
    ]
    if token_file is not None:
        files.append(Path(token_file).absolute())
    paths = [execution_root, vault, *files]
    for path in paths:
        for node in (path, *path.parents):
            if node.is_symlink() or (
                node.exists()
                and getattr(node.lstat(), "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            ):
                raise ValueError("Fixture paths must not traverse a link.")
        if (
            path in files
            and path.exists()
            and (not path.is_file() or path.stat().st_nlink != 1)
        ):
            raise ValueError("Fixture control files must be unaliased regular files.")
    for index, path in enumerate(paths):
        for other in paths[index + 1 :]:
            if path.resolve().is_relative_to(
                other.resolve()
            ) or other.resolve().is_relative_to(path.resolve()):
                raise ValueError(
                    "Fixture host storage overlaps an execution or credential path."
                )
    return vault


class _FixtureWorkspaceService(WorkspaceService):
    """Closed host composition. Tests replace only the final container boundary."""

    def __init__(
        self,
        database: Path,
        execution_root: Path,
        sandbox,
        origin: CheckOrigin,
        *,
        review_mode: str = "off",
        fixture_id: str = FIXTURE_ID,
        pilot_mode: str | None = None,
    ):
        if review_mode not in {"off", "accept", "request_changes"}:
            raise ValueError("Unknown fixed fixture review mode.")
        if pilot_mode is not None and pilot_mode not in PILOT_MODES:
            raise ValueError("Unknown pilot topology.")
        if pilot_mode == "single" and review_mode != "off":
            raise ValueError("A single root cannot have a reviewer.")
        if pilot_mode == "coder_reviewer" and review_mode == "off":
            review_mode = "accept"
        self.fixture_id = fixture_id
        self.spec = fixture_spec(fixture_id)
        self.pilot_mode = pilot_mode
        self.review_mode = review_mode
        self.origin = origin
        self._sandbox = sandbox
        if origin.backend == "docker":
            from macp.runtime.pilot_fixture_docker import LocalFixtureDocker

            if (
                type(sandbox) is not LocalFixtureDocker
                or sandbox.image != origin.image_id
            ):
                raise ValueError(
                    "Docker provenance requires the pinned local executor."
                )
        self.vault = FixtureVault(fixture_paths(database, execution_root), fixture_id=fixture_id)
        port = FixtureExecutorPort(self.vault, execution_root, sandbox)
        extra = ""
        if pilot_mode is not None:
            from macp.workspace.pilot_evidence import freeze_conditions

            self.pilot_conditions = freeze_conditions(origin)
            extra = f":rft12/1:{pilot_mode}:{self.pilot_conditions.model_dump_json()}"
        version = (
            "fixture3:"
            + hashlib.sha256(
                (
                    self.spec.transcript_sha256
                    + ":"
                    + origin.model_dump_json()
                    + ":"
                    + getattr(sandbox, "endpoint", "test")
                    + (":fixed_review_v1:" + review_mode if review_mode != "off" else "")
                    + extra
                ).encode()
            ).hexdigest()
        )
        super().__init__(
            database,
            frozen_empty_notes=pilot_mode is not None,
            workflow=(_workflow(version) if fixture_id == FIXTURE_ID and pilot_mode is None
                      else _workflow(version, fixture_id, pilot_mode)),
            tools=ToolRuntimeConfig(
                fixture_argument_models(fixture_id),
                dict.fromkeys(
                    fixture_argument_models(fixture_id),
                    lambda args, known: args.resource_id in known,
                ),
                port,
                self._snapshot,
                self._request_allowed,
                version,
                prepare_execution=self._prepare,
                revoke_execution_scope=lambda run, fence: self.vault.revoke_scope(
                    VaultScope(
                        run_id=run,
                        task_id=fence.task_id,
                        attempt_id=fence.attempt_id,
                        generation=fence.generation,
                    )
                ),
            ),
            exports=ExportRuntimeConfig(
                version, self._resolve_export, self._verify_export, self._current_export
            ),
            proposals=CoderProposalHooks(version, self._prepare_patch),
            evidence=EvidenceRuntimeConfig(
                version,
                self._capture,
                self._verify_snapshot,
                self._current_candidate,
                lambda request, candidate: (
                    request.tool_name == "python.exec"
                    and request.snapshot == candidate.candidate_snapshot
                    and request.identity.operation_id in candidate.required_check_ids
                    and tuple(request.arguments.argv) == self.spec.check_argv
                ),
            ),
        )

    def _configure_host(self):
        from macp.runtime.fixture_final import FixtureFinalVerifier

        self.bridge.controller.single_root = self.pilot_mode == "single"
        if self.bridge.controller.single_root:
            self.bridge.root_final_records = self.bridge.controller.single_final_records
            return
        self.bridge.controller.fixed_review = self.review_mode != "off"
        self.bridge.controller.review_planned_calls = 14 if self.review_mode == "request_changes" else 7
        factory = (
            FixtureFinalVerifier
            if self.origin.backend == "docker"
            else FixtureFinalVerifier._for_test
        )
        self._final = factory(
            self.bridge.controller, self.vault, self._sandbox, check_origin=self.origin
        )
        self.bridge.root_final_records = self._final.records

    def _start_workflow(self, work_item_id):
        if self.pilot_mode == "single":
            return super()._start_workflow(work_item_id)
        if self.review_mode != "off":
            return self._resume_review(work_item_id)
        return self._finish_fixture(work_item_id, super()._start_workflow(work_item_id))

    def _resume_review(self, work_item_id, *, resume_command=None):
        from macp.workspace.review_pipeline import advance

        return advance(self, work_item_id, resume_command=resume_command)

    resume_review = _resume_review

    def _finish_fixture(self, work_item_id, result, *, reviewed=None):
        from macp.runtime.fixture_final import FixtureFinalBlocked

        if (
            result.state != "applied"
            or result.error_code
            or result.decision_kind != "report_result"
        ):
            return result
        binding = self.bridge._binding(work_item_id)
        receipt = self.bridge._receipt(self.workspace.command(binding.command_id))
        stages = self.bridge.controller.committed_stage_records(receipt)
        if len(stages) != 1 or stages[0].verdict != "accepted":
            return result

        def authorize(graph, stage):
            return (
                graph.intake == receipt
                and stage == stages[0]
                and graph.run.owner_id == receipt.owner_id
                and stage.source_claim_revision == binding.claim_revision
                and stage.source_input_revision == self.workspace.work_item(work_item_id).input_revision
                and (self.review_mode == "off" or (
                    reviewed is not None and reviewed.report.evidence.input_revision == stage.source_input_revision
                    and reviewed.report.evidence.candidate == stage.artifact_refs[0]
                    and reviewed.report.evidence.snapshot == stage.candidate_snapshot
                    and reviewed.report.evidence.required_check_ids == stage.required_check_ids
                    and reviewed.report.decision.args.claimed_outcome == "completed"))
                and self._matches(graph.root_task)
                and self.bridge._workspace_authorized(binding, receipt, input_revision=stage.source_input_revision)
            )

        try:
            final = self._final.verify(receipt, authorize=authorize)
        except FixtureFinalBlocked:
            return replace(
                result,
                state="uncertain",
                error_code="independent_root_check_unavailable",
            )
        if final is None:
            return replace(
                result,
                state="uncertain",
                error_code="independent_root_check_unresolved",
            )
        if self.workspace.authorize_input(binding.command_id, for_dispatch=False, input_revision=final.source_input_revision):
            self.bridge.project_evidence_status(work_item_id)
            self.bridge.project_status(work_item_id)
        return (
            result
            if final.verdict == "passed"
            else replace(result, error_code=final.reason_code)
        )

    def _write(self, member, path, body):
        if self.pilot_mode and path == "/v1/claims" and body and len(body) <= MAX_REQUEST_BYTES:
            form = ClaimWorkItem.model_validate_json(body)
            if form.budget != PILOT_BUDGET or form.deadline_seconds != PILOT_WALL_SECONDS:
                raise APIError(HTTPStatus.UNPROCESSABLE_ENTITY, "pilot_root_limits_mismatch")
        if path == "/v1/items" and body and len(body) <= MAX_REQUEST_BYTES:
            item = SubmitWorkItem.model_validate_json(body)
            if not self._matches(item):
                raise APIError(
                    HTTPStatus.UNPROCESSABLE_ENTITY, "fixture_assignment_mismatch"
                )
        return super()._write(member, path, body)

    def _matches(self, task):
        return (
            task.objective == self.spec.objective
            and task.acceptance_criteria == FIXTURE_CRITERIA
        )

    def _request_allowed(self, request, grant):
        return fixture_request_allowed(request, grant, fixture_id=self.fixture_id)

    def _exports(self, binding):
        command = self.workspace.command_for_item(binding.source.work_item_id)
        if command is None or not self._matches(binding.task):
            raise ToolDispatchBlocked("fixture_assignment_mismatch")
        receipt = self.bridge._receipt(command)
        if receipt is None or receipt.run_id != binding.run.run_id:
            raise ToolDispatchBlocked("fixture_receipt_mismatch")
        return self.bridge.controller.committed_exports(receipt)

    def _snapshot(self, binding):
        records = self._exports(binding)
        if len(records) > 1:
            raise ToolDispatchBlocked("fixture_export_count_mismatch")
        if records:
            return records[0].output_snapshot
        scope = VaultScope.from_binding(binding)
        if self.pilot_mode == "coder_reviewer":
            controller = self.bridge.controller
            receipt = controller._receipt_for(binding)
            graph = controller.load(receipt)
            if graph.round_index:
                from macp.runtime.review_stages import review_record

                review = review_record(controller, receipt, 0)
                stages = controller.committed_stage_records(receipt, initial=True)
                if len(stages) != 1 or not review or review.report.decision.args.claimed_outcome != "partial":
                    raise ToolDispatchBlocked("pilot_reviewed_base_unavailable")
                stage, seen = stages[0], review.report.evidence
                if (stage.verdict != "accepted" or stage.artifact_refs != (seen.candidate,)
                        or stage.candidate_snapshot != seen.snapshot or stage.required_check_ids != seen.required_check_ids
                        or stage.source_claim_revision != binding.source.claim_revision
                        or not stage.source_input_revision == seen.input_revision == binding.source.input_revision
                        or not self.bridge.ready(binding.source.work_item_id)):
                    raise ToolDispatchBlocked("pilot_reviewed_base_mismatch")
                previous = VaultScope(run_id=stage.run_id, task_id=stage.task_id,
                                      attempt_id=stage.attempt_id, generation=stage.generation)
                return self.vault.seed_reviewed_candidate(scope, previous, seen.snapshot)
        return self.vault.ensure_base(scope)

    def _prepare(self, binding, request, root_agent):
        scope = VaultScope.from_binding(binding)
        expected_tools = ("fs.read", "fs.write", "python.exec")
        index = request.identity.turn_index
        if (
            not 0 <= index < len(expected_tools)
            or expected_tools[index] != request.tool_name
            or scope != VaultScope.from_request(request)
            or request.snapshot != self._snapshot(binding)
            or (index == 2) != bool(self._exports(binding))
            or request.session_id != binding.session.session_id
            or not self._request_allowed(request, binding.grant)
        ):
            raise ToolDispatchBlocked("fixture_execution_scope_denied")
        self.vault.prepare_request(
            request,
            VaultPlan(
                project_id=binding.run.project_id,
                owner_id=binding.run.owner_id,
                root_agent_id=root_agent,
                worker_agent_id=binding.session.agent_id,
                grant=binding.grant,
                source_claim_revision=binding.source.claim_revision,
                source_input_revision=binding.source.input_revision,
            ),
        )

    def _resolve_export(self, binding, request, obs):
        job = self.vault.lookup_request(request)
        if (
            job is None
            or job.scope != VaultScope.from_binding(binding)
            or job.observation != obs
            or job.cleanup_ok is not True
            or job.state != "terminal"
            or job.cancel_requested
        ):
            return None
        return self.vault.get_export(job.scope, obs.job_id)

    def _verify_export(self, binding, request, obs, export):
        scope = VaultScope.from_binding(binding)
        if (
            request.tool_name != "fs.write"
            or self._resolve_export(binding, request, obs) != export
        ):
            return False
        if (
            export.input_snapshot != self.vault.ensure_base(scope)
            or len(export.artifacts) != 1
        ):
            return False
        base = self.vault.read_snapshot(scope, export.input_snapshot)
        files = self.vault.read_snapshot(scope, export.output_snapshot)
        entry = export.artifacts[0]
        return (
            self._exact_change(base, files)
            and files[self.spec.source_path] == request.arguments.text.encode("utf-8")
            and entry.artifact.content_hash
            == hashlib.sha256(files[self.spec.source_path]).hexdigest()
            and entry.size_bytes == len(files[self.spec.source_path])
            and export.workspace_bytes == sum(map(len, files.values()))
        )

    def _exact_change(self, base, files):
        source, test = self.spec.source_path, self.spec.public_test
        return (
            set(base) == set(files) == {source, test}
            and base[source] != files[source] and base[test] == files[test]
        )

    def _current_export(self, binding, request, _obs, export):
        return (
            self._matches(binding.task)
            and self._request_allowed(request, binding.grant)
            and export.source_claim_revision == binding.source.claim_revision
            and export.source_input_revision == binding.source.input_revision
        )

    def _capture(self, binding):
        exports = self._exports(binding)
        if len(exports) != 1:
            return None
        record = exports[0]
        scope = VaultScope.from_binding(binding)
        if self.vault.scope_revoked(scope):
            return None
        checks = []
        for item in self.runtime.list_outbox(binding.run.run_id):
            if item.kind != "execute" or item.state != "delivered":
                continue
            request = item.payload
            if (
                request.tool_name != "python.exec"
                or VaultScope.from_request(request) != scope
                or request.session_id != binding.session.session_id
                or request.grant_id != binding.grant.grant_id
                or request.snapshot != record.output_snapshot
                or tuple(request.arguments.argv) != self.spec.check_argv
            ):
                continue
            op = self.runtime.get_operation(item.operation_id)
            job = self.vault.lookup_request(request)
            if (
                job is None
                or not job.check_executed
                or job.cleanup_ok is not True
                or job.cancel_requested
                or job.state != "terminal"
                or not job.observation.termination_confirmed
                or op is None
                or op.state not in {"completed", "failed"}
                or op.job_id != job.job_id
                or op.identity != request.identity
                or op.fence != request.fence
                or op.result is None
                or op.result != job.observation.result
                or op.result.timed_out
                or op.result.exit_code not in (0, 1)
                or op.result.ok != (op.result.exit_code == 0)
            ):
                return None
            checks.append(item.operation_id)
        if len(checks) != 1:
            return None
        (value,) = record.artifacts
        graph = self.bridge.controller.load(self.bridge.controller._receipt_for(binding))
        publication = read_patch(self.runtime, graph)
        if (
            publication is None and graph.attempt.last_durable_turn is not None
            and graph.attempt.last_durable_turn >= 3
        ):
            return None
        artifact = value.artifact if publication is None else publication[0]
        return CandidateEvidence(
            fixture_id=self.fixture_id,
            base_snapshot=record.input_snapshot,
            candidate_snapshot=record.output_snapshot,
            changed_files=(self.spec.source_path,),
            artifact_refs=(
                ArtifactRef(
                    artifact_id=artifact.artifact_id,
                    content_hash=artifact.content_hash,
                ),
            ),
            required_check_ids=tuple(checks),
            source_claim_revision=record.source_claim_revision,
            source_input_revision=record.source_input_revision,
            check_origin=self.origin,
        )

    def _source_files(self, binding, candidate):
        """Read the same scoped write from C's sealed export and the runtime receipt."""
        scope = VaultScope.from_binding(binding)
        (record,) = self._exports(binding)
        private = self.vault.get_export(scope, record.job_id)
        if (
            self.vault.scope_revoked(scope)
            or private is None
            or any(getattr(private, name) != getattr(record, name) for name in ExportEvidence.model_fields)
            or record.input_snapshot != self.vault.ensure_base(scope)
            or record.input_snapshot != candidate.base_snapshot
            or record.output_snapshot != candidate.candidate_snapshot
            or candidate.changed_files != (self.spec.source_path,)
        ):
            raise ValueError("fixture_source_export_mismatch")
        base = self.vault.read_snapshot(scope, candidate.base_snapshot)
        files = self.vault.read_snapshot(scope, candidate.candidate_snapshot)
        (entry,) = record.artifacts
        if (
            not self._exact_change(base, files)
            or entry.artifact.content_hash != hashlib.sha256(files[self.spec.source_path]).hexdigest()
            or entry.size_bytes != len(files[self.spec.source_path])
        ):
            raise ValueError("fixture_source_bytes_mismatch")
        return entry.artifact, base, files

    def _prepare_patch(self, binding, decision, candidate, operation_id):
        source, base, files = self._source_files(binding, candidate)
        patch = prepare_fixture_patch(
            binding, decision, candidate, operation_id,
            base_files=base, candidate_files=files, source_artifact=source, fixture_id=self.fixture_id,
            reviewed_base_sha256=self.vault.reviewed_base_sha256(VaultScope.from_binding(binding), candidate.base_snapshot),
        )
        graph = self.bridge.controller.load(self.bridge.controller._receipt_for(binding))
        return self._review_acl(binding.source.work_item_id, graph, patch, decision.args.text)

    def _can_share_patch(self, work_item_id, graph, text):
        from macp.workspace.host_notes import attempt_has_private_notes

        if not attempt_has_private_notes(self.workspace, work_item_id, graph.attempt.attempt_id):
            return True
        # A vault-valid diff can still encode a Coder's private inputs in code or a
        # comment. Only the authenticated, public fixture bytes for *this* round
        # may cross identities. Never compare with, redact, or reveal a note body.
        script = scripted_fixture(self.fixture_id)
        if graph.round_index == 0:
            expected = script.turns[3]["args"]["text"]
        elif graph.round_index == 1:
            expected = script.reviewed_rework_patch if self.pilot_mode else script.rework_patch
        else:
            return False
        return isinstance(text, str) and text.encode("utf-8") == expected.encode("utf-8")

    def _review_acl(self, work_item_id, graph, patch, text):
        if graph.reviewer_agent_id is None:
            return patch
        if not self._can_share_patch(work_item_id, graph, text):
            raise ValueError("private_coder_patch_not_shareable")
        return patch.model_copy(update={"acl": (*patch.acl,
            AclEntry(principal_id=graph.reviewer_agent_id, rights=("read",)))})

    def _verify_snapshot(self, binding, candidate):
        source, base, files = self._source_files(binding, candidate)
        source_ref = ArtifactRef(artifact_id=source.artifact_id, content_hash=source.content_hash)
        graph = self.bridge.controller.load(self.bridge.controller._receipt_for(binding))
        publication = read_patch(self.runtime, graph)
        if publication is None:
            return candidate.artifact_refs == (source_ref,)
        patch, proposal = publication
        expected = prepare_fixture_patch(
            binding, proposal, candidate.model_copy(update={"artifact_refs": (source_ref,)}),
            derive_operation_id(binding.attempt.attempt_id, 3, 0),
            base_files=base, candidate_files=files, source_artifact=source, fixture_id=self.fixture_id,
            reviewed_base_sha256=self.vault.reviewed_base_sha256(VaultScope.from_binding(binding), candidate.base_snapshot),
        )
        return patch == self._review_acl(binding.source.work_item_id, graph, expected, proposal.args.text) and candidate.artifact_refs == (
            ArtifactRef(artifact_id=patch.artifact_id, content_hash=patch.content_hash),
        )

    def _current_candidate(self, binding, candidate):
        return (
            self._matches(binding.task)
            and candidate.fixture_id == self.fixture_id
            and candidate.check_origin == self.origin
            and candidate.source_claim_revision == binding.source.claim_revision
            and candidate.source_input_revision == binding.source.input_revision
        )


def open_fixture_service(
    database: Path, execution_root: Path, *, image: str = DEFAULT_IMAGE, review_mode: str = "off",
    fixture_id: str = FIXTURE_ID, pilot_mode: str | None = None,
) -> WorkspaceService:
    """The CLI's only fixture factory; a missing engine/image cannot open a fake host."""
    executor = local_docker_executor(image)
    return _FixtureWorkspaceService(
        database,
        execution_root,
        executor,
        CheckOrigin(backend="docker", image_id=executor.image),
        review_mode=review_mode, fixture_id=fixture_id, pilot_mode=pilot_mode,
    )
