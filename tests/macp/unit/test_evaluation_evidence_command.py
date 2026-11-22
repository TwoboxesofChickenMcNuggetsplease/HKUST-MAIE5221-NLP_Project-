"""Verify the evidence recorder against real pytest pass/fail/skip outcomes."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/check_evaluation.py"
PROBE = """
import json, runpy, sys
import pytest
module = runpy.run_path(sys.argv[1])
recorder = module['EvidenceRecorder']()
exit_code = int(pytest.main(['-q', sys.argv[2], *sys.argv[3:]], plugins=[recorder]))
counts = recorder.counts()
print(json.dumps({'counts': counts, 'accepted': module['component_gate_passed'](exit_code, counts, True)}))
"""


@pytest.mark.parametrize(
    ("source", "field", "accepted"),
    [
        ("def test_example(): assert True\n", "passed", True),
        ("def test_example(): assert False\n", "failed", False),
        (
            "import pytest\ndef test_example(): pytest.skip('Unavailable')\n",
            "skipped",
            False,
        ),
        ("raise RuntimeError('Collection failed')\n", "errors", False),
        (
            "import pytest\n@pytest.fixture(autouse=True)\ndef setup(): raise RuntimeError('Setup failed')\ndef test_example(): pass\n",
            "errors",
            False,
        ),
        (
            "import pytest\n@pytest.fixture(autouse=True)\ndef cleanup():\n    yield\n    raise RuntimeError('Cleanup failed')\ndef test_example(): pass\n",
            "errors",
            False,
        ),
    ],
)
def test_actual_pytest_outcomes(tmp_path, source, field, accepted):
    suite = tmp_path / "test_example.py"
    suite.write_text(source, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", PROBE, str(SCRIPT), str(suite)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    recorded = json.loads(result.stdout.splitlines()[-1])
    assert recorded["counts"][field] == 1
    assert recorded["accepted"] is accepted


def test_zero_tests_cannot_pass_gate(tmp_path):
    suite = tmp_path / "test_empty.py"
    suite.write_text("# No tests.\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", PROBE, str(SCRIPT), str(suite)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    recorded = json.loads(result.stdout.splitlines()[-1])
    assert recorded["counts"]["selected"] == 0
    assert not recorded["accepted"]


@pytest.mark.parametrize("omitted", ["collection_skip", "deselected"])
def test_partial_selection_cannot_pass_gate(tmp_path, omitted):
    (tmp_path / "test_pass.py").write_text("def test_kept(): pass\n", encoding="utf-8")
    source = (
        "import pytest\npytest.skip('Unavailable', allow_module_level=True)\n"
        if omitted == "collection_skip"
        else "def test_omitted(): pass\n"
    )
    (tmp_path / "test_omitted.py").write_text(source, encoding="utf-8")
    selection = ["-k", "kept"] if omitted == "deselected" else []
    result = subprocess.run(
        [sys.executable, "-c", PROBE, str(SCRIPT), str(tmp_path), *selection],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    recorded = json.loads(result.stdout.splitlines()[-1])
    assert recorded["counts"]["passed"] == 1
    assert (
        recorded["counts"]["skipped" if omitted == "collection_skip" else "deselected"]
        == 1
    )
    assert not recorded["accepted"]
