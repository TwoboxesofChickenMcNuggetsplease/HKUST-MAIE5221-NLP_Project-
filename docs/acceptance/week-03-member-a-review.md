# Week 3 Member A: fixed review and delivery evidence

Local verification of the updated collaboration amendment, November 23, 2026.
The base was the integrated B/C/D tree `acbf0f9`, with the Week 3 A working
changes. This record concerns A's host, not a new Week 1 result or a release
gate for a live model, browser, or paired research pilot.

## Observed paths

Four actual local Docker runs exercised the public workspace service routes,
the pinned `inclusive-sum` fixture, B's single-turn adapter with a fake
provider, C's fixed isolated executor, an independent root check, and explicit
authenticated human acceptance. The image was
`sha256:2e46f2e0f1e74d8bf85b1dbb11b55ba00a0656556f8ed736ca281eccd98583f5`.
The first runner invocation passed both direct and rework cases in 29.57 s
(zero skips); the later corrected-input case passed in 14.29 s, and the
post-Coder clarification/restart case passed in 31.59 s (both zero skips).
This is not evidence of human/model task performance or token cost.

| Path | Work item / run | Model requests | Observed delivery |
| --- | --- | ---: | --- |
| Accept, revision 1 | `workitem_82f3304c378e40098b258cdb6da7fd44` / `run_7d795af38a3d46118204bc045ee6aae8` | 7 | Independent root check passed; invalid candidate hash denied; accepted once, `deliveryreview_e956461473dc4cedbf371d672273348c`. |
| One rework, revision 1 | `workitem_153aae6927aa4975980134bfaf5cb430` / `run_c5c4fb687c6444599fe3456fd170dd8d` | 14 | Original Reviewer requested changes. Fresh Coder added the requested explanatory comment and submitted a different patch and snapshot to a fresh Reviewer; original root independently checked the new bytes. Human receipt `deliveryreview_d5b6740909064072b3e9e41df27534e1`. |
| Human clarification before start, revision 2 | `workitem_66c74f04c9c745cebc14c9dd1c7814b8` / `run_2710c063ff9a43e897a27f61394d947f` | 7 | First Coder receipt acknowledged the clarification, and the actual Reviewer prompt included it. With the same patch bytes, revision 1 was denied; only the correct revision/current hashes/checks yielded `deliveryreview_adcff5c246ad40acb32496ea962d9029`. |
| Clarification after the first Coder, restart, explicit fresh pair | `workitem_8b2c5032d40c44af86bf6f0b9d526fc2` / `run_c8507a1154b846159025540d20a0c477` | 6 + 7 | Old evidence rejected; new Coder and Reviewer each attributed the same actual human text to a private request. A fresh independently checked revision-2 candidate yielded `deliveryreview_cccd1d42896e4357ab892b61b6511336`. |

In each case the work item remained `in_review` after the trusted root's
success until a human accepted it. Replaying the human command returned the
same receipt. A synthetically passing root check cannot enter this path.

### Per-round/budget readback

For the one-rework run, both rounds shared intake
`intake_2bb37ab97cb14c90b9e7205dd4e8a4f9`, original ledger
`ledger_9477f0d49f00477babd309ac4982f9a8`, and wall deadline
`2026-11-23T04:39:36.467644Z`. Each child was a distinct depth-one assignment;
all four attempts ended at generation 0 under the same host lease identity.

| Stage | Durable task | Durable attempt |
| --- | --- | --- |
| Coder | `task_aca0b6f038be4e9485ca32eef4e7fb38` | `attempt_2e41ded23e2c453997665bb1cc7fc876` |
| Reviewer (partial) | `task_d3faa5dabde24e6e9552ce7b3521eee5` | `attempt_058dfd9c47724daebe67b4f763df2756` |
| Rework Coder | `task_4e75a8c801b944fb9c5576d236dcabea` | `attempt_1145aba805084200bb5254dc6c4a2e91` |
| Rework Reviewer (completed) | `task_341f3dc8243143e59280f05492236e44` | `attempt_551b4c527a754ff4900a823eb4a42c98` |

The first advisory request `request_f47d2334124e4ccd804ec5f0caa73711`
reviewed patch `46cb3b3694110ce2a2c6c8b8eade0b33f6e51d2eea29df45f97a1fb7cf2b02ff`.
The second, `request_e7efe912a9e24ac08e94bb04292c8e9a`, reviewed patch
`395283e5a33c130ed848f5690cc25373c04781bbae55b722b223a19f50e9bb53`
on snapshot `ad885a02d9bf58dfa6d3297e57e25effd54859af015a986044cad00e0e9d4543`.
The final Coder check was `operation_722fb05a824b6e2e0771a6ee0d60f13199eb6ed79063ca19876e16b1d28cbfe9`;
the independent root check was `operation_bead5261f318cdd7c239e4a92e67fb8e95d8504c17031dcf2dc6672dc41f624b`.
The direct and corrected single-pair intakes were
`intake_89289814014548dcb41bcacebb206c17` and
`intake_592b12a8bf034cb49e5cb640120544f3`, respectively. Readback of the
three run databases found 7 / 14 / 7 fake request usage rows, all explicitly
`unavailable`; unknown token usage was not converted to a zero charge.

Local JUnit evidence: `.macp/week3-reviewed-delivery-real.xml` and
`.macp/week3-reviewed-delivery-correction-real.xml`. The corresponding original
SQLite evidence is under `.macp/week3-reviewed-real-20261123-a1/` and
`.macp/week3-reviewed-real-correction-20261123-a1/`. Local JUnit and databases
are intentionally not repository dependencies. The tests regenerate fresh
IDs rather than replaying those observations.

## Recovery and negative coverage

The separate offline host suite passed 9 cases in 45.15 s using the same real
workspace transactions and worker, with a test double only at the container
boundary. The negative cases included unsuccessful coding checks (Reviewer
never released), insufficient root budget before review or rework (no extra
root/request), a second user's artifact ACL denial, and a genuine clarification
at the review result boundary (attempted request still charged, obsolete result
not published). No synthetic verdict reached Done.

The host was closed and reopened at three injected boundaries:

- Coder stage and checks durable, Reviewer not released: explicit authenticated
  resume ran only one Reviewer request and the independent check.
- Reviewer receipt durable, projection unfinished: explicit resume reconciled
  the same receipt, with zero additional model requests.
- Reviewer released and charged, request outcome unknown: no blind replay, no
  successful delivery, and no replacement work.

### Clarification after a Coder has already exited

A sealed Coder result on revision 1 is never relabelled as revision 2. When
the first Coder has finished, a human clarification persists one of two
actionable paths:

- `input_superseded_resume_fresh_pair`: the old Reviewer was never charged,
  or its exact advisory and raw request receipt are both durable. There is
  no unresolved external work or independent root operation, and the original
  budget covers all six fresh Coder requests plus one fresh Reviewer request.
  Reopen and status reads do nothing. Only the authenticated claimant's
  explicit `/v1/resume` can admit the one fresh depth-one pair; it never
  repeats old work. An unused old Reviewer is cancelled without a request
  and its grant is revoked. A completed old advisory stays immutable.
- `input_superseded_{outcome_unresolved,budget_insufficient,revision_limit}_cancel_then_linked_item`:
  cancel and wait for cleanup before creating linked successor work. An old
  charged Reviewer, a started independent root effect, or a lost resume is
  not permission to replay. Capped allocations/unknown usage are kept on
  the original ledger; no second rework pair or alternate root is created.

The public host's prior cases and the five new stale-input boundary cases
passed together offline (14 passed in 147.16 s, no container in these cases).
Both safe cases were stopped, clarified, reopened, and explicitly resumed;
they each required seven new model requests, and reading the same resume
command a second time spent zero. Both generated a different patch, snapshot,
and coding check for revision 2. The test-only root verifier could not accept
delivery.

One additional offline stop after recording the explicit human rework intent
also passed (13.46 s). On restart its outcome was marked unknown, the
cancel/linked-work guidance persisted, replaying the command was a read, and
neither a replacement nor an extra tool/model call appeared.

In the real Docker restart case the root ledger was
`ledger_8c16ea64b2d64948bc653e53a49a2aa3`, with its original deadline
`2026-11-23T05:11:38.900557Z`. The superseded report was
`operation_c24f40b300b3a8edeb2f162371fe41602f1ab817f06d924c80809e500e04b0ab`;
the new report was `operation_2dd4c8b16b803942a0da3a1274049bed9788459851c2b66a95a369e5dc1db543`.
The new Coder check was `operation_3b3a8a0dc51921d4b17706e61a6be7d6c6f900b4251c3e86e918d109488cd603`
and the separate root check was `operation_4a8daa85c3cc2aee9d1e105107ccd13b72c9bb5831bc52f4f04f12e98663e466`.
The authorized final Reviewer request was `request_9d6488b70cfd4767b1f0b770fe57a7f2`.
Read-only inspection of this Run found one root and four children, all at
generation 0; the stages' assigned input revisions were `1 / 1 / 2 / 2`.
All used intake `intake_3f68ed7638a44ba9aba5b92231bc7605`. Its initial cap
was 14 model calls and 8192 tokens. There were 13 distinct request usage
rows; each explicitly reported unavailable actuals, not zero tokens or cost.
Local raw evidence: `.macp/week3-supersession-real.xml`,
`.macp/week3-supersession-real-20261123-a3/`,
`.macp/week3-supersession-offline.xml`, and `.macp/week3-supersession-intent.xml`.
SHA-256 of that real-run JUnit report:
`05685a280cb011baa11f833602d582a38cc23a72202c72ccb813a7413fcb4ba4`.

Run the focused checks from the repository root using the project environment:

```powershell
python -m pytest -q -m "not sandbox" tests/macp/integration/test_workspace_review_pipeline.py tests/macp/integration/test_workspace_review_supersession.py
python -m pytest -q -rs -o junit_family=legacy -m sandbox tests/macp/integration/test_workspace_review_pipeline.py tests/macp/integration/test_workspace_review_supersession.py
```

The second command needs a reachable local Docker engine and already-present
pinned image. A skip is not a pass. On Windows, select a new workspace-local
pytest temporary directory if the default directory cannot be used.
