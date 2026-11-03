"""Expose the repository foundation's help and version information."""

import argparse
from collections.abc import Sequence

from macp import __version__


def main(argv: Sequence[str] | None = None) -> int:
    """Display the base package interface without running agents or tools."""
    parser = argparse.ArgumentParser(
        prog="macp",
        description="Multi-Agent Collaborative Platform repository foundation.",
        epilog=(
            "Current scope: package, provenance, and CLI shell. "
            "See docs/repository_baseline.md for implementation status and next steps."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args(argv)
    parser.print_help()
    return 0
