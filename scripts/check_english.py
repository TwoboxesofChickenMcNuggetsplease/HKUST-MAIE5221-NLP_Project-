"""Check starter text for Han characters, including escaped JSON strings."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections.abc import Iterator, Sequence
from pathlib import Path

HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0003134f]")
IGNORED = {
    ".git", ".codex", ".agents", ".claude", ".local-settings", ".idea", ".macp",
    ".local-upstreams", ".venv", "venv",
    "__pycache__", ".pytest_cache", ".ruff_cache", "build", "dist", "site",
}


def strings(value: object) -> Iterator[str]:
    """Yield decoded JSON keys and values without executing source code."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def find_non_english(root: Path) -> tuple[int, list[str]]:
    """Return text-file count and paths containing untranslated Han text."""
    errors: list[str] = []
    checked = 0
    for directory, children, filenames in os.walk(root, followlinks=False):
        children[:] = [
            name for name in children
            if name not in IGNORED and not name.startswith(".venv")
            and not name.endswith(".egg-info")
        ]
        for name in filenames:
            path = Path(directory) / name
            if path.is_symlink() or path.suffix == ".pyc" or path == root / "CLAUDE.md":
                continue
            raw = path.read_bytes()
            if b"\x00" in raw:
                continue
            try:
                content = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
            checked += 1
            label = path.relative_to(root).as_posix()
            if HAN.search(label) or HAN.search(content):
                errors.append(label)
                continue
            if path.suffix in {".json", ".jsonl", ".ipynb"}:
                documents = content.splitlines() if path.suffix == ".jsonl" else [content]
                for document in documents:
                    try:
                        value = json.loads(document)
                    except json.JSONDecodeError:
                        continue
                    if any(HAN.search(text) for text in strings(value)):
                        errors.append(f"{label} (escaped JSON text)")
                        break
    return checked, errors


def main(argv: Sequence[str] | None = None) -> int:
    """Fail when a retained starter text file still contains Han characters."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    checked, errors = find_non_english(args.root.resolve())
    for error in errors:
        print(error)
    if errors:
        return 1
    print(f"Checked {checked} text files: no Han characters or escaped JSON text.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
