"""Offline arithmetic review checks; no model or code execution is required."""

import pytest

from macp.workspace.live_arithmetic import inconsistent_sums

pytestmark = pytest.mark.usefixtures("week02_no_network")


def test_flags_bad_intermediate_steps_with_original_line_numbers():
    text = (
        "A worked example:\n"
        "**50 + B + (30 − B) = 80 + 30 = 90.**\n"
        "\n"
        "10 + 10 + 10 + 10 + B + (40 − B) + 10 = "
        "50 + B + 40 − B + 10 = **90 min**.\n"
        "10 + 20 = 30 min.\n"
    )
    assert inconsistent_sums(text) == [2, 4]


@pytest.mark.parametrize(
    "line",
    [
        "1 + 2 = 4",
        "**20 + X + (4 - X) = 25.** The variable cancels.",
        "−(5 − (2 + 3)) = -1;",
        "base_cost + tax + 6 = 5 + tax + base_cost",
        "3 - loss - loss = 2 - loss - loss",
        "(-rate + .25) + rate = **.26 kg**.",
        "**1.01 + 0.02** = **1.04**",
        "9007199254740992 + .001 = 9007199254740992.002",
    ],
)
def test_detects_exact_contradictions(line):
    assert inconsistent_sums(line) == [1]


@pytest.mark.parametrize(
    "line",
    [
        "0.1 + 0.2 = .30",
        "X + (8 - X) = 5 + 3 = 8",
        "-(x - (y - 2)) = y - x - 2",
        "x + 1 = 3",
        "x + 1 = X + 2",
        "a + a + 1 = a + 2",
        "1 - x = x + 3",
        "This is wrong: 1 + 2 = 4",
        "1 + 2 = 4 in this draft",
        "2 * 3 = 7",
        "2**3 = 4**5",
        "2 / 3 = 1",
        "6 = 3!",
        "2x + 1 = 2x + 2",
        "100 + 1 = 1e2",
        "1 + 2 == 4",
        "1 + 2 = 4 =",
        "(1 + 2 = 4",
        "1 + () = 3",
        "2 3 = 5",
        "1 + = 3",
        "1 + 1 = 3 * 4 = 5",
        "f(1) + 2 = 4",
    ],
)
def test_ignores_correct_solvable_and_unsupported_lines(line):
    assert inconsistent_sums(line) == []


def test_respects_fence_type_length_and_unclosed_fences():
    text = "~~~~math\n1 = 2\n~~~\n1 = 2\n~~~~\n1 = 2\n\x60\x60\x60\n1 = 2"
    assert inconsistent_sums(text) == [6]


def test_review_is_bounded_and_never_parses_a_truncated_line():
    assert inconsistent_sums("1 + 1 = 3\n" * 20) == list(range(1, 9))
    assert inconsistent_sums("1 = 2" + " + 0" * 500 + "\n3 = 4") == [2]
    assert inconsistent_sums("1 = 2\n" + "x" * 300_000) == []
