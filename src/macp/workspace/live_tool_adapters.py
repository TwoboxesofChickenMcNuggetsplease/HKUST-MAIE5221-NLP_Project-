"""Optional, explicitly granted 8773 tools; no model-selected network destinations."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import re
import socket
import statistics
import threading
from datetime import UTC, datetime
from html.parser import HTMLParser
from time import monotonic

import httpx

from macp.sandbox.cancel import current_token, is_cancelled
from macp.sandbox.docker import DockerExecutor, SandboxRequest
from macp.sandbox.policy import (
    SandboxLimits,
    SandboxSecurityError,
    validate_relative_path,
)
from macp.tools.result import ToolResult

_MAX_WEB_BYTES = 512 * 1024
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.[A-Za-z0-9]{1,12}")
_PINNED = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,173}@sha256:[a-f0-9]{64}")


def _json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fail(code: str, message: str) -> ToolResult:
    return ToolResult(
        operation_id="adapter", ok=False, error_code=code, safe_summary=message
    )


def analyze_numbers(*, values: list[float | int]) -> str:
    """Descriptive analysis of supplied finite values, never invented source data."""
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Finite values required.")
    return _json(
        {
            "count": len(values),
            "min": min(values),
            "max": max(values),
            "mean": statistics.mean(values),
            "median": statistics.median(values),
            "sum": math.fsum(values),
        }
    )


class RunFiles:
    """An isolated virtual volume. No host paths, overwrites, or ambient inputs."""

    def __init__(self, initial: dict[str, str] | None = None):
        self._lock = threading.Lock()
        self._files: dict[str, str] = {}
        for name, content in (initial or {}).items():
            result = self.write(filename=name, content=content)
            if isinstance(result, ToolResult) and not result.ok:
                raise ValueError("Invalid host file or run volume limit.")

    def snapshot(self) -> dict[str, str]:
        with self._lock:
            return dict(self._files)

    def read(self, *, filename: str, offset: int = 0) -> str | ToolResult:
        with self._lock:
            content = self._files.get(filename)
        if content is None or offset > len(content):
            return _fail("FILE_UNAVAILABLE", "No such approved file or offset.")
        return _json(
            {
                "filename": filename,
                "offset": offset,
                "characters": len(content),
                "sha256": _sha(content),
                "content": content[offset : offset + 600],
                "has_more": offset + 600 < len(content),
            }
        )

    def write(self, *, filename: str, content: str) -> str | ToolResult:
        if not _SAFE_NAME.fullmatch(filename):
            return _fail(
                "INVALID_FILENAME", "Use one simple filename with an extension."
            )
        try:
            validate_relative_path(filename)
        except SandboxSecurityError:
            return _fail("INVALID_FILENAME", "This name is not a safe run file.")
        size = len(content.encode("utf-8"))
        with self._lock:
            if any(name.lower() == filename.lower() for name in self._files):
                return _fail(
                    "FILE_CONFLICT", "Choose a new name; overwrites are disabled."
                )
            if size > 512 * 1024 or len(self._files) >= 16:
                return _fail(
                    "VOLUME_FULL", "The per-file or run volume limit was reached."
                )
            if is_cancelled(current_token()):
                return _fail("CANCELLED", "The file was not written.")
            self._files[filename] = content
        return _json({"filename": filename, "bytes": size, "sha256": _sha(content)})


class _PageText(HTMLParser):
    """Read visible text only. No browser, subresources, scripts, or redirects."""

    def __init__(self):
        super().__init__()
        self.text: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in {"script", "style", "template", "noscript"}:
            self.hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if self.hidden and tag in {"script", "style", "template", "noscript"}:
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.text.append(data)


def _approved_target(source: str) -> httpx.URL:
    """Only explicit, credential-free public HTTPS pages, never query endpoints."""
    if (
        not isinstance(source, str)
        or len(source) > 512
        or not source.isascii()
        or not source.startswith("https://")
        or any(ord(char) <= 32 or ord(char) == 127 for char in source)
        or any(char in source for char in ("?", "#", "@", "\\"))
    ):
        raise ValueError("Provide a plain HTTPS page URL with no query or credentials.")
    try:
        url = httpx.URL(source)
    except httpx.InvalidURL:
        raise ValueError("Malformed page URL.") from None
    if (
        url.port is not None
        or url.userinfo
        or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,63}", url.host)
        or url.host.endswith((".localhost", ".local", ".internal"))
    ):
        raise ValueError("Use an HTTPS public domain on its default port.")
    return url


def _fetch(source: str) -> str:
    url = _approved_target(source)
    # Pin the connect address after checking every DNS answer. Host and TLS
    # verification still use the original DNS name. No proxy or second lookup.
    results = socket.getaddrinfo(url.host, 443, type=socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(row[4][0]) for row in results]
    if not addresses or any(
        not addr.is_global
        or addr.is_multicast
        or addr.is_reserved
        or (
            addr.version == 6
            and (
                addr.is_site_local or addr.ipv4_mapped or addr.sixtofour or addr.teredo
            )
        )
        for addr in addresses
    ):
        raise ValueError("A public endpoint could not be established.")
    address = next((a for a in addresses if a.version == 4), addresses[0])
    deadline = monotonic() + 8
    with (
        httpx.Client(trust_env=False, follow_redirects=False, timeout=4) as client,
        client.stream(
            "GET",
            url.copy_with(host=str(address)),
            headers={
                "Host": url.host,
                "Accept-Encoding": "identity",
                "Accept": "text/html,text/plain",
            },
            extensions={"sni_hostname": url.host},
        ) as response,
    ):
        mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if (
            response.status_code != 200
            or mime not in {"text/html", "text/plain"}
            or response.headers.get("content-encoding", "identity").lower()
            != "identity"
        ):
            raise ValueError("The page was not a direct plain text or HTML response.")
        body = bytearray()
        for chunk in response.iter_raw():
            if (
                len(body) + len(chunk) > _MAX_WEB_BYTES
                or monotonic() > deadline
                or is_cancelled(current_token())
            ):
                raise ValueError("The page exceeded the allowed request budget.")
            body.extend(chunk)
    text = body.decode("utf-8-sig")
    if mime == "text/html":
        parser = _PageText()
        parser.feed(text)
        parser.close()
        text = " ".join(parser.text)
    text = " ".join(text.split())
    if not text:
        raise ValueError("The approved page contained no readable text.")
    return text


class ApprovedPages:
    """Search a run-local cache of user-approved pages; queries never leave the host."""

    def __init__(self, pages: list[str]):
        if type(pages) is not list or len(pages) > 8:
            raise ValueError("Approve at most eight public web pages.")
        approved = tuple(_approved_target(page) for page in pages)
        self.pages = tuple(str(url) for url in approved)
        if len({(url.host, url.raw_path) for url in approved}) != len(approved):
            raise ValueError("Approved pages must be distinct.")
        self._cache: dict[str, tuple[str, str] | None] = {}
        self._lock = threading.Lock()

    def _get(self, url: str) -> tuple[str, str] | None:
        if url not in self.pages or is_cancelled(current_token()):
            return None
        with self._lock:
            if url not in self._cache and not is_cancelled(current_token()):
                # Attempt each approved page once; failed or uncertain requests
                # never trigger an implicit network retry during another search.
                self._cache[url] = None
                try:
                    self._cache[url] = _fetch(url), datetime.now(UTC).isoformat()
                except (httpx.HTTPError, OSError, ValueError):
                    return None
            return self._cache.get(url)

    @staticmethod
    def _source(url: str, text: str, fetched_at: str) -> dict:
        return {
            "url": url,
            "sha256": _sha(text),
            "retrieved_at": fetched_at,
            "status": "retrieved",
        }

    def read(self, *, url: str, offset: int = 0) -> str | ToolResult:
        page = self._get(url)
        if page is None or offset > len(page[0]):
            return _fail(
                "PAGE_UNAVAILABLE", "No approved readable page at this URL and offset."
            )
        text, when = page
        return _json(
            {
                "sources": [self._source(url, text, when)],
                "offset": offset,
                "characters": len(text),
                "excerpt": text[offset : offset + 1400],
                "has_more": offset + 1400 < len(text),
            }
        )

    def search(self, *, query: str) -> str | ToolResult:
        terms = set(query.lower().split())
        if not terms:
            return _fail("INVALID_QUERY", "Search requires at least one term.")
        matches = []
        inspected = 0
        for url in self.pages:
            page = self._get(url)
            if page is None:
                continue
            inspected += 1
            text, when = page
            haystack = text.lower()
            indices = [idx for term in terms if (idx := haystack.find(term)) >= 0]
            if indices:
                start = max(0, min(indices) - 100)
                matches.append(
                    (
                        len(indices),
                        self._source(url, text, when),
                        text[start : start + 300],
                    )
                )
        if not inspected:
            return _fail("PAGE_UNAVAILABLE", "No approved page was readable.")
        best = sorted(matches, key=lambda row: row[0], reverse=True)[:2]
        return _json(
            {
                "scope": "approved pages only",
                "inspected": inspected,
                "unavailable": len(self.pages) - inspected,
                "matches": len(matches),
                "sources": [entry[1] for entry in best],
                "excerpts": [entry[2] for entry in best],
            }
        )


_BROWSER_CHECK = """from pathlib import Path
import json
from playwright.sync_api import sync_playwright
with sync_playwright() as engine:
    with engine.chromium.launch(headless=True) as browser:
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(True))
        page.set_content(Path("candidate.html").read_text(encoding="utf-8"), timeout=5000)
        content = page.locator("body").inner_text(timeout=2000).strip()
        print(json.dumps({"visible_text_length": len(content), "page_errors":len(errors)}))
        if errors or not content:
            raise SystemExit(1)
"""


class Sandbox:
    """Run only in a host-pinned MACP Docker image; never fall back to host code."""

    def __init__(self):
        image = os.environ.get("MACP_WORKBENCH_IMAGE", "")
        self._executor = DockerExecutor(image) if _PINNED.fullmatch(image) else None

    def available(self) -> bool:
        return self._executor is not None and self._executor.availability().usable

    def python(self, *, code: str) -> ToolResult:
        return self._run({"job.py": code.encode("utf-8")})

    def browser(self, *, html: str) -> ToolResult:
        return self._run(
            {
                "job.py": _BROWSER_CHECK.encode("utf-8"),
                "candidate.html": html.encode("utf-8"),
            }
        )

    def _run(self, files: dict[str, bytes]) -> ToolResult:
        if not self.available():
            return _fail("TOOL_UNAVAILABLE", "No approved Docker runtime and image.")
        result = self._executor.run(
            SandboxRequest(
                command=("python", "-I", "/workspace/job.py"),
                files=files,
                limits=SandboxLimits(timeout_seconds=20),
            ),
            cancellation=current_token(),
        )
        if not result.cleanup_ok:
            return _fail(
                "SANDBOX_CLEANUP_FAILED", "Container removal could not be confirmed."
            )
        if not result.ok or result.exit_code != 0:
            return _fail(
                "SANDBOX_FAILED", "Isolated execution failed; no test pass observed."
            )
        return ToolResult(
            operation_id="adapter",
            ok=True,
            stdout=result.stdout,
            exit_code=0,
            safe_summary="Isolated execution exited successfully with no output.",
        )
