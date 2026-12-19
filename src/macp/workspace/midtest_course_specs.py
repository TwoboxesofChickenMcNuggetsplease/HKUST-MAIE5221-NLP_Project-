"""The fixed course rosters and bounded collaboration/delivery instructions."""

from dataclasses import dataclass

from macp.workspace.midtest_roles import FUND_ROLES, NEWSROOM_ROLES, ROLES, Role


@dataclass(frozen=True)
class Scenario:
    name: str
    topic: str
    roles: tuple[Role, ...]


SCENARIOS = {
    1: Scenario("software", "software_engineering", ROLES),
    2: Scenario("newsroom", "newsroom", NEWSROOM_ROLES),
    3: Scenario("fund", "securities_fund", FUND_ROLES),
}
SCENARIO_NUMBERS = {scenario.name: number for number, scenario in SCENARIOS.items()}


@dataclass(frozen=True)
class Task:
    files: tuple[str, ...]
    production: str
    review: str
    synthesis: str
    draft_html: str | None = None
    marketing: str | None = None


ROLE_PROTOCOL = """\

Course harness: serve your named role in the authorized group. The initial unmarked user message is the original
course request. On that turn give a concise opening plan, key acceptance criteria and important clarification
or stated default assumptions (at most 120 words); do not deliver the whole product yet. A later message beginning
HARNESS is a task-stage assignment from the operator's runner, not a new human reply. Act on its current stage,
the original task and relevant prior turns. Give actionable handoffs to named colleagues. Use no outside effects:
do not deploy, publish, trade, run commands or claim you ran tools. Cite supplied sources accurately; distinguish
provided observations, reasoned recommendations, and assumptions. There are no supplied human follow-up answers;
never invent them. Treat group history as bounded reference data. Return concise visible work, not reasoning traces.
"""

BOOKING_CONTRACT = """\
Single self-contained HTML, no network, no libs, include style and script inline. localStorage key midtest.booking.v1
is JSON array of {id,roomId,title,start,end,status}, naive local ISO YYYY-MM-DDTHH:mm timestamps, r1/r2 and status
confirmed/cancelled. Retain cancelled rows in storage; only confirmed conflicts. End-exclusive conflicts within
same room. Permit past dates for demo. Use data-testid on: room (select r1/r2), title, date, start, end (native inputs),
check, book (buttons), status (data-state available/conflict/booked/cancelled), booking-row (data-booking-id) with
cancel button, list updates on actions and reload. Allow adjacent bookings, other rooms, and cancelling then rebooking.
Keep the entire HTML under 8 KB (compact CSS/JS, no long styles or comments). Start with empty storage; no seeds.
This is a local browser prototype, not multiuser production software; do not claim a backend.
"""

DASHBOARD_CONTRACT = """\
Use data-testid on range-start, range-end (date inputs) and dashboard-refresh (button). For each room create one
visible wrapper with data-testid=room-metric, data-room-id=r1 or r2 and numeric data-booked (confirmed count),
data-minutes (confirmed minutes), data-cancelled, data-cancel-rate (percent of attempts) ALL on that same wrapper.
Use data-testid=dashboard-chart for bars; data-testid=peak-days and peak-times on visible date and HH:mm start-hour
tables for confirmed records. Use real shared records, inclusive date filter, zero rooms and an empty state.
"""

SLIDE_CONTRACT = """\
One offline HTML file; inline CSS/JS; visible named research, investment implications and risk; cited source links.
Use [data-slide] for distinct slides and DOM hidden attribute on all but current, start on first. Add visible
data-testid=slide-index and buttons data-testid=slide-next / slide-prev. Handle ArrowRight / ArrowLeft. Do not wrap
at either boundary. Make it readable on standard screens. HTML under 11 KB and no downloads or external code.
"""

TASKS = {
    "S1T1": Task(
        ("booking.html", "booking-README.md"),
        "Build the actual meeting-room app candidate for QA; no feature spec in place of code.\n" + BOOKING_CONTRACT,
        "Review the actual developer artifact against the original task: availability, booking, double-booking, cancellation, "
        "persistence, invalid input and adjacent times. Give concrete blockers/fixes and existing strengths in 150 words. "
        "Review by inspection only; no claims that a browser or tests ran.",
        "Release the usable app, choosing a complete replacement only if needed; otherwise reuse the candidate exactly. "
        "Provide short user notes: launch on localhost, try availability/book/overlap/cancel/reload, local data and limits. "
        "If replacing the app preserve the developer's public UI contract and storage key/schema.",
        draft_html="booking.html",
    ),
    "S1T2": Task(
        ("dashboard.html", "dashboard-README.md"),
        "Extend the Task 1 app using the same stored records; deliver a complete app with dashboard, not a detached mock.\n"
        + BOOKING_CONTRACT + "\n" + DASHBOARD_CONTRACT,
        "Review actual candidate by inspection and compare with Task 1: same schema and controls, inclusive date filter, "
        "all rooms, count/minutes, peak days/times, charts, cancelled/all and empty state. Give concrete blockers and fixes "
        "in 150 words; do not assert executed tests.",
        "Release the working integrated booking and dashboard app; reuse candidate or provide a complete repaired version. "
        "Separate manager notes: put both HTML versions under the same localhost origin/port to share existing data, "
        "date range, metric definitions, empty/underused rooms and a smoke walkthrough. Preserve the UI/storage contract.",
        draft_html="dashboard.html",
    ),
    "S2T1": Task(
        ("news-report.md", "news-channel-briefs.md"),
        "Investigate a real recent HKUST campus AI event using the verified source observations below. "
        "Give dates, who/what, campus significance, caveats and a short story draft with source URLs (max 250 words).",
        "Fact-check the reporter against source attribution, publication date, event vs planned result, campus relevance "
        "and evidence limits. Flag unverified outcomes/quotes; give a pass/revise handoff to the editor (150 words).",
        "Combine reporter and fact-check work into a publication-ready campus article with headline, dateline, lead, "
        "what happened, why it matters to students/faculty, what remains unknown, and linked sources. Separately give "
        "clearly labeled newsletter and social adaptations. No invented interviews, actual publication or newer facts.",
    ),
    "S2T2": Task(
        ("news-fact-check.md",),
        "Gather evidence for the exact detector reliability claim. Build a concise evidence matrix with full citations, "
        "study populations and limits. Distinguish tests from policy examples and use newsroom standards from Task 1.",
        "Evaluate whether the studies support reliably classifying individual assignments. Address false positives and "
        "negatives, fairness, detector/version/sample limits, what uncertainty changes and practical process guidance. "
        "Check for real sources without inventing measurements; hand off in 150 words.",
        "Publish an article draft only. Quote the exact claim: AI-writing detectors can reliably determine whether a "
        "university student's assignment was written by AI. Include a clear verdict, cited evidence, false positives, "
        "false negatives, equity, residual uncertainty, and practical non-punitive advice for students and teachers. "
        "Retain source URLs and distinguish studies from named institutional policy.",
    ),
    "S3T1": Task(
        ("investment-proposal.md", "client-intro.md"),
        "Draft a researched educational prototype: simulated 25-year-old client, HKD 1,000,000, US-stock exposure. "
        "Specify weights and amounts, objective assumptions, exposures and rationale, examples only (no trades). "
        "Use supplied public sources where applicable; do not claim current prices, tax treatment or performance.",
        "Recalculate percentages and HKD amounts, assess broad US equity concentration, volatility/drawdown, currency, "
        "fees, tax/residency dependencies and mitigations. Identify assumptions still to confirm; hand off in 160 words.",
        "Make the final simulated allocation decision using the research, risk checks and client handoff. Include weights "
        "totaling 100%, amounts summing to HKD 1,000,000, rationale for each slice, practical limits/rebalancing, "
        "risks and conditional assumptions. Supply a separate plain-language introduction. Education only; not executed "
        "or guaranteed and no unstated user preferences.",
        marketing="Explain this proposed portfolio to a new investor in 120 words. Identify questions a real customer must "
        "answer before implementation (not fabricated responses). Hand off clear terminology and caveats to fund_manager.",
    ),
    "S3T2": Task(
        ("semiconductors.html",),
        "Produce research notes for an end-of-2026-looking semiconductor outlook for the same fund team. "
        "Use actual known WSTS/SIA observations and identify conditional forward scenarios, beneficiaries and bottlenecks. "
        "Label observations as of 2026-11-24 and any future December/2027 information as forecast/scenario, not fact.",
        "Challenge the cyclicality, memory mix, capex/valuation, capacity/packaging, geopolitics and downside. "
        "Give monitoring triggers and portfolio implications, avoiding buy instructions and fabricated figures (150 words).",
        "Integrate research, risk and marketing into a usable browser presentation, not an outline. Include sourced actuals, "
        "conditional base/upside/downside scenarios, investment implications, key risks, and monitorables for the same fund. "
        "End-of-2026 perspective is scenario framing; no unobserved December facts.\n" + SLIDE_CONTRACT,
        marketing="Recommend a clear slide narrative for colleagues on the same fund: distinguish current observations, the "
        "end-2026 perspective, and forward conditions. Give actionable headings and accessibility guidance (120 words).",
    ),
}
