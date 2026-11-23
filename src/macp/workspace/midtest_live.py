"""Load the operator's software scenario prompts and HKGAI credential at startup."""

from __future__ import annotations

import os
import re
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from macp.workspace.midtest_b_adapter import DEFAULT_OUTPUT_TOKENS
from macp.workspace.midtest_b_bridge import LiveBGroupAdapter
from macp.workspace.midtest_contract import ROLES


def _software_prompts(archive: Path) -> dict[str, str]:
    try:
        with ZipFile(archive) as package:
            entries = [item for item in package.infolist() if re.fullmatch(
                r"scenario_1_software_engineering(?: \d+)?/01_role_initialization\.md", item.filename
            )]
            if len(entries) != 1 or entries[0].file_size > 65536:
                raise ValueError("Expected one software role initialization document in the course archive.")
            with package.open(entries[0]) as stream:
                source = stream.read(65537)
        if len(source) > 65536:
            raise ValueError("The software role document exceeds the size limit.")
        document = source.decode("utf-8-sig").replace("\r\n", "\n")
    except (OSError, BadZipFile, RuntimeError, UnicodeError) as exc:
        raise ValueError("Cannot read the software role document from the course archive.") from exc

    prompts = {}
    for role, text in re.findall(
        r"^## [^\n]*\((lead|dev|qa|release)\)[ \t]*\n\s*\x60{3}text[ \t]*\n(.*?)\n\x60{3}[ \t]*$",
        document, re.MULTILINE | re.DOTALL,
    ):
        if role in prompts or not text.strip():
            raise ValueError("Each software role must have exactly one nonempty prompt.")
        prompts[role] = text
    if set(prompts) != set(ROLES):
        raise ValueError("The course archive must define lead, dev, qa and release.")
    return prompts


def live_adapter(archive: Path, key_file: Path | None, limit: int | None) -> LiveBGroupAdapter:
    if key_file is None:
        key = os.environ.get("HKGAI_API_KEY", "")
    else:
        try:
            with key_file.open("rb") as stream:
                raw = stream.read(8257)
            if len(raw) > 8256:
                raise ValueError("Expected one API key in the key file.")
            encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            key = raw.decode(encoding).strip()
        except (OSError, UnicodeError) as exc:
            raise ValueError("Cannot read the local HKGAI key file.") from exc
    if not key:
        raise ValueError("Set HKGAI_API_KEY or supply --key-file.")
    return LiveBGroupAdapter(_software_prompts(archive), key, DEFAULT_OUTPUT_TOKENS if limit is None else limit)
