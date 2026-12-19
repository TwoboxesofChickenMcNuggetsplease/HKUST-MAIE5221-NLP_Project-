"""Load local course role prompts and initialize the selected live mode."""

from __future__ import annotations

import os
import re
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from macp.workspace.midtest_b_adapter import DEFAULT_OUTPUT_TOKENS
from macp.workspace.midtest_b_bridge import (
    ConfigurableLiveBGroupAdapter,
    LiveBGroupAdapter,
)
from macp.workspace.midtest_course_specs import SCENARIOS


def _scenario_prompts(archive: Path, scenario_number: int) -> dict[str, str]:
    scenario = SCENARIOS[scenario_number]
    role_document = re.compile(
        rf"scenario_{scenario_number}_{re.escape(scenario.topic)}(?: \d+)?/01_role_initialization\.md"
    )
    try:
        with ZipFile(archive) as package:
            entries = [item for item in package.infolist() if role_document.fullmatch(item.filename)]
            if len(entries) != 1 or entries[0].file_size > 65536:
                raise ValueError(f"Expected one {scenario.name} role initialization document in the course archive.")
            with package.open(entries[0]) as stream:
                source = stream.read(65537)
        if len(source) > 65536:
            raise ValueError(f"The {scenario.name} role document exceeds the size limit.")
        document = source.decode("utf-8-sig").replace("\r\n", "\n")
    except (OSError, BadZipFile, RuntimeError, UnicodeError) as exc:
        raise ValueError(f"Cannot read the {scenario.name} role document from the course archive.") from exc

    prompts = {}
    for role, text in re.findall(
        r"^## [^\n]*\(([a-z_]+)\)[ \t]*\n\s*\x60{3}text[ \t]*\n(.*?)\n\x60{3}[ \t]*$",
        document, re.MULTILINE | re.DOTALL,
    ):
        if role in prompts or not text.strip():
            raise ValueError("Each role must have exactly one nonempty prompt.")
        prompts[role] = text
    if set(prompts) != set(scenario.roles):
        raise ValueError(f"The {scenario.name} role document must define exactly: {', '.join(scenario.roles)}.")
    return {role: prompts[role] for role in scenario.roles}


def _windows_key() -> str | None:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    # The leading fields of CREDENTIALW through CredentialBlob are all that we read.
    class Credential(ctypes.Structure):
        _fields_ = [
            ("flags", wintypes.DWORD), ("kind", wintypes.DWORD),
            ("target", wintypes.LPWSTR), ("comment", wintypes.LPWSTR),
            ("modified", wintypes.FILETIME), ("size", wintypes.DWORD),
            ("blob", ctypes.c_void_p),
        ]

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    result = ctypes.POINTER(Credential)()
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(type(result))]
    api.CredReadW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    if not api.CredReadW("MACP/MidTest/HKGAI", 1, 0, ctypes.byref(result)):
        if ctypes.get_last_error() in (1168, 1312):  # No entry or no user logon session.
            return None
        raise ValueError("Cannot open the HKGAI entry in Windows Credential Manager.")
    try:
        record = result.contents
        return ctypes.string_at(record.blob, record.size).decode("utf-16-le")
    except UnicodeError:
        raise ValueError("The HKGAI credential must be a text password.") from None
    finally:
        api.CredFree(result)


def live_adapter(archive: Path, limit: int | None, *, scenario_number: int = 1) -> LiveBGroupAdapter:
    key = os.environ.get("HKGAI_API_KEY") or _windows_key()
    if not key:
        raise ValueError("Set HKGAI_API_KEY or save MACP/MidTest/HKGAI in Windows Credential Manager.")
    return LiveBGroupAdapter(
        _scenario_prompts(archive, scenario_number), key, DEFAULT_OUTPUT_TOKENS if limit is None else limit,
    )


def configurable_adapter(
    archive: Path, limit: int | None, *, scenario_number: int = 1,
) -> ConfigurableLiveBGroupAdapter:
    """Start with local role prompts and no credential; the owner configures it via the API."""
    return ConfigurableLiveBGroupAdapter(
        _scenario_prompts(archive, scenario_number), DEFAULT_OUTPUT_TOKENS if limit is None else limit,
    )
