# Run the three-scenario Mid Test

Use this runner with the extracted course directory, the fixed HKGAI provider, and a Python 3.11 environment containing the MACP adapter dependencies. It validates the nine source documents, records their byte hashes, and submits each fenced task body as the opening message without rewriting it. `__MACOSX` metadata is not an input.

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
$midtestPython = '.\.macp\pr24-venv\Scripts\python.exe' # or another prepared Python 3.11 environment
& $midtestPython -u -m macp.workspace.midtest_course --course-root 'D:\HKUST AIE\NLP\Mid_Test' --output '.macp\midtest-course-run' --revision r1
```

The runner uses the Windows credential and endpoint described in [the fixed HKGAI guide](midtest-hkgai.md). It does not log the credential. The course runner opts into a HKGAI template setting that disables extended reasoning so the published text fits the host budget; the original server and unset API callers are unchanged. A completed reply is verified by its transport receipt. A provider connection or authentication failure halts the run without switching providers. An uncertain send is not repeated.

Each scenario has a separate authenticated host state and its four native identities. The first and second task use the same group. The harness stages are opening plan, specialist production, independent role review, and synthesis; the investment team also has a marketing handoff before the fund manager's synthesis. The provider is text-only. Prior role outputs cross the authorized same-group history boundary; targeted assignments are recorded as harness actions, not as fabricated human messages or model-initiated tools. An unconfirmed preference remains an assumption.

For research tasks, `--sources <notes.json>` supplies a JSON map from task ID (`S2T1`, etc.) to bounded public source observations. Verify source pages first and preserve retrieval evidence separately. The model does not browse or execute arbitrary tools. The runner accepts only its known local artifact filenames. `artifacts/` files are candidates until independently verified; the core host's own `question-*-brief.md` artifacts are input copies. Private host state and token files are not shareable evidence.

When a run exposes a defect, record the failing task, stage, evidence and fix, then use a new `--revision r2 --tasks S1T2` (select the affected IDs, preserving group state), optionally `--repair-notes <notes.json>` keyed by `S1T2.production` or similar. Previously generated files are kept, and completed idempotency keys are not automatically retried. Do not reattempt a group with an unresolved send. The runner writes exact-input, assignment, outcome, receipt, output and issue records to the ignored run directory. An `artifact_candidate` result is not a quality/acceptance claim.

## Independent verification

The optional Node browser check requires a locally installed Playwright module and Chrome. The validator uses a fresh offline context and serves only the passed HTML from a synthetic origin, so it can test real cross-version local storage without using a live browser session or starting a web server.

```powershell
node scripts/check_midtest_browser.cjs booking <booking.html>
node scripts/check_midtest_browser.cjs dashboard <booking.html> <dashboard.html>
node scripts/check_midtest_browser.cjs slides <semiconductors.html>
```

Verify the news and fund writeups against the source observations, the simulated allocation arithmetic and original task requirements. Preserve only independently accepted files in the final index, with hashes and rerun evidence. Keep formal content completeness review separate from the HKGAI run and from browser test status.
