"""Conservative, non-executing checks for standalone additive identities."""

import re
from collections import Counter
from fractions import Fraction

_TOKEN = re.compile(r"[0-9]+(?:\.[0-9]+)?|\.[0-9]+|[A-Za-z][A-Za-z0-9_]*|\S")
_BOLD = re.compile(r"(?<![\w*)])\*\*([^*]+)\*\*(?![\w*(])")
_FENCE = re.compile(r"(\x60{3,}|~{3,})(.*)")


def _side(expression: str) -> tuple[Counter[str], Fraction]:
    """Collect signed coefficients and the exact constant without evaluating code."""
    variables: Counter[str] = Counter()
    constant = Fraction()
    # Each open parenthesis carries the cumulative sign of its enclosing terms.
    signs = [1]
    sign = 1
    state = "start"
    for token in _TOKEN.findall(expression):
        if token in ("+", "-") and state != "sign":
            sign = -1 if token == "-" else 1
            state = "sign"
        elif token == ")" and state == "term" and len(signs) > 1:
            signs.pop()
        elif state == "term":
            raise ValueError
        elif token == "(":
            signs.append(signs[-1] * sign)
            sign = 1
            state = "start"
        else:
            if token.isidentifier():
                variables[token] += signs[-1] * sign
            elif token[0] in ".0123456789":
                constant += signs[-1] * sign * Fraction(token)
            else:
                raise ValueError
            state = "term"
    if state != "term" or len(signs) != 1:
        raise ValueError
    return variables, constant


def _inconsistent(line: str) -> bool:
    # Keep unsupported operators (including exponentiation) out of the grammar.
    # A bold equation can form its own sentence before explanatory prose.
    first = _BOLD.match(line)
    if first and first[1].endswith((".", "。")) and line[first.end() :].startswith(" "):
        line = first[1]
    line = _BOLD.sub(r"\1", line).replace("−", "-")
    line = re.sub(r"[.,;。；，]$", "", line).strip()
    line = re.sub(r"(?<=[0-9)])\s+[A-Za-z]{1,8}$", "", line)
    try:
        sides = [_side(part) for part in line.split("=")]
    except ValueError:
        return False
    # Different coefficients mean the line may be asking to solve for a variable.
    variables, constant = sides[0]
    return all(v == variables for v, _ in sides) and any(
        c != constant for _, c in sides
    )


def inconsistent_sums(text: str) -> list[int]:
    """Report at most eight 1-based line numbers; skip code and uncertain syntax."""
    if len(text) > 256_000:
        return []
    issues = []
    fence = ""
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        marker = _FENCE.fullmatch(line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif not fence and "=" in line and len(line) <= 512 and _inconsistent(line):
            issues.append(number)
            if len(issues) == 8:
                break
    return issues
