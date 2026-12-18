# Test results and performance report

## Task completion rate

The document delivery rate for the Mid-test was 66.7% (4/6). When the downloaded file matches its recorded SHA-256 hash value, it is counted as a successful delivery.

| test item | result  | ratio |
|---|---:|---:|
| FinalExam 2: Tasks completed | 10/10 | 100% |
| FinalExam 2: Planned subtasks completed | 42/42 | 100% |
| Fund Team: Subtask Completed | 9/9 | 100% |
| Automated team building: delivered files | 3/3 | 100% |
| Automated team building: tasks that pass content review | 1/3 | 33.3% |
| Local benchmark test: Completed runs | 30/30 | 100% |
| Local benchmark test: completed subtask | 90/90 | 100% |

FinalExam 2 tasks used four assigned roles in separate sessions with the HKChat model `t2_deepseek-v4-1-flash-1017_fp8_1m`. Task completion uses the successful run and a matching artifact SHA-256. Each planned work step counts as a subtask.

Browser tests covered equipment lending, reimbursement claims and workshop registration. The lost-and-found application passed 16 unit tests, with records checked across four separate processes.

## Execution time

We used a fixed model response locally and ran the same library accessibility guide task 30 times, recording the time taken from task creation to file generation for each run. During each run, two agents complete a total of three subtasks and one revision.

| Mean | Median | 95th percentile |
|---:|---:|---:|
| 151 ms | 155 ms | 186 ms |

FinalExam 2 execution time from task assignment to output generation:

| ID | Task | Completed subtasks | Model calls | Time (s) |
|---|---|---:|---:|---:|
| 01 | Equipment lending | 6/6 | 10 | 387.0 |
| 02 | Reimbursement claims | 4/4 | 7 | 303.6 |
| 03 | Campus accessibility | 4/4 | 8 | 179.1 |
| 04 | Student housing fact-check | 4/4 | 9 | 119.3 |
| 05 | Portfolio adjustment | 4/4 | 12 | 225.9 |
| 06 | Retirement withdrawals | 4/4 | 15 | 677.2 |
| 07 | Workshop registration | 4/4 | 6 | 211.0 |
| 08 | Lost and found | 4/4 | 7 | 250.5 |
| 09 | Reusable cup fact-check | 4/4 | 9 | 147.7 |
| 10 | Clinic fees | 4/4 | 12 | 218.7 |
| **Total** | **10 tasks** | **42/42** | **95** | **2,720.0** |

Average time was **272.0 seconds per task**; median time was **222.3 seconds**. The total adds per-task elapsed times; several tasks ran concurrently.

## Failure mode

Output assembly: Due to the system's inability to splice two code snippets, dashboard generation stopped after completing four subtasks.
Concurrent booking: When two tabs book the same room and time slot simultaneously, the second booking covers the first booking.
Fact checking: The system misjudges the statement "suggesting verification of a certain statement" as "completed verification". The detector fact-check search filter rejected all 15 results.
Content accuracy: Campus news and semiconductor reports lack supporting sources; the investment proposal recalculated an equity allocation twice.
Content review: Among the three tasks assigned to the automated team building, only the freight reconciliation passed the review. The exhibit labels added unfounded details, while the rehearsal schedule was reduced by 10 minutes.

FinalExam 2 observations included four runs that stopped at a continuation byte-position error and four empty replies. The campus-accessibility task also had an empty revision. The retirement task had an empty reply and a truncated revision; the clinic-fee task had an HTTP 500 error during revision. An independent arithmetic check found three annual growth figures that differed by HKD 1–2. The reusable-cup article and table note totalled 509 words.

## Evolution of intelligent agent memory during testing


Each intelligent agent can retain up to four recent notes or excerpts from their own work. According to user feedback, the booking team adjusted its server based design to a single offline page in version 4. Subsequently, these four intelligent agents reused the page to plan the dashboard.

Across the 10 FinalExam 2 sessions, agents recorded 16 private notes and exchanged 19 feedback messages. In the reusable-cup task, the chief editor recorded the emissions thresholds. Fact-checker feedback asked the editor to distinguish the point of equal emissions from the first use at which emissions were lower.

The memory mechanism can also perpetuate errors. The rehearsal schedule text and table used different break durations, leaving a total of 80 minutes against a 90-minute target.
