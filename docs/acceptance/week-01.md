# Week 1 Acceptance Evidence

## Member D: Evaluation, Observability, and CI

Run ID: `week-01-member-d-20261107`  
Environment: Windows, Python 3.11.7, local deterministic fixtures  
CI workflow: [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)

### Delivered contracts

- `src/macp/evaluation/fixtures.py` loads two immutable Python repair fixtures and verifies every declared file with SHA-256 before use.
- `src/macp/evaluation/scoring.py` accepts only schema-valid evidence with a successful public-test exit status, a measured elapsed duration, and an artifact hash. An agent completion claim cannot override a failed test.
- `src/macp/telemetry/records.py` records outcome, elapsed time, attempts, observed tool exit status, and provider usage only when it was supplied by a provider.
- Fixture manifest SHA-256: `72eca3ef433c6594e48732a525c61af5a3479e48d06df9de15e3333fc85b731f`.

### Fixture registry

| Fixture | Objective | Correct solution | Intentionally incorrect solution |
| --- | --- | --- | --- |
| `inclusive-sum` | Include every input number. | Passes public tests. | Fails the final-number assertion. |
| `display-name` | Trim whitespace and preserve title case. | Passes public tests. | Fails the title-case assertion. |

Each fixture includes an initial file, independently authored public tests, correct and intentionally incorrect repair candidates, and SHA-256 entries for all declared files.

### Executed verification

| Command | Exit code | Result |
| --- | ---: | --- |
| `.\\.venv311\\Scripts\\python.exe -m pytest -q tests/macp/unit/test_fixture_registry.py tests/macp/unit/test_packaging.py` | 0 | `14 passed in 3.93s` |
| `.\\.venv311\\Scripts\\python.exe -m ruff check src/macp tests/macp scripts` | 0 | All checks passed. |
| `.\\.venv311\\Scripts\\python.exe scripts/check_project_artifacts.py` | 0 | Passed after excluding ignored local IDE metadata from the repository-artifact scan. |
| Incorrect `inclusive-sum` candidate public test | 1 | `1 failed, 1 passed`; the failed assertion observed `1 == 6`. |

The raw incorrect-candidate output and exit code are retained locally at `.macp/runs/week-01-member-d-20261107/`. This ignored runtime directory contains no credentials or provider requests.

### Environment note

The required Member D command passed. A separate full-suite attempt stopped in the pre-existing distribution suite after two tests because this local Windows sandbox denied `setuptools` permission to rename an sdist from its sandboxed temporary directory (`WinError 5`). This environment failure is not counted as a fixture or scoring pass and should be rechecked by the existing GitHub Actions matrix.

### Acceptance conclusion

Accepted for Member D Week 1 deterministic scope. The fixtures, scoring rule, telemetry schema, unit checks, and Python 3.11 CI step are present and the deliberately incorrect candidate produced a real failing public-test result. These records do not claim live-provider, Docker-sandbox, or end-to-end runtime verification.
