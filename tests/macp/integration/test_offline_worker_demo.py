"""Verify the documented executable demo and its intentional failure exit."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(("flags", "exit_code", "status"), [
    ([], 0, "validated"), (["--invalid"], 2, "rejected"),
])
def test_documented_offline_module(flags, exit_code, status):
    result = subprocess.run(
        [sys.executable, "-m", "macp.agents.demo", *flags], cwd=ROOT,
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    output = json.loads(result.stdout)
    assert output["status"] == status
    assert output["request_count"] == 1
    assert output["tool_dispatch_count"] == 0
    assert output["task_acceptance"] == "not_evaluated"
    record, = output["request_records"]
    assert record["total_tokens"] is None and record["cost"] is None
    if flags:
        assert output["error_code"] == "invalid_decision"
        assert record["status"] == "invalid_decision"
    else:
        assert record["status"] == "validated"
