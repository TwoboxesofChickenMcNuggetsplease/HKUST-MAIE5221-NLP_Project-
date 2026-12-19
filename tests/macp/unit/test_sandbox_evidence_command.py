"""Exercise sandbox evidence decisions using actual pytest XML outcomes."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/check_sandbox.py"
RECORDER = runpy.run_path(str(SCRIPT))


@pytest.mark.parametrize(
    "scenario",
    ("pass", "failure", "skip", "setup_error", "teardown_error", "missing", "zero",
     "wrong_module", "missing_repair", "wrong_repair_module", "missing_publication", "missing_fixture_cancel"),
)
def test_real_pytest_report_cannot_hide_incomplete_sandbox_cases(tmp_path, scenario):
    names = sorted(RECORDER["REQUIRED_CASES"])
    if scenario == "missing":
        names = names[:-1]
    if scenario == "zero":
        names = []
    lines = ["import pytest", "pytestmark = pytest.mark.sandbox"]
    if scenario == "setup_error":
        lines += ["@pytest.fixture(autouse=True)", "def setup(): raise RuntimeError('Setup failed')"]
    if scenario == "teardown_error":
        lines += ["@pytest.fixture(autouse=True)", "def setup():", "    yield", "    raise RuntimeError('Cleanup failed')"]
    for index, name in enumerate(names):
        statement = "pass"
        if index == 0 and scenario == "failure":
            statement = "assert False"
        if index == 0 and scenario == "skip":
            statement = "pytest.skip('Docker unavailable')"
        lines.append(f"def {name}(): {statement}")
    filename = "test_other.py" if scenario == "wrong_module" else "test_workspace_isolation.py"
    (tmp_path / filename).write_text("\n".join(lines) + "\n", encoding="utf-8")
    if scenario != "zero":
        repair_ids = ["correct-inclusive-sum", "incorrect-inclusive-sum",
                      "correct-display-name", "incorrect-display-name"]
        if scenario == "missing_repair":
            repair_ids.remove("incorrect-display-name")
        repair_module = "test_docker_repair_fixtures.py"
        if scenario == "wrong_repair_module":
            repair_module = "test_other_repairs.py"
        repair_tests = (
            "import pytest\npytestmark = pytest.mark.sandbox\n"
            f"@pytest.mark.parametrize('case', {repair_ids!r})\n"
            "def test_public_checks_in_docker(case): pass\n"
        )
        if scenario != "missing_publication":
            repair_tests += "def test_published_report_reference_reaches_evaluator(): pass\n"
        (tmp_path / repair_module).write_text(repair_tests, encoding="utf-8")
        if scenario != "missing_fixture_cancel":
            (tmp_path / "test_fixture_port.py").write_text(
                "import pytest\npytestmark = pytest.mark.sandbox\n"
                f"def {RECORDER['REQUIRED_FIXTURE_CANCEL_CASE']}(): pass\n", encoding="utf-8",
            )
    report = tmp_path / "junit.xml"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-m", "sandbox and not live", str(tmp_path), "--junitxml", str(report)],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
    )
    counts = RECORDER["inspect_junit"](report)
    assert RECORDER["sandbox_cases_passed"](result.returncode, counts) is (scenario == "pass")
    if scenario == "missing_publication":
        assert result.returncode == 0
        assert counts["missing_required_cases"] == ["test_published_report_reference_reaches_evaluator"]
    if scenario == "missing_fixture_cancel":
        assert result.returncode == 0
        assert counts["missing_required_cases"] == [RECORDER["REQUIRED_FIXTURE_CANCEL_CASE"]]
    if scenario == "skip":
        assert counts["skipped"] == 1
    if scenario == "teardown_error":
        assert counts["errors"] == len(names)


def test_missing_owner_implementation_is_recorded_not_passed(tmp_path, monkeypatch):
    main = RECORDER["main"]
    monkeypatch.setitem(main.__globals__, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--image", "absent:fixture", "--output", str(tmp_path / "evidence")])
    assert main() == 1
    result, = (tmp_path / "evidence").glob("*/result.json")
    payload = json.loads(result.read_text(encoding="utf-8"))
    assert payload["sandbox_cases"] == "not_run"
    assert "not integrated" in payload["error"]
    assert "pytest_exit_code" not in payload
