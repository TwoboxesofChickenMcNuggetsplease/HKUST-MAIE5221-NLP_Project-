"""Offline checks for explicit, provider-bound search and retrieval evidence."""

import hashlib
import json

import httpx
import pytest

from macp.tools.result import MAX_STREAM_CHARS
from macp.workspace.live_generic_hkgai import (
    HKCHAT_BASE_URL,
    GenericConfig,
    GenericProvider,
)
from macp.workspace.live_quality import check_claims, inspect_artifact
from macp.workspace.live_tools import workbench_tools
from macp.workspace.midtest_provider import ProviderConfig

pytestmark = pytest.mark.usefixtures("week02_no_network")

BASE = "https://api.deepseek.com"
SECRET = "synthetic-only-search-credential"
CONFIG = {"base_url": BASE, "api_key": SECRET, "model": "mock-model"}
RUN = "a" * 32
TOOL = "deepseek.search"
GRANTS = {"research": [TOOL]}
URL = "https://example.org/docs"
PAGE = {"url": URL, "title": "Page", "snippet": "summary only", "summary": "short"}


def _registry(handler, base=BASE):
    provider = GenericProvider(
        httpx.MockTransport(handler),
        config=GenericConfig(**{**CONFIG, "base_url": base, "reasoning_effort": "max"}),
    )
    assert callable(provider.deepseek_search)
    return workbench_tools(
        RUN,
        GRANTS,
        deepseek_search=provider.deepseek_search,
        contains_credential=provider.contains_credential,
    )


def _search(registry):
    return registry.dispatch(
        "research", TOOL, {"query": "test"}, stage_id="step"
    ).as_evidence()


@pytest.mark.parametrize("base", [BASE, BASE + "/v1", BASE + "/v1/chat/completions"])
def test_search_sends_only_query_and_fixed_options_and_records_page(base):
    sent = []

    def handle(request):
        sent.append(request)
        return httpx.Response(200, json={"results": [{**PAGE, "content": "page text"}]})

    registry = _registry(handle, base)
    row = _search(registry)
    assert len(sent) == 1
    request = sent[0]
    assert request.method == "POST" and str(request.url) == BASE + "/v1/tools/search"
    assert request.headers["authorization"] == "Bearer " + SECRET
    assert json.loads(request.content) == {
        "query": "test",
        "count": 3,
        "need_content": True,
    }
    assert row["ok"] and "page text" in row["output"]
    assert row["evidence_scope"] == "deepseek_public_search"
    assert row["role"] == "research" and row["stage_id"] == "step"
    assert row["run_id"] == RUN and row["tool_name"] == TOOL
    (source,) = row["external_sources"]
    assert source["url"] == URL and source["status"] == "retrieved"
    assert source["retrieved_at"]
    assert source["sha256"] == hashlib.sha256(b"page text").hexdigest()
    (audit,) = registry.audit_events()
    assert audit["operation_id"] == row["operation_id"]
    assert SECRET not in json.dumps([row, audit])
    (citation,) = inspect_artifact("report.md", URL, [row])["citations"]
    assert citation["status"] == "retrieved"
    assert citation["operation_ids"] == [row["operation_id"]]
    check_claims(f"We searched the web. We read {URL}.", [row])
    with pytest.raises(ValueError):
        check_claims("We searched the entire internet.", [row])
    with pytest.raises(ValueError):
        check_claims("I visited https://example.org/unseen.", [row])
    with pytest.raises(ValueError):
        check_claims("All claims have been verified against original sources.", [row])


@pytest.mark.parametrize(
    "config",
    [
        None,
        ProviderConfig(**CONFIG),
        GenericConfig(**{**CONFIG, "base_url": HKCHAT_BASE_URL}),
    ],
)
def test_search_requires_generic_deepseek_gateway_and_an_explicit_handler(config):
    provider = GenericProvider(
        httpx.MockTransport(lambda _: pytest.fail("Unexpected dispatch.")),
        config=config,
    )
    assert provider.deepseek_search is None
    with pytest.raises(ValueError):
        workbench_tools(RUN, GRANTS, deepseek_search=provider.deepseek_search)
    with pytest.raises(ValueError):
        workbench_tools(RUN, GRANTS)


def test_search_refuses_ungranted_roles_secret_queries_and_overrides_before_send():
    registry = _registry(lambda _: pytest.fail("Unexpected dispatch."))
    assert not registry.schemas_for("other")
    assert registry.schemas_for("research")[0]["function"]["name"] == TOOL
    attempts = [
        ("other", {"query": "test"}),
        ("research", {"query": SECRET}),
        ("research", {"query": "test", "url": "https://elsewhere.invalid"}),
        ("research", {"query": "test", "count": 100}),
        ("research", {"query": "test", "need_content": False}),
        ("research", {"query": ["test"]}),
        ("research", {"query": ""}),
        ("research", {"query": "  "}),
        ("research", {"query": "test\nsecond line"}),
        ("research", {"query": "x" * 257}),
    ]
    for role, args in attempts:
        result = registry.dispatch(role, TOOL, args, stage_id="step").as_evidence()
        assert not result["ok"] and not result["external_sources"]
        assert SECRET not in json.dumps(result)
    events = registry.audit_events()
    assert len(events) == len(attempts)
    assert events[0]["error_code"] == "UNAUTHORIZED"
    assert events[1]["error_code"] == "CREDENTIAL_IN_INPUT"
    assert not events[1]["input_sha256"] and SECRET not in json.dumps(events)


def test_search_capability_alone_is_not_a_grant():
    provider = GenericProvider(
        httpx.MockTransport(lambda _: pytest.fail("Unexpected dispatch.")),
        config=GenericConfig(**CONFIG),
    )
    registry = workbench_tools(RUN, {}, deepseek_search=provider.deepseek_search)
    assert not registry.schemas_for("research")
    assert not _search(registry)["ok"]


@pytest.mark.parametrize(
    "results",
    [[], [PAGE], [{**PAGE, "content": " \n", "status": "retrieved"}]],
    ids=["empty", "summary-only", "spoofed-status"],
)
def test_search_without_content_cannot_support_a_page_visit(results):
    sent = []

    def handle(request):
        sent.append(request.url)
        return httpx.Response(200, json={"results": results})

    row = _search(_registry(handle))
    assert len(sent) == 1
    assert row["ok"] and row["verification"] == "observed"
    output = json.loads(row["output"])
    assert output["matches"] == output["usable"] == len(results)
    assert not any(output["dropped"].values())
    check_claims("We searched the web.", [row])
    if results:
        (source,) = row["external_sources"]
        assert source["status"] == "snippet"
    else:
        assert not row["external_sources"]
    for claim in (f"I visited {URL}.", f"We read {URL}.", "We read the page."):
        with pytest.raises(ValueError):
            check_claims(claim, [row])
    (citation,) = inspect_artifact("report.md", URL, [row])["citations"]
    assert citation == {"url": URL, "status": "unverified", "operation_ids": []}


def test_mixed_results_do_not_upgrade_a_snippet_to_page_evidence():
    other = "https://example.org/other"
    results = [{**PAGE, "content": "page text"}, {**PAGE, "url": other}]
    registry = _registry(lambda _: httpx.Response(200, json={"results": results}))
    row = _search(registry)
    report = inspect_artifact("links.md", URL + "\n" + other, [row])
    first, second = report["citations"]
    assert first["operation_ids"] == [row["operation_id"]]
    assert second == {"url": other, "status": "unverified", "operation_ids": []}
    with pytest.raises(ValueError):
        check_claims(f"I visited {other}.", [row])


def test_search_skips_unsafe_and_duplicate_urls_without_visiting_them():
    sent = []
    rows = [
        {**PAGE, "content": "first"},
        {**PAGE, "content": "duplicate body"},
        {**PAGE, "url": "https://example.org/page?private=1", "content": "excluded"},
    ]

    def handle(request):
        sent.append(str(request.url))
        return httpx.Response(200, json={"results": rows})

    row = _search(_registry(handle))
    assert sent == [BASE + "/v1/tools/search"]
    (source,) = row["external_sources"]
    assert source["url"] == URL and "first" in row["output"]
    output = json.loads(row["output"])
    assert output["matches"] == 3 and output["usable"] == 1
    assert output["dropped"]["duplicate_url"] == output["dropped"]["unsafe_url"] == 1
    assert sum(output["dropped"].values()) == 2
    assert all(
        word not in row["output"] for word in ("duplicate body", "private", "excluded")
    )


def test_search_keeps_public_selectors_and_merges_only_the_same_page():
    path = URL + "/news"
    rows = [
        {**PAGE, "url": path + "?id=12&utm_source=discarded#text"},
        {"url": path + "?id=13", "content": "Second article."},
        {"url": path + "?id=12#section-2", "content": "First article."},
    ]
    sent = []

    def handle(request):
        sent.append(str(request.url))
        return httpx.Response(200, json={"results": rows})

    record = _search(_registry(handle))
    assert sent == [BASE + "/v1/tools/search"]
    output = json.loads(record["output"])
    assert output["usable"] == 2 and output["dropped"]["duplicate_url"] == 1
    assert output["excerpts"] == ["First article.", "Second article."]
    assert "discarded" not in record["output"] and "#" not in record["output"]
    first, second = (path + "?id=" + n for n in ("12", "13"))
    assert [s["url"] for s in record["external_sources"]] == [first, second]
    check_claims(f"We read {path}?id=12#text.", [record])
    for other in (path, path + "?id=14", first + "&token=private"):
        with pytest.raises(ValueError, match="URL"):
            check_claims(f"We read {other}.", [record])
    report = inspect_artifact(
        "report.md", f"{first}\n{second}\n{first}&token=private", [record]
    )
    assert [c["url"] for c in report["citations"]] == [first, second, path]
    assert [c["status"] for c in report["citations"]] == [
        "retrieved",
        "retrieved",
        "unverified",
    ]
    # A retained reference is not an authorization for a direct HTTP request.
    with pytest.raises(ValueError):
        workbench_tools(RUN, {"research": ["web.read"]}, web_sources=[first])


@pytest.mark.parametrize(
    "url,reason",
    [
        ("http://example.org/page", "not_https"),
        ("https://user:password@example.org/", "authority"),
        ("https://127.0.0.1/page", "authority"),
        ("https://host.internal/page", "authority"),
        ("https://example.org:8080/page", "authority"),
        (URL + "?id=5&access_token=private", "query"),
        (URL + "?id=5%26token%3Dprivate", "query"),
        (URL + "?redirect=https://other.invalid/", "query"),
        (URL + "#access_token=private", "fragment"),
        (URL + "#/other", "fragment"),
        (URL + "/caf\xe9", "path"),
        (URL + "/caf%C3%A9", "path"),
        (URL + "/%0Ahidden", "path"),
        (URL + "/%xx", "path"),
        (URL + "/" + "p" * 512, "too_long"),
        (URL + "\n", "malformed"),
    ],
)
def test_search_rejection_reasons_never_echo_the_rejected_row(url, reason):
    rows = [{"url": url, "title": "discarded", "content": "confidential"}] * 3
    record = _search(_registry(lambda _: httpx.Response(200, json={"results": rows})))
    output = json.loads(record["output"])
    assert output["dropped"]["unsafe_url"] == 3
    assert output["unsafe_url_reasons"] == {reason: 3}
    assert not record["external_sources"] and not output["usable"]
    assert not any(
        t in record["output"] for t in ("://", "discarded", "confidential", "private")
    )


@pytest.mark.parametrize("page_first", [False, True])
def test_duplicate_url_prefers_page_evidence_and_keeps_source_order(page_first):
    page = {**PAGE, "content": "page text", "title": "Full page"}
    other = {"url": URL + "/other", "snippet": "other text"}
    results = [page, other, PAGE] if page_first else [PAGE, other, page]
    row = _search(_registry(lambda _: httpx.Response(200, json={"results": results})))
    output = json.loads(row["output"])
    assert output["matches"] == 3 and output["usable"] == 2
    assert output["dropped"]["duplicate_url"] == sum(output["dropped"].values()) == 1
    assert output["excerpts"] == ["page text", "other text"]
    first, second = row["external_sources"]
    assert first["url"] == URL and first["title"] == "Full page"
    assert first["status"] == "retrieved"
    assert first["sha256"] == hashlib.sha256(b"page text").hexdigest()
    assert second["url"] == other["url"] and second["status"] == "snippet"
    check_claims(f"We read {URL}.", [row])


def test_oversize_duplicate_page_preserves_the_unverified_snippet():
    results = [PAGE, {**PAGE, "content": "\x01" * 750, "title": "Too large"}]
    row = _search(_registry(lambda _: httpx.Response(200, json={"results": results})))
    assert row["ok"] and len(row["output"]) <= MAX_STREAM_CHARS
    output = json.loads(row["output"])
    assert output["matches"] == 2 and output["usable"] == 1
    assert output["dropped"]["over_budget"] == sum(output["dropped"].values()) == 1
    assert output["excerpts"] == ["short"]
    (source,) = row["external_sources"]
    assert source["status"] == "snippet" and source["title"] == "Page"
    assert source["sha256"] == hashlib.sha256(b"short").hexdigest()
    with pytest.raises(ValueError):
        check_claims(f"We read {URL}.", [row])


def test_null_fields_follow_the_same_fallbacks_as_absent_fields():
    results = [
        {**PAGE, "content": None, "summary": None},
        {"url": URL + "/page", "content": "page text", "title": None},
        {"url": URL + "/empty", "snippet": None},
    ]
    row = _search(_registry(lambda _: httpx.Response(200, json={"results": results})))
    assert row["ok"]
    output = json.loads(row["output"])
    assert output["matches"] == 3 and output["usable"] == 2
    assert output["dropped"]["empty_text"] == sum(output["dropped"].values()) == 1
    assert output["excerpts"] == ["summary only", "page text"]
    first, second = output["sources"]
    assert first["status"] == "snippet"
    assert second["status"] == "retrieved" and second["title"] == ""


@pytest.mark.parametrize("value", [False, 0, [], {}])
def test_null_handling_does_not_coerce_other_non_string_values(value):
    results = [{**PAGE, "content": value}]
    row = _search(_registry(lambda _: httpx.Response(200, json={"results": results})))
    assert not row["ok"] and row["error_code"] == "SEARCH_INVALID_RESPONSE"
    assert not row["external_sources"]


def test_all_search_matches_filtered_exposes_only_counts_not_page_evidence():
    results = [
        {"title": "discarded title", "content": "discarded content"},
        {"url": URL + "?discarded=1", "snippet": "discarded snippet"},
        {"url": URL, "content": " \n", "summary": "", "title": "discarded title"},
    ]
    registry = _registry(lambda _: httpx.Response(200, json={"results": results}))
    row = _search(registry)
    output = json.loads(row["output"])
    assert row["ok"] and row["verification"] == "observed"
    assert output["matches"] == 3 and output["usable"] == 0
    assert output["sources"] == output["excerpts"] == row["external_sources"] == []
    assert output["dropped"] == {
        "missing_url": 1,
        "unsafe_url": 1,
        "empty_text": 1,
        "duplicate_url": 0,
        "over_budget": 0,
    }
    saved = json.dumps([row, registry.audit_events()])
    assert URL not in saved and "discarded" not in saved
    check_claims("We searched the web.", [row])
    with pytest.raises(ValueError):
        check_claims(f"We read {URL}.", [row])


def test_escaped_oversize_result_keeps_counts_and_remaining_excerpts_in_bounds():
    results = [
        {**PAGE, "content": "first"},
        {"url": URL + "/oversize", "content": "discarded" + "\x01" * 750},
        {"url": URL + "/last", "snippet": "last"},
    ]
    row = _search(_registry(lambda _: httpx.Response(200, json={"results": results})))
    assert row["ok"] and len(row["output"]) <= MAX_STREAM_CHARS
    assert "oversize" not in row["output"] and "discarded" not in row["output"]
    output = json.loads(row["output"])
    assert output["matches"] == 3 and output["usable"] == 2
    assert output["dropped"]["over_budget"] == sum(output["dropped"].values()) == 1
    assert output["excerpts"] == ["first", "last"]
    assert [s["status"] for s in row["external_sources"]] == ["retrieved", "snippet"]


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.ReadTimeout(SECRET),
        httpx.ConnectError(SECRET),
        httpx.Response(307, headers={"Location": "https://other.invalid/search"}),
        httpx.Response(401, json={"error": SECRET}),
        httpx.Response(429, json={"error": SECRET}),
        httpx.Response(503, json={"error": SECRET}),
        httpx.Response(200, text="invalid-json " + SECRET),
        httpx.Response(200, json={"results": {"not": "a list"}}),
        httpx.Response(200, json={"results": [PAGE] * 4}),
        httpx.Response(200, json={"results": [{**PAGE, "content": SECRET}]}),
    ],
    ids=[
        "read-timeout",
        "connect-failure",
        "redirect",
        "unauthorized",
        "rate-limit",
        "unavailable",
        "invalid-json",
        "invalid-shape",
        "excess-results",
        "secret-echo",
    ],
)
def test_search_failure_never_replays_follows_redirect_or_leaks_details(outcome):
    sent = []

    def handle(request):
        sent.append(str(request.url))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    registry = _registry(handle)
    row = _search(registry)
    assert sent == [BASE + "/v1/tools/search"]
    assert not row["ok"] and row["error_code"]
    assert row["verification"] == "not_verified" and not row["external_sources"]
    assert SECRET not in json.dumps([row, registry.audit_events()])
    with pytest.raises(ValueError):
        check_claims("We searched the web.", [row])
