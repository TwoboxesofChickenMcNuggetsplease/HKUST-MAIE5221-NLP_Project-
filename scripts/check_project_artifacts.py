"""Check starter provenance, English text, and the planned configuration template.

This is a source-tree check, not provider, Docker, or platform acceptance.
"""

from __future__ import annotations

import argparse
import re
import tomllib
from collections.abc import Sequence
from pathlib import Path

from check_english import find_non_english
from check_upstream_baseline import verify_baseline

TEMPLATE_KEYS = {
    "MACP_PROVIDER", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL", "DEEPSEEK_API_KEY",
    "HKGAI_BASE_URL", "HKGAI_MODEL", "HKGAI_API_KEY", "MACP_DB_PATH",
    "MACP_WORK_ROOT", "MACP_ARTIFACT_ROOT", "MACP_SANDBOX_IMAGE",
    "MACP_SEARCH_PROVIDER", "MACP_SEARCH_API_KEY",
}


def check_template(path: Path) -> list[str]:
    """Validate examples without loading local credentials or making requests."""
    settings: dict[str, str] = {}
    errors: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or key not in TEMPLATE_KEYS or key in settings:
            errors.append(f"Invalid or duplicate template setting at line {number}.")
            continue
        settings[key] = value.strip()
    for key in sorted(TEMPLATE_KEYS - settings.keys()):
        errors.append(f"Missing template setting: {key}")
    if settings.get("MACP_PROVIDER") not in {"deepseek", "hkgai"}:
        errors.append("The example provider must be DeepSeek or HKGAI.")
    for key, value in settings.items():
        if key.endswith("_API_KEY") and value:
            errors.append(f"Example credentials must be empty: {key}")
    return errors


def check_packaging(path: Path) -> list[str]:
    """Keep the project entry point and small platform extra within starter scope."""
    project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
    errors: list[str] = []
    if project.get("scripts", {}).get("macp") != "macp.ui.cli:main":
        errors.append("The macp entry point must target macp.ui.cli:main.")
    extras = project.get("optional-dependencies", {})
    names = {
        re.split(r"[<>=!~;\[\s]", dependency, maxsplit=1)[0].lower()
        for dependency in extras.get("platform", [])
    }
    if names != {"docker", "httpx", "beautifulsoup4"}:
        errors.append("The platform extra must contain only docker, httpx, and beautifulsoup4.")
    if not extras.get("dev"):
        errors.append("Retain the development extra for project verification.")
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    """Run read-only checks; fail with useful messages without exposing secrets."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        count, errors = verify_baseline(
            root, root / "docs" / "upstream" / "baseline_manifest.json"
        )
        checked, english_errors = find_non_english(root)
        errors.extend(f"Non-English artifact: {path}" for path in english_errors)
        errors.extend(check_template(root / ".env.example"))
        errors.extend(check_packaging(root / "pyproject.toml"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Cannot check starter artifacts: {exc}\n")
    if errors:
        for error in errors:
            print(error)
        return 1
    print(f"Verified {count} baseline records and {checked} English text files.")
    print("Starter configuration checks passed; runtime acceptance is not implied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
