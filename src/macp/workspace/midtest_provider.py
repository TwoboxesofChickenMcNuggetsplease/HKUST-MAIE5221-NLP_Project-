"""Validate process-local Chat Completions settings at the host's config boundary."""

from __future__ import annotations

import re
from typing import Annotated
from urllib.parse import unquote

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from macp.workspace.midtest_b_adapter import COURSE_BASE_URL, MAX_OUTPUT_TOKENS
from macp.workspace.midtest_b_receipt import ModelID

OutputTokens = Annotated[int, Field(ge=1, le=MAX_OUTPUT_TOKENS)]
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DNS_NAME = re.compile(rf"(?:{_LABEL}\.)+[a-z](?:[a-z0-9-]{{0,61}}[a-z0-9])?", re.ASCII)
_LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home.arpa")
_COMPLETIONS_PATH = b"/chat/completions"
_HKGAI_BASE = httpx.URL(COURSE_BASE_URL)
_BASE_PATHS = {
    _HKGAI_BASE.host: frozenset({_HKGAI_BASE.raw_path}),
    "api.deepseek.com": frozenset({b"", b"/v1"}),
}


class ProviderOriginDenied(ValueError):
    """The HTTPS origin is outside the course harness provider policy."""


class ProviderConfig(BaseModel):
    """Write-only key; an update always replaces all settings and the credential."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    base_url: Annotated[str, Field(min_length=1, max_length=2048, repr=False)]
    model: ModelID
    api_key: Annotated[SecretStr, Field(repr=False)]
    max_output_tokens: OutputTokens | None = None

    @field_validator("api_key")
    @classmethod
    def _bearer_key(cls, value: SecretStr) -> SecretStr:
        key = value.get_secret_value()
        if not 1 <= len(key) <= 4096 or any(not 33 <= ord(char) <= 126 for char in key):
            raise ValueError("Expected a printable, nonblank Bearer credential.")
        return value


def _https_url(raw: str) -> httpx.URL:
    if not 1 <= len(raw) <= 2048 or not raw.lower().startswith("https://") or any(
        not 33 <= ord(char) <= 126 or char in "\\?#" for char in raw
    ):
        raise ValueError("Expected an HTTPS URL without query or fragment.")
    try:
        url = httpx.URL(raw)
        host = url.host
        if (
            url.scheme != "https"
            or url.userinfo
            or "@" in raw.split("/", 3)[2]
            or not _DNS_NAME.fullmatch(host)
            or len(host) > 253
            or host.endswith(_LOCAL_SUFFIXES)
            or (url.port is not None and not 1 <= url.port <= 65535)
        ):
            raise ValueError("Expected a DNS hostname without credentials.")
    except (httpx.InvalidURL, ValueError):
        raise ValueError("Invalid HTTPS provider URL.") from None
    return url


def provider_endpoint(config: ProviderConfig) -> tuple[str, httpx.URL]:
    url = _https_url(config.base_url)
    allowed_paths = _BASE_PATHS.get(url.host)
    if allowed_paths is None or url.port not in (None, 443):
        raise ProviderOriginDenied("Only official HKGAI and DeepSeek HTTPS origins are allowed.")
    path = url.raw_path.rstrip(b"/").removesuffix(_COMPLETIONS_PATH)
    if path not in allowed_paths:
        raise ValueError("Expected the selected provider's supported Chat Completions path.")
    base_url = str(url.copy_with(raw_path=path or b"/")).rstrip("/")
    key = config.api_key.get_secret_value()
    if key == config.model or key in url.path.split("/") or (
        len(key) >= 8 and (key in config.model or key in unquote(base_url))
    ):
        raise ValueError("The provider credential belongs only in the API key field.")
    return base_url, url.copy_with(raw_path=path + _COMPLETIONS_PATH)
