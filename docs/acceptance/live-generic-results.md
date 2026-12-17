# Multitask live acceptance record

Snapshot: 2026-12-17, branch `multitask`. The baseline and early follow-ups
used `t2_hkgai-v3_fp8_1m_e7`; the independent batches used `deepseek-flash`.
This is an interim record, **not a release pass**. For reproduction, see
[the test procedure](live-generic-test.md#live-acceptance-procedure).
Only the generic server is under test. The fixed-roster demos are separate.

## Before the recovery changes

The six original runs in the default store planned successfully. Their 41
HTTP 200 responses reported 142,111 tokens in total. One run published a
file; none demonstrated the full acceptance criteria with tool evidence.

| Task | Run ID | Steps | Calls | Tokens | Observed outcome |
| --- | --- | ---: | ---: | ---: | --- |
| Booking | `29dfccf308f34aceb8fab2a3b5bf8ae8` | 10 | 2 | 3,497 | Invalid work |
| Dashboard | `84511d0e95e9463ea30426d2701aab94` | 8 | 4 | 12,768 | Invalid work |
| Campus news | `25f15980df994fe3a700244e26442c4b` | 6 | 5 | 12,705 | Invalid work |
| Detector fact-check | `361f537ba3de4df8845e8aca7e4a468c` | 7 | 12 | 37,552 | File published; source visits unsupported |
| Investment | `a720059288d24d93af2f9c53682a432f` | 7 | 8 | 21,975 | Invalid work |
| Slides | `1bde21079c1946d2b0f0b116228adabc` | 7 | 10 | 53,614 | Both revision responses stopped at 4,096 tokens |

The four work failures occurred after the provider returned text. The old
host did not retain the rejected raw replies, so the exact offending fields
cannot be reconstructed. The slides finished all seven assignments before
the two length stops. A source claim in an old answer is not evidence of
retrieval. These observations are distinct from the later offline tests.

## First live run on the isolated generic instance

All three original roster documents were parsed without editing. The 12
role IDs, names and duties matched their original definitions. This is a
parser check, not six live planning passes. The first software task used
the complete task file and original role file. The three other probes used
only the task text from the
[auto-mode probes](live-generic-test.md#independent-auto-mode-probes).

At this checkpoint the four v1 runs on port 8774 accounted for 21 HTTP 200
responses and 32,393 reported tokens. They predate the follow-up fixes for
file claims, mandatory questions and output constraints.

| Task | Run ID | Roles / steps | Calls | Tokens | Host status | Independent decision |
| --- | --- | ---: | ---: | ---: | --- | --- |
| Booking | `9c1a8fb3cb9748dabe31492bc8bf0625` | 4 / 7 | 5 | 10,076 | Waiting | Interface and delivery choice pending. No evidence for two claimed writes. |
| Museum label | `73d7e6d8b44d41309d2168573a3ccf16` | 1 / 1 | 4 | 3,870 | Succeeded | Reject: 40 whitespace-separated words instead of 45-55, unsupported detail and a speculative final question. |
| Freight CSV | `e78431063fc74964b461a3f646012d6d` | 1 / 3 | 8 | 11,804 | Succeeded | Correct data, wrong file extension. Retest required. |
| Rehearsal | `c5b95028777543f88359e96bc0c7fc35` | 4 / 4 | 4 | 6,643 | Waiting | Two workers asked for the start time and break length. No assumed answers. |

The host rejected a self-addressed message without losing the booking
worker's text. Rehearsal recovered a role-ID planning error. Freight
recovered an invalid review response. Each recovery used one local repair.
The two downloaded files matched their recorded SHA-256 hashes. Independent
CSV parsing gave observed counts 56 and 39 and variances -4 and +1; the
total was 95 observed versus 98 expected, a variance of -3. One successful
`data.analyze` operation confirms the sum of all seven observations only.
The file was served as Markdown. A model's positive review did not override
either of the independent rejections.

The read-only verifier reproduced both rejections with independent
`--words`, `--extension` and `--require-tool` requirements. It reported
`output` on both runs and confirmed the freight operation. No stored plan
was amended and no new model request was made for these checks.

## Live follow-ups on the same pre-upgrade process

These were requests to correct the preceding deliveries, not new auto-mode
teams. Each continuation kept the original session, roles and agent IDs.
The complete prior file in each v2 context matched the bytes downloaded
from v1. Both corrections were independently rejected.

| Task | Run ID | Roles / steps | Calls | Tokens | Outcome |
| --- | --- | ---: | ---: | ---: | --- |
| Freight v2 | `b18d5dcacb9840688c509d85be8b5b88` | 1 / 4 + 1 | 16 | 37,089 | Failed before synthesis. No final file. |
| Museum v2 | `66f873f1984245e6a9acd5addb91a561` | 1 / 2 | 10 | 21,563 | Host succeeded; reject: 41 words and unsupported details. |

Freight used three successful `data.analyze` operations. The input digests
matched the two original batches (A twice, B once). Independent CSV parsing
of the `write_csv` **intermediate** download confirmed the header, row
order and all totals. Three work protocol corrections and two follow-up
review corrections contributed to the 16-call limit. The reviewer mistook
the earlier Markdown attachment for a current delivery. The host issued
zero synthesis requests. No extra calls were granted to the exhausted run.

The museum team made three successful `text.analyze` calls. The recorded
counts were 38, 39 and 38; none measured the final text. Two review
corrections resolved schema errors but the reviewer incorrectly reported
that the word limit was met. The 217-byte download matched its recorded
digest. It invented mechanism details. The verifier reported both
`unmeasured_text` and `output` when asked to check the tool and length.

Together, the four v1 runs at the checkpoint and these two follow-ups
accounted for 47 HTTP 200 responses and 91,045 reported tokens. The new
budget reservation, pre-synthesis review instructions, exact draft
measurement links and output checks were **not** loaded in that process.
Offline regression of the fixes does not replace another live run.

## Later HKGAI outcomes on port 8774

Booking and rehearsal resumed under authorized test assumptions, not
confirmed user preferences. The numbers below are **cumulative per run**;
do not add the earlier waiting snapshots a second time.

| Task | Run ID | Calls | Tokens | Outcome |
| --- | --- | ---: | ---: | --- |
| Booking v1 | `9c1a8fb3cb9748dabe31492bc8bf0625` | 13 | 83,246 | Host succeeded; rejected on static review. |
| Dashboard v2 | `e44e40efa94e402a9c022bff68d67813` | 16 | 288,669 | `invalid_continuation` in `releasePrep`; no final file. |
| Rehearsal | `c5b95028777543f88359e96bc0c7fc35` | 10 | 18,372 | Failed at the old `question_limit`. |
| Campus news | `15fbc66bc398494081e3b5b397c3fb12` | 22 | 114,336 | Failed at the old `question_limit`. |

The booking interface reduced 09:00 and 09:30 to the same hour, so the
server would reject the resulting zero-length reservation. Availability
also ignored the selected room. Neither software run recorded tool evidence
for functional tests. Dashboard v2 retained all four agent identities and
the exact 20,746-byte v1 file (matching SHA-256). That demonstrates file
continuity, not a working dashboard or persistence of booking records.

## Independent DeepSeek runs on port 8774

All six runs matched the original task and role files exactly. Each planned
four roles and five steps in a **separate v1 session**. The second task of
each pair therefore did not test continuity. The six runs recorded 50 HTTPS
200 responses and 355,068 reported tokens. One published a file; none
passed full independent acceptance.

Booking allowed up to eight steps, one feedback round, quality review and
22 calls, including a targeted retry. The remaining five used a basic
completion check: five steps, no feedback rounds or review, and 16 calls.
These are per-run ceilings, not prescribed plans.

| Task | Run ID | Calls | Tokens | Outcome |
| --- | --- | ---: | ---: | --- |
| Booking | `d3316d706ef64cfd8ed4e085355faa83` | 5 | 37,517 | `empty_reply` in `implementation` |
| Dashboard | `aee288ab9c9e4873962df9bc3d74d189` | 4 | 21,898 | `empty_reply` in `requirements_contract` |
| Campus news | `93c9390f2de54c2a92d9d7b0fb14d272` | 11 | 71,725 | `unsupported_claim` in `final_editorial_review` |
| Detector fact-check | `9118df0a916941ab83cbb1f3795560ec` | 14 | 67,666 | Published Markdown; external verification incomplete. |
| Investment | `998827924f8742aea99949b773bb6b1c` | 6 | 50,061 | `tool_limit` in `research_and_options` |
| Slides | `ac216b8f48ac464698778032c00e8727` | 10 | 106,201 | `empty_reply` in `html_slides` |

Each terminal empty reply used all 10,752 completion tokens and returned
zero visible characters with `finish_reason=length`. There was no text to
continue. The current host reports this as `output_limit_no_text` while
retaining `empty_reply` in the provider receipt. The campus news claim
checker rejected three editorial replies in error. The offline correction
does not change the failed live result.

The fact-check file matched its 2,762-byte size and SHA-256. Its three
successful text analyses did not verify sources. All 11 web operations on
that task and all 15 on the other five returned `PAGE_UNAVAILABLE`.

The separate auto-mode museum run `e1a29cb94e2b487ca3db498438d65e4d`
planned one role and one step but stopped at `provider_transport_error`.
It is excluded from the six-task totals. These runs still used the old
question flow with authorized test assumptions where needed. They did not
exercise automatic continuation without user questions or the revised
output limits.

## Independent DeepSeek retest on port 8775

All six tasks produced plans. Only one produced a download, and **none
passed independent acceptance**. The 41 model calls all returned HTTP 200
and reported 373,697 tokens in total.

The original role documents and task texts matched the saved inputs
byte for byte. Each run started a separate v1 session with four roles,
so this batch did not test continuity. All used `deepseek-flash` with
`preview=true`, `max_steps=5`, `max_rounds=0`, `max_calls=16` and
`quality_review=false`. The host included per-reply prompt limits. It
did not send explicit thinking or reasoning-effort settings or use
DeepSeek Search. The web tools below were local workbench adapters.

| Task | Run ID | Steps | Calls | Tokens | Outcome |
| --- | --- | ---: | ---: | ---: | --- |
| Booking | `386f8141dc85402092a87306ab5a7bac` | 5 | 2 | 16,530 | `output_limit_no_text` in `define_scope` |
| Dashboard | `2fcdc29ffa6042b0b4252baaeb703ec6` | 5 | 3 | 27,333 | `output_limit_no_text` in `implement` |
| Campus news | `97fb4b6b477945deb12a8b23df5ab73b` | 5 | 14 | 117,406 | Draft on editorial hold |
| Detector fact-check | `4ed8969ed70448e386039fa9399f3b0c` | 5 | 7 | 47,658 | `unsupported_claim` in `evidence_dossier` |
| Investment | `9d59b6da80fa4aa6b20a937e1a50300b` | 4 | 7 | 59,842 | `invalid_continuation` in `investment_proposal` |
| Slides | `190829c8bc0648899ff930819b3221ba` | 5 | 8 | 104,928 | `invalid_continuation` in `blueprint` |

Four responses ended at 10,752 completion tokens. Both software tasks
returned zero visible characters on the failed step. The receipts record
`empty_reply` and `finish_reason=length`; there was no prefix to continue.
Investment and slides retained prefixes of 21,135 and 16,562 characters,
respectively. Each received one continuation with a 16,384-token ceiling.
Neither continuation passed the host's join checks. The prefixes are
intermediate work, not complete deliverables.

All 25 web tool calls returned `PAGE_UNAVAILABLE`: 11 for campus news,
six for the detector fact-check and four for each investment-team task.
The adapter caches failures, so these counts do not measure network
requests. No page was retrieved. The only successful tool call was
`data.analyze` on the investment proposal; it did not verify external data.

The 15,229-byte campus news download matched its recorded SHA-256 and
passed the structural check. The draft explicitly says `UNPUBLISHED` and
`EDITORIAL HOLD`. It is neither source-verified nor ready for publication.

## DeepSeek direct-answer runs on port 8776

These records used `deepseek-flash` with thinking disabled, no effort
field and a 16,384-token configured ceiling. The actual per-call budgets
were lower for some stages. Across the six independent v1 sessions below,
all original task and role files matched byte for byte. Six plans passed
on the first attempt, four downloads matched the recorded hashes and two
tasks failed. The 48 HTTP 200 chat responses reported 246,942 input and
129,563 completion tokens (376,505 total), one length stop and no empty
replies. The eight separate search operations yielded no usable sources.
These counts exclude the 14 additional calls for booking v2-v4, which
requested a single offline HTML application and referenced v1 in the same
session. They are follow-ups, not independent passes on the original input.

| Task | Run ID | Calls | Total tokens | Result |
| --- | --- | ---: | ---: | --- |
| Booking v1 | `c8c5da985a5243f5a9aa9d034069339b` | 9 | 100,322 | Markdown with a Node backend, not a directly usable HTML file |
| Booking v2 | `3958625e651b4af997f739ba6188b016` | 3 | 59,235 | No admitted plan; extra field, excess steps, then a repeated flag |
| Booking v3 | `6c917e1df597411983f865ad4a806d07` | 3 | 58,869 | No admitted plan; missing role assignments and repeated flags |
| Booking v4 | `704a1fe6e2894811a82863d5f9566a24` | 8 | 182,707 | Downloaded `answer.html`, 32,140 bytes; static inspection only |
| Dashboard v1 | `e7d62fb228464f92b7d126c20cb15c0c` | 9 | 63,365 | Four work steps completed; `invalid_continuation` in synthesis |
| Campus news v1 | `2f307e777f484550a1c07831851ba679` | 10 | 42,547 | Internal draft only; four search calls each reported three matches but no sources or excerpts |
| Detector fact-check v1 | `c3ccfbdbbddb4042b974f362471918be` | 6 | 22,902 | `unsupported_claim` in fact-checking; two downstream steps skipped |

The standalone dashboard had no booking artifact to extend. Two work
steps recovered from JSON errors. Synthesis reached 12,800 completion
tokens with a second file header inside the first block. The next reply
had neither a matching byte offset nor an exact overlap. No file was
published. Resuming the same prefix would retain the nested header.

The detector fact-checker's four searches each reported three matches but
no sources or excerpts. The host rejected the unsupported retrieval claim
twice. The stored search receipts do not explain why matches were filtered.
Later adapter diagnostics count usable results and drop reasons separately;
these older runs cannot validate those counters.

The v4 file matched SHA-256
`36966cc9c90f268c15ed4ae4c0dd560867f0b5826fa79e119ecd7cc300c74f26`.
It embeds scripts and styles, filters conflicts by room and date, permits
adjacent intervals and cancels by ID. It uses local browser storage, not a
shared booking service. Tabs can overwrite stale snapshots, the last minute
of the day is not bookable, and write failures roll back despite a message
about in-memory changes. No generated script was executed. This is a
single-device prototype, not a verified shared deployment.

All v4 calls ended with `stop`. The first plan repeated `long_form: false`
after just 573 of 3,072 tokens. Repair succeeded, as did a later JSON repair
for the reviewer. Synthesis used 9,311 of 12,800 completion tokens. The
updated parser admitted the last stored proposal from both v2 and v3 in
offline replay, but rejected missing roles, extra keys and excess steps.
Replay does not change the failed runs. No live run in these two batches
recorded reasoning token counts. Different briefs, plans and limits prevent
attributing the outcomes to reasoning effort alone.

### Scenario 3: independent v1 tests on the same direct-answer host

Both original task files and the role document matched byte for byte.
Both runs used four roles in separate sessions, with at most five steps,
16 calls, no feedback rounds and no optional quality review. Each plan
passed on the first attempt. There were 14 HTTP 200 responses, 147,369
reported tokens, zero length stops, zero empty replies and no skipped
steps. Both downloads matched their SHA-256 records. Neither team used
the authorized search tool. These are delivery passes, not independently
verified research or investment guidance.

| Task | Run ID | Steps | Calls | Input / completion tokens | Output |
| --- | --- | ---: | ---: | ---: | --- |
| Proposal | `a9e0226eef4242f6aca88118c8bcd1d2` | 4 | 6 | 31,580 / 15,628 | `answer.md`, 21,093 bytes |
| Slides | `78cbf96f5805481ea5224fa561201608` | 5 | 8 | 64,546 / 35,615 | `answer.html`, 35,442 bytes |

The proposal separates assumptions from client facts. The seven rows sum
to 100% and HKD 1,000,000. Section 3.2 double-counts the US growth sleeve:
45% + 10% is 55% before optional stocks. Omitting the 10% optional sleeve
leaves equity at 77.5% of original capital, not 78.5%. Market, tax and
fee claims lack observed primary evidence.

The 16-slide deck includes inline styles and script, buttons, keyboard
controls and touch navigation. Its script passed a syntax-only check.
No generated HTML was executed. An unsupported verification statement in
the first research attempt was rejected and repaired. The deck discloses
the missing research; its scenarios are not verified market observations.

## Offline regression

The checkpoint after adding search diagnostics passed 726 focused tests,
the offline browser fixture, Ruff checks and JavaScript syntax checks.

The subsequent default suite passed 3,163 tests, skipped 17 and deselected
52. The final legacy retry check passed with the full 72-test recovery
module. Browser checks covered the selected output format and optional
reasoning counts without double-counting. The live 8776 process predates
these changes; its results do not test those changes.

The default suite run started before the DeepSeek controls passed 3,061
tests, skipped 17 and deselected 52. After the controls and the optional
DeepSeek Search adapter were added, the focused workbench suite passed
670 tests. The counts overlap. The browser fixture, Ruff and JavaScript
syntax checks passed. Mock transports checked the exact request fields,
gateway isolation, per-role search authorization, and the distinction
between a search summary and returned page content. They did not verify
live account permissions or completion quality with these settings. A separate
offline continuity probe used the three original document and task pairs
with inert markers, verified the same 12 identities across v1 and v2 and
checked that the verifier rejected these as live runs. It did not test
model quality.

The English scan passed for the edited areas. The whole-tree English and
project artifact checks flagged an existing untracked HTML handoff outside
this workbench. It was left unchanged.

## Remaining acceptance checks

Use fresh sessions to retest independent completion on the updated host.
For separate continuity coverage, run each pair in one team from v1 to v2.
Repeat all three auto-mode probes.
Check the published files against the original requirements and distinguish
assumptions from verified facts. Specifically:

- Exercise conflicting and simultaneous reservations, cancellation, rebooking
  and reload in isolation. Compare dashboard counts, durations, peaks and
  cancellations with the same records across both date boundaries.
- Check the event date, publication variants and detector limitations against
  primary sources. Recalculate allocations and currency conversions from
  dated inputs. Inspect slide navigation and readability in isolation.
- Check the museum word count and factual scope, freight CSV format and
  totals, and the rehearsal's 90-minute schedule, single break and props list.

The Docker engine was unavailable at the last check. Offline workbench
browser tests do not execute generated programs or validate their behavior.
