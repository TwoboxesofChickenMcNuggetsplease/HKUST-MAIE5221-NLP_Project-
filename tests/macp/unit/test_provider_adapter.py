"""Exercise the real pinned BaseLLM contract with fixed, offline responses."""


import pytest

from evoagentx.models.base_model import BaseLLM, LLMOutputParser
from macp.adapters.fake import FakeProvider

pytestmark = pytest.mark.usefixtures("deny_network")


def test_sync_generate_preserves_the_inherited_parser_contract():
    provider = FakeProvider(["alpha", "beta"])
    assert isinstance(provider, BaseLLM)
    assert type(provider).generate is BaseLLM.generate
    assert type(provider).async_generate is BaseLLM.async_generate
    output = provider.generate(prompt="First prompt", system_message="Policy", parse_mode="str")
    assert isinstance(output, LLMOutputParser)
    assert output.content == "alpha"
    assert provider.request_count == 1
    assert provider.requests == [[
        {"role": "system", "content": "Policy"},
        {"role": "user", "content": "First prompt"},
    ]]
    assert provider.generate(prompt="Second prompt", parse_mode="str").content == "beta"
    assert provider.request_count == 2
    assert provider.supports_native_tool_calling() is False


@pytest.mark.asyncio
async def test_async_and_batch_requests_are_counted_individually():
    provider = FakeProvider(["one", "two", "three"])
    assert (await provider.async_generate(prompt="First", parse_mode="str")).content == "one"
    batch = await provider.async_generate(prompt=["Second", "Third"], parse_mode="str")
    assert [item.content for item in batch] == ["two", "three"]
    assert provider.request_count == 3


def test_sync_batch_and_message_snapshots_are_independent():
    provider = FakeProvider(["one", "two"])
    messages = [[{"role": "user", "content": "first"}], [{"role": "user", "content": "second"}]]
    assert provider.batch_generate(messages) == ["one", "two"]
    messages[0][0]["content"] = "changed"
    snapshot = provider.requests
    snapshot[0][0]["content"] = "also changed"
    assert provider.requests[0][0]["content"] == "first"


@pytest.mark.parametrize("response", [RuntimeError("planned failure"), TimeoutError()])
@pytest.mark.asyncio
async def test_failed_provider_attempt_is_not_retried(response):
    provider = FakeProvider([response, "must not be consumed"])
    with pytest.raises(type(response)):
        await provider.async_generate(prompt="Try once", parse_mode="str")
    assert provider.request_count == 1


def test_response_exhaustion_is_explicit_and_counted():
    provider = FakeProvider(["one"])
    provider.generate(prompt="First", parse_mode="str")
    with pytest.raises(RuntimeError, match="exhausted"):
        provider.generate(prompt="Second", parse_mode="str")
    assert provider.request_count == 2


@pytest.mark.parametrize("responses", [[], "not a sequence of responses", [123]])
def test_invalid_fake_configuration_is_rejected(responses):
    with pytest.raises((ValueError, TypeError)):
        FakeProvider(responses)
