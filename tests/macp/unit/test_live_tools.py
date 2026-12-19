"""Security and audit contracts for the dynamic workbench tool boundary."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from macp.tools.registry import ToolDefinition, ToolRegistryError
from macp.workspace import live_tool_adapters as adapters
from macp.workspace.live_tools import (
    MAX_TOOL_ARGUMENT_BYTES,
    MAX_TOOL_CALLS_PER_RUN,
    LiveToolRegistry,
    register_safe_in_process_tools,
    validate_tool_grants,
    workbench_tools,
)


def _registry(*, max_calls: int = 8) -> LiveToolRegistry:
    registry = LiveToolRegistry(uuid4().hex, max_calls=max_calls)
    register_safe_in_process_tools(registry, allowed_roles=("lead", "qa"))
    return registry


def test_registry_only_advertises_tools_to_the_explicit_role_allowlist():
    registry = _registry()

    assert [tool["function"]["name"] for tool in registry.schemas_for("lead")] == [
        "text.analyze",
        "artifact.validate",
    ]
    assert registry.schemas_for("qa") == registry.schemas_for("lead")
    assert registry.schemas_for("reporter") == []
    assert registry.schemas_for("*") == []


def test_skill_cannot_gain_tool_access_from_a_role_name_or_request():
    called = []
    registry = LiveToolRegistry(uuid4().hex)
    registry.register(
        ToolDefinition(
            name="private.lookup",
            description="A private host utility.",
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        ),
        lambda **_: called.append(True) or "private",
        allowed_roles=("lead",),
    )

    result = registry.dispatch("research", "private.lookup", {}, stage_id="research")

    assert result.ok is False
    assert result.error_code == "UNAUTHORIZED"
    assert called == []
    assert registry.schemas_for("research") == []
    assert registry.audit_events()[0]["error_code"] == "UNAUTHORIZED"


def test_safe_text_analysis_returns_bounded_local_observations_only():
    registry = _registry()

    result = registry.dispatch(
        "lead", "text.analyze", {"text": "One two\n\u4e09"}, stage_id="outline"
    )

    assert result.ok is True
    body = json.loads(result.output)
    assert body == {
        "characters": 9,
        "words": 3,
        "lines": 2,
        "operation": "in_process_text_counts",
        "external_sources": [],
    }
    assert result.as_evidence()["evidence_scope"] == "in_process_tool_result"
    assert result.as_evidence()["external_sources"] == []


def test_artifact_inspection_does_not_claim_execution_or_browser_validation():
    registry = _registry()

    result = registry.dispatch(
        "qa",
        "artifact.validate",
        {
            "filename": "demo.html",
            "content": "<!doctype html><html><head></head><body>Demo</body></html>",
        },
        stage_id="review",
    )

    body = json.loads(result.output)
    assert result.ok is True
    assert body["valid"] is True
    assert "browser behavior and safety were not tested" in body["message"]
    assert body["execution"] == "none"
    assert body["external_sources"] == []


def test_artifact_inspection_reports_invalid_json_without_throwing():
    registry = _registry()

    result = registry.dispatch(
        "qa",
        "artifact.validate",
        {"filename": "data.json", "content": '{"name": 1, "name": 2}'},
        stage_id="review",
    )

    body = json.loads(result.output)
    assert result.ok is True
    assert body["valid"] is False
    assert body["checks"]["json_syntax"] is False


def test_bad_schema_arguments_are_rejected_before_handler():
    called = []
    registry = LiveToolRegistry(uuid4().hex)
    registry.register(
        ToolDefinition(
            name="unit.echo",
            description="Echo a bounded string.",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
        ),
        lambda **params: called.append(params) or params["value"],
        allowed_roles=("lead",),
    )

    result = registry.dispatch("lead", "unit.echo", {"extra": 1}, stage_id="work")

    assert result.ok is False
    assert result.error_code == "INVALID_PARAMS"
    assert called == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"text": "x" * (MAX_TOOL_ARGUMENT_BYTES + 1)},
        {"text": float("nan")},
        {"text": object()},
    ],
)
def test_oversized_or_non_json_arguments_are_rejected_before_handler(arguments):
    registry = _registry()

    result = registry.dispatch("lead", "text.analyze", arguments, stage_id="work")

    assert result.ok is False
    assert result.error_code == "INVALID_PARAMS"
    assert registry.audit_events()[-1]["input_sha256"] is None


def test_arguments_are_hashed_but_not_persisted_in_audit():
    registry = _registry()
    arguments = {"text": "private task detail"}

    result = registry.dispatch("lead", "text.analyze", arguments, stage_id="work")
    audit = registry.audit_events()[0]

    canonical = b'{"text":"private task detail"}'
    assert audit["input_sha256"] == hashlib.sha256(canonical).hexdigest()
    assert "private task detail" not in json.dumps(audit)
    assert audit["output_sha256"] == result.output_sha256
    assert audit["operation_id"] == result.operation_id


def test_credential_shaped_tool_output_is_redacted_from_response_and_audit():
    registry = LiveToolRegistry(uuid4().hex)
    secret = "sk-" + "x" * 32
    registry.register(
        ToolDefinition(
            name="unit.output",
            description="Return a fake credential for redaction testing.",
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        ),
        lambda **_: secret,
        allowed_roles=("lead",),
    )

    result = registry.dispatch("lead", "unit.output", {}, stage_id="work")

    assert secret not in result.output
    assert secret not in json.dumps(registry.audit_events())
    assert "[REDACTED]" in result.output


def test_call_budget_is_finite_and_overflow_does_not_execute():
    called = []
    registry = LiveToolRegistry(uuid4().hex, max_calls=1)
    registry.register(
        ToolDefinition(
            name="unit.once",
            description="Count invocations.",
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        ),
        lambda **_: called.append(1) or "ok",
        allowed_roles=("lead",),
    )

    first = registry.dispatch("lead", "unit.once", {}, stage_id="work")
    second = registry.dispatch("lead", "unit.once", {}, stage_id="work")

    assert first.ok is True
    assert second.ok is False
    assert second.error_code == "CALL_BUDGET_EXHAUSTED"
    assert called == [1]


def test_registration_requires_explicit_non_wildcard_role_ids():
    registry = LiveToolRegistry(uuid4().hex)
    definition = ToolDefinition(
        name="unit.denied",
        description="A not yet authorised tool.",
        parameters={"type": "object", "properties": {}},
    )

    for roles in ((), ("*",), ("lead", "lead")):
        with pytest.raises(ToolRegistryError):
            registry.register(definition, lambda **_: "x", allowed_roles=roles)


@pytest.mark.parametrize(
    "grants",
    [
        {"*": ["web.search"]},
        {"writer": ["*"]},
        {"writer": "web.read"},
        {"writer": ["web.read", "web.read"]},
        {"unknown": ["web.read"]},
        {"writer": ["not-installed"]},
        {"orchestrator": ["web.read"]},
        ["web.read"],
    ],
)
def test_grants_cannot_create_authority(grants):
    with pytest.raises(ValueError):
        validate_tool_grants(grants, ["writer"])


def test_default_is_no_tools_and_role_scope_isolated():
    assert workbench_tools(uuid4().hex, None).schemas_for("lead") == []
    granted = {"first": ["data.analyze"], "second": ["text.analyze"]}
    registry = workbench_tools(uuid4().hex, granted)
    granted["first"].append("text.analyze")
    assert [s["function"]["name"] for s in registry.schemas_for("first")] == [
        "data.analyze"
    ]
    result = registry.dispatch(
        "first", "data.analyze", {"values": [0, 5, 10]}, stage_id="analysis"
    )
    assert result.ok
    assert json.loads(result.output) == {
        "count": 3,
        "min": 0,
        "max": 10,
        "mean": 5,
        "median": 5,
        "sum": 15,
    }
    denied = registry.dispatch(
        "second", "data.analyze", {"values": [0]}, stage_id="analysis"
    )
    assert not denied.ok and denied.error_code == "UNAUTHORIZED"
    assert denied.as_evidence()["verification"] == "not_verified"


def test_tools_honor_cancel_and_persisted_budget():
    for options, expected in [
        ({"cancelled": lambda: True}, "CANCELLED"),
        ({"used_calls": MAX_TOOL_CALLS_PER_RUN}, "CALL_BUDGET_EXHAUSTED"),
    ]:
        registry = workbench_tools(uuid4().hex, {"agent": ["file.write"]}, **options)
        result = registry.dispatch(
            "agent",
            "file.write",
            {"filename": "draft.txt", "content": "text"},
            stage_id="step",
        )
        assert not result.ok and result.error_code == expected
        assert registry.files.snapshot() == {}


def test_authorized_writes_are_confined_and_do_not_overwrite_or_expose_other_runs():
    grants = {"agent": ["file.write", "file.read"]}
    registry = workbench_tools(uuid4().hex, grants, files={"example.txt": "original"})
    for filename in [
        "../example.txt",
        "CON.txt",
        "example.txt",
        "EXAMPLE.txt",
        "C:/foo.txt",
    ]:
        outcome = registry.dispatch(
            "agent",
            "file.write",
            {"filename": filename, "content": "new"},
            stage_id="step",
        )
        assert not outcome.ok
    assert registry.files.snapshot() == {"example.txt": "original"}
    proposal = {"filename": "draft.md", "content": "a" * 650}
    created = registry.dispatch("agent", "file.write", proposal, stage_id="step")
    assert created.ok and created.as_evidence()["evidence_scope"] == "run_files_only"
    snapshot = registry.files.snapshot()
    assert snapshot["draft.md"] == proposal["content"]
    restored = workbench_tools(registry.run_id, grants, files=snapshot)
    snapshot.clear()
    for offset, length in [(0, 600), (600, 50)]:
        read = restored.dispatch(
            "agent",
            "file.read",
            {"filename": "draft.md", "offset": offset},
            stage_id="step",
        )
        assert read.ok
        page = json.loads(read.output)
        assert len(page["content"]) == length
        assert page["has_more"] == (offset == 0)
    another = workbench_tools(uuid4().hex, grants)
    result = another.dispatch(
        "agent", "file.read", {"filename": "draft.md"}, stage_id="step"
    )
    assert not result.ok and result.error_code == "FILE_UNAVAILABLE"


def test_secrets_block_writes_and_initial_files():
    secret = "example-long-test-token"
    options = {"contains_credential": lambda text: secret in text}
    grants = {"agent": ["file.write"]}
    registry = workbench_tools(uuid4().hex, grants, **options)
    outcome = registry.dispatch(
        "agent", "file.write", {"filename": "x.txt", "content": secret}, stage_id="step"
    )
    assert not outcome.ok and registry.files.snapshot() == {}
    assert outcome.input_sha256 is None
    assert secret not in json.dumps(outcome.as_evidence())
    with pytest.raises(ValueError):
        workbench_tools(uuid4().hex, grants, files={"x.txt": secret}, **options)


@pytest.mark.parametrize(
    ("filename", "text"),
    [
        ("incomplete.html", "<html><head></head><body>Hello"),
        ("bad.json", '{"x":NaN}'),
        ("bad.csv", "one,two\nthree\n"),
        ("bad.svg", "<!DOCTYPE svg><svg/>"),
        ("bad.tsv", "a\tb\nc\td\te"),
        ("empty.md", " "),
    ],
)
def test_invalid_artifacts_are_not_passed_even_when_tool_completed(filename, text):
    result = _registry().dispatch(
        "qa",
        "artifact.validate",
        {"filename": filename, "content": text},
        stage_id="review",
    )
    assert result.ok and result.as_evidence()["verification"] == "failed"


@pytest.mark.parametrize(
    "pages",
    [
        ["http://example.org"],
        ["https://localhost/"],
        ["https://127.0.0.1"],
        ["https://user:pass@example.org"],
        ["https://example.org:8765"],
        ["https://example.org/a?token=1"],
        ["https://example.org", "https://example.org/"],
        ["https://example.org/" + "sk-" + "a" * 25],
        "https://example.org",
        [1],
    ],
)
def test_page_approval_rejects_unsafe_urls(pages):
    with pytest.raises(ValueError):
        workbench_tools(uuid4().hex, {"agent": ["web.read"]}, web_sources=pages)


def test_public_pages_block_mixed_private_dns_without_http(monkeypatch):
    approvals = ["https://example.org/page"]
    registry = workbench_tools(
        uuid4().hex, {"agent": ["web.read"]}, web_sources=approvals
    )
    lookups = []

    def resolve(host, port, *, type):
        lookups.append(host)
        return [(None, None, None, None, (ip, port)) for ip in ("8.8.8.8", "127.0.0.1")]

    monkeypatch.setattr(adapters.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(
        adapters.httpx, "Client", lambda **kw: pytest.fail("Unexpected HTTP request")
    )
    for _ in range(2):
        result = registry.dispatch(
            "agent", "web.read", {"url": approvals[0]}, stage_id="step"
        )
        assert not result.ok and result.error_code == "PAGE_UNAVAILABLE"
    assert lookups == ["example.org"]


def test_approved_search_and_read_share_an_observation_and_do_not_send_query(
    monkeypatch,
):
    approvals = ["https://example.org/page"]
    registry = workbench_tools(
        uuid4().hex, {"agent": ["web.read", "web.search"]}, web_sources=approvals
    )
    requests = []
    monkeypatch.setattr(
        adapters.socket,
        "getaddrinfo",
        lambda *a, **kw: [(None, None, None, None, ("8.8.8.8", 443))],
    )

    def send(request):
        requests.append(request)
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            stream=httpx.ByteStream(
                b"<html><script>not evidence</script><p>Example text</p></html>"
            ),
        )

    client = httpx.Client

    def offline(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client(transport=httpx.MockTransport(send), **kwargs)

    monkeypatch.setattr(adapters.httpx, "Client", offline)
    refused = registry.dispatch(
        "agent", "web.read", {"url": "https://elsewhere.example.com"}, stage_id="step"
    )
    assert not refused.ok and not requests
    search = registry.dispatch(
        "agent", "web.search", {"query": "Example"}, stage_id="step"
    )
    read = registry.dispatch(
        "agent", "web.read", {"url": approvals[0]}, stage_id="step"
    )
    assert read.ok and search.ok and len(requests) == 1
    assert str(requests[0].url) == "https://8.8.8.8/page"
    assert (
        requests[0].extensions["sni_hostname"]
        == requests[0].headers["host"]
        == "example.org"
    )
    assert "not evidence" not in read.output
    evidence = read.as_evidence()
    assert evidence["external_sources"] == search.as_evidence()["external_sources"]
    assert evidence["external_sources"][0]["url"] == approvals[0]
    assert evidence["external_sources"][0]["status"] == "retrieved"
    assert json.loads(read.output)["excerpt"] == "Example text"


@pytest.mark.parametrize(
    ("tool", "params"),
    [
        ("web.search", {"query": "example"}),
        ("web.read", {"url": "https://example.org"}),
        ("browser.test", {"html": "<p>Hello</p>"}),
        ("python.run", {"code": "print(42)"}),
    ],
)
def test_missing_runtime_fails_closed_without_host_fallback(monkeypatch, tool, params):
    monkeypatch.delenv("MACP_WORKBENCH_IMAGE", raising=False)
    registry = workbench_tools(uuid4().hex, {"agent": [tool]})
    result = registry.dispatch("agent", tool, params, stage_id="step")
    assert not result.ok
    assert result.error_code == "TOOL_UNAVAILABLE"
    assert not result.as_evidence()["external_sources"]


def test_execution_adapters_submit_only_isolated_jobs_and_refuse_cleanup_failure(
    monkeypatch,
):
    image = "example/worker@sha256:" + "a" * 64
    monkeypatch.setenv("MACP_WORKBENCH_IMAGE", image)
    jobs = []

    class Executor:
        def __init__(self, name):
            assert name == image

        def availability(self):
            return SimpleNamespace(usable=True)

        def run(self, request, *, cancellation):
            jobs.append(request)
            return SimpleNamespace(
                cleanup_ok=len(jobs) == 1, ok=True, exit_code=0, stdout="42"
            )

    monkeypatch.setattr(adapters, "DockerExecutor", Executor)
    registry = workbench_tools(uuid4().hex, {"agent": ["python.run", "browser.test"]})
    run = registry.dispatch(
        "agent", "python.run", {"code": "print(42)"}, stage_id="step"
    )
    assert run.ok and run.output == "42"
    assert jobs[0].files == {"job.py": b"print(42)"}
    test = registry.dispatch(
        "agent", "browser.test", {"html": "<p>Hello</p>"}, stage_id="step"
    )
    assert not test.ok and test.error_code == "SANDBOX_CLEANUP_FAILED"
    assert jobs[1].files["candidate.html"] == b"<p>Hello</p>"
    assert b"playwright" in jobs[1].files["job.py"]
    for job in jobs:
        assert job.command == ("python", "-I", "/workspace/job.py")
        assert job.limits.network_enabled is False and job.limits.read_only_root
        assert job.limits.run_as_uid != 0
