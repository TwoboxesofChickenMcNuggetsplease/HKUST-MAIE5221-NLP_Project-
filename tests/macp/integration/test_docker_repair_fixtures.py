"""Run the checked-in repair controls with C's broker and real Docker backend."""

import hashlib
import os
from uuid import uuid4

import pytest

from macp.contracts.domain import derive_operation_id
from macp.evaluation.fixtures import load_fixture_registry
from macp.telemetry.tool_results import tool_result_to_observation

pytestmark = pytest.mark.sandbox

# python.run takes a workspace script. The isolated interpreter needs the
# staged candidate directory on its import path for the public tests.
RUN_PUBLIC_TESTS = b"""import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
raise SystemExit(pytest.main(["-q", "-rA", "-p", "no:cacheprovider", sys.argv[1]]))
"""


@pytest.fixture
def sandbox_broker(tmp_path, record_property):
    # C's imports are needed only when the sandbox suite is explicitly selected.
    from macp.sandbox.docker import DockerExecutor
    from macp.tools.broker import ToolBroker
    from macp.tools.python_tool import register_python_tool
    from macp.tools.registry import ToolRegistry
    from macp.tools.workspace import PrivateWorkspace

    workspace = PrivateWorkspace(tmp_path)
    image = os.environ.get("MACP_SANDBOX_IMAGE", "macp-sandbox:week2")
    registry = ToolRegistry()
    register_python_tool(registry, workspace, DockerExecutor(image))
    record_property("image", image)
    return workspace, ToolBroker(registry)


@pytest.mark.parametrize(
    "fixture", load_fixture_registry(), ids=lambda item: item.fixture_id
)
@pytest.mark.parametrize(
    "solution,expected_exit",
    [("correct", 0), ("incorrect", 1)],
    ids=["correct", "incorrect"],
)
def test_public_checks_in_docker(
    fixture, solution, expected_exit, sandbox_broker, record_property
):
    workspace, broker = sandbox_broker
    prefix = f"solutions/{solution}/"
    staged = {
        p.removeprefix(prefix): (fixture.root / p).read_bytes()
        for p in fixture.files
        if p.startswith(prefix)
    }
    assert staged, "A fixed control must include candidate source."
    staged[fixture.public_test] = (fixture.root / fixture.public_test).read_bytes()
    staged["run_public_checks.py"] = RUN_PUBLIC_TESTS
    for path, content in staged.items():
        workspace.write_bytes(path, content)
        record_property(f"sha256:{path}", hashlib.sha256(content).hexdigest())

    operation_id = derive_operation_id(f"attempt_{uuid4().hex}", 0, 0)
    record_property("operation_id", operation_id)
    result = broker.dispatch(
        operation_id,
        "python.run",
        {"path": "run_public_checks.py", "args": [fixture.public_test]},
        {"allowed_tools": ("python.run",), "readable_resources": tuple(staged)},
        generation=0,
        expected_generation=0,
    )
    record_property("broker_result", result.model_dump_json())
    check = tool_result_to_observation(
        result.model_dump(), expected_operation_id=operation_id
    )
    assert check.exit_code == expected_exit, check
    assert check.ok is (expected_exit == 0)
    assert check.error_code is None and check.timed_out is False
    assert check.duration_ms is not None
    expected_line = "PASSED" if expected_exit == 0 else "FAILED"
    assert f"{expected_line} {fixture.public_test}::" in (check.stdout or "")


def test_published_report_reference_reaches_evaluator(sandbox_broker, record_property):
    """Exercise the real single-script export without attributing it to an agent."""
    workspace, broker = sandbox_broker
    workspace.write_bytes(
        "write_report.py",
        b"from pathlib import Path\nPath('report.txt').write_bytes(b'Fixture report.\\n')\n",
    )
    operation_id = derive_operation_id(f"attempt_{uuid4().hex}", 0, 0)
    record_property("operation_id", operation_id)
    result = broker.dispatch(
        operation_id,
        "python.run",
        {"path": "write_report.py", "artifact_paths": ["report.txt"]},
        {
            "allowed_tools": ("python.run",),
            "readable_resources": ("write_report.py",),
            "writable_resources": ("report.txt",),
        },
        generation=0,
        expected_generation=0,
    )
    record_property("broker_result", result.model_dump_json())
    assert result.ok and result.exit_code == 0, result
    content = workspace.read_bytes("report.txt")
    record_property("report_sha256", hashlib.sha256(content).hexdigest())
    assert content == b"Fixture report.\n"
    (artifact_id,) = result.artifact_ids
    observation = tool_result_to_observation(
        result.model_dump(), expected_operation_id=operation_id
    )
    assert observation.artifact_ids == (artifact_id,)
