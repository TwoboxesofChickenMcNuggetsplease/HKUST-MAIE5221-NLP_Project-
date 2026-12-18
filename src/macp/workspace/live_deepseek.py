"""Single-attempt DeepSeek Search adapter for explicitly authorized roles."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import quote, unquote, urlsplit

import httpx
from pydantic import SecretStr

from macp.sandbox.cancel import current_token, is_cancelled
from macp.tools.result import MAX_STREAM_CHARS, ToolResult
from macp.workspace.live_tool_adapters import _approved_target, _fail, _json, _sha

_SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
_RESULTS = 3
_MAX_BYTES = 1024 * 1024

# A citation identifies content supplied by Search. It is never a fetch grant.
_PUBLIC_PARAMETER = re.compile(
    r"(?:(?:id|p|page|(?:article|news|story|doc)[_-]?id)=[0-9]{1,20}"
    r"|lang=[a-z]{2,3}(?:-[a-z]{2,8}){0,2})",
    re.ASCII | re.IGNORECASE,
)
_TRACKING = re.compile(
    r"(?:utm_(?:source|medium|campaign|term|content|id)|gclid|fbclid)=",
    re.ASCII | re.IGNORECASE,
)


class _RejectedURL(ValueError):
    """Only a fixed reason code may enter receipts, never the discarded link."""


def search_result_url(raw: object) -> str:
    """Normalize a passive source reference without changing the selected page."""
    if not isinstance(raw, str) or not raw.isprintable() or "\\" in raw:
        raise _RejectedURL("malformed")
    if len(raw) > 2048:
        raise _RejectedURL("too_long")
    if not raw.lower().startswith("https://"):
        raise _RejectedURL("not_https")
    try:
        parts = urlsplit(raw)
        # Reuse the domain, port and userinfo policy, not the fetcher's path policy.
        _approved_target("https://" + parts.netloc)
    except ValueError:
        raise _RejectedURL("authority") from None
    path = unquote(parts.path)
    if (
        not path.isascii()
        or not path.isprintable()
        or any(c in path for c in "@\\?#")
        or re.search(r"%(?![0-9a-fA-F]{2})", parts.path)
    ):
        raise _RejectedURL("path")
    encoded = quote(parts.path, safe="/%:;=,+!$&()*-._~")
    # Discard in-page anchors, but do not collapse hash routes into the home page.
    if parts.fragment and not re.fullmatch(r"[\w.:-]{1,128}", unquote(parts.fragment)):
        raise _RejectedURL("fragment")
    keep = []
    if parts.query:
        for pair in parts.query.split("&"):
            if _TRACKING.match(pair):
                continue
            if not _PUBLIC_PARAMETER.fullmatch(pair):
                raise _RejectedURL("query")
            keep.append(pair)
    url = parts._replace(path=encoded, query="&".join(keep), fragment="").geturl()
    if len(url) > 512:
        raise _RejectedURL("too_long")
    return url


def _field(row: dict, name: str) -> str:
    value = row.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TypeError("Malformed search result.")
    return " ".join(value.split())


def _results(body: bytearray) -> str:
    """Keep bounded public excerpts. A provider summary never proves a page read."""
    data = json.loads(body)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise TypeError("Missing search results.")
    rows = data["results"]
    if len(rows) > _RESULTS:
        raise ValueError("Unexpected result count.")
    # Reserve space before adding excerpts. With at most three matches every
    # counter stays one digit; no rejected URL, title or text is retained.
    dropped = {
        "missing_url": 0,
        "unsafe_url": 0,
        "empty_text": 0,
        "duplicate_url": 0,
        "over_budget": 0,
    }
    accepted = []
    reasons = Counter()
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError("Invalid result.")
        raw = row.get("url")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            dropped["missing_url"] += 1
            continue
        try:
            accepted.append((search_result_url(raw), row))
        except _RejectedURL as exc:
            dropped["unsafe_url"] += 1
            reasons[str(exc)] += 1
    # Account for every rejection before budgeting excerpts, including late rows.
    result = {
        "scope": "DeepSeek public search",
        "matches": len(rows),
        "usable": 0,
        "dropped": dropped,
        "sources": [],
        "excerpts": [],
    }
    received = datetime.now(UTC).isoformat()
    if reasons:
        result["unsafe_url_reasons"] = dict(reasons)
    for url, row in accepted:
        content = _field(row, "content")
        text = content or _field(row, "summary") or _field(row, "snippet")
        if not text:
            dropped["empty_text"] += 1
            continue
        # Preserve provider order, but let page text replace an earlier snippet.
        # Stage both lists together so an oversized upgrade leaves the pair intact.
        sources = result["sources"].copy()
        excerpts = result["excerpts"].copy()
        index = next((i for i, item in enumerate(sources) if item["url"] == url), None)
        if index is not None and (
            not content or sources[index]["status"] == "retrieved"
        ):
            dropped["duplicate_url"] += 1
            continue
        source = {
            "url": url,
            "title": _field(row, "title")[:120],
            "status": "retrieved" if content else "snippet",
            "retrieved_at": received,
            "sha256": _sha(text),
        }
        if index is None:
            sources.append(source)
            excerpts.append(text[:750])
        else:
            sources[index] = source
            excerpts[index] = text[:750]
        # Keep valid JSON even when a URL is long or text needs escaping.
        candidate = {**result, "sources": sources, "excerpts": excerpts}
        if len(_json(candidate)) > MAX_STREAM_CHARS:
            dropped["over_budget"] += 1
            continue
        if index is not None:
            dropped["duplicate_url"] += 1
        result = candidate
    # Usable results include snippets. Only a retrieved source has page text.
    result["usable"] = len(result["sources"])
    return _json(result)


class DeepSeekSearch:
    """No completion messages, model parameters or caller-selected destinations."""

    def __init__(self, key: SecretStr, transport: httpx.MockTransport | None):
        self._key = key
        self._transport = transport

    def __call__(self, *, query: str) -> str | ToolResult:
        if not query.strip() or len(query) > 256 or not query.isprintable():
            return _fail("INVALID_QUERY", "Use a short, public, single-line query.")
        if is_cancelled(current_token()):
            return _fail("CANCELLED", "Search was cancelled before sending.")
        return asyncio.run(self._search(query))

    async def _search(self, query: str) -> str | ToolResult:
        try:
            async with (
                asyncio.timeout(15),
                httpx.AsyncClient(
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                    timeout=httpx.Timeout(12, connect=5),
                ) as client,
                client.stream(
                    "POST",
                    _SEARCH_URL,
                    headers={
                        "Authorization": f"Bearer {self._key.get_secret_value()}",
                        "Accept-Encoding": "identity",
                        "Accept": "application/json",
                    },
                    json={"query": query, "count": _RESULTS, "need_content": True},
                ) as response,
            ):
                if response.status_code != 200:
                    return _fail(
                        "SEARCH_HTTP_ERROR",
                        f"DeepSeek Search returned HTTP {response.status_code}. No retry.",
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if is_cancelled(current_token()):
                        return _fail("CANCELLED", "The search was interrupted.")
                    if len(body) + len(chunk) > _MAX_BYTES:
                        return _fail(
                            "SEARCH_TOO_LARGE", "Search exceeded the response limit."
                        )
                    body.extend(chunk)
            return _results(body)
        except (TimeoutError, httpx.HTTPError):
            return _fail(
                "SEARCH_UNAVAILABLE", "No confirmed search response. No retry."
            )
        except (ValueError, TypeError, RecursionError):
            return _fail(
                "SEARCH_INVALID_RESPONSE", "Invalid search response. No retry."
            )
