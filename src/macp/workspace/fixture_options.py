"""Names and diagnostics shared by the CLI and the opt-in fixture executor."""

PILOT_MODES = ("single", "coder_reviewer")


class FixtureUnavailable(RuntimeError):
    """A safe local prerequisite diagnostic, never an execution result."""
