"""A deterministic, credential-free implementation of the pinned BaseLLM API."""

from collections.abc import Sequence
from copy import deepcopy
from threading import Lock
from typing import Any

from evoagentx.models.base_model import BaseLLM
from evoagentx.models.model_configs import LLMConfig


class FakeProvider(BaseLLM):
    """Consume fixed responses once each, recording every attempted request.

    BaseLLM.generate/async_generate and their parser contract remain inherited.
    Instances are session-local; sharing them would also share the response queue.
    """

    provider_name = "fake"

    def __init__(self, responses: Sequence[str | Exception]) -> None:
        if isinstance(responses, (str, bytes)) or not responses:
            raise ValueError("Supply a nonempty sequence of fixed fake responses.")
        if any(not isinstance(item, (str, Exception)) for item in responses):
            raise TypeError("Fake responses must be text or explicit exceptions.")
        self._responses = tuple(responses)
        self._requests: list[list[dict[str, Any]]] = []
        self._lock = Lock()
        super().__init__(LLMConfig(llm_type="MACPFakeLLM", model="fixed-responses-v1"))

    def init_model(self) -> None:
        """Intentionally construct no client and read no environment settings."""

    @property
    def request_count(self) -> int:
        return len(self._requests)

    @property
    def requests(self) -> list[list[dict[str, Any]]]:
        return deepcopy(self._requests)

    def formulate_messages(
        self, prompts: list[str], system_messages: list[str] | None = None,
    ) -> list[list[dict[str, str]]]:
        if system_messages is not None and len(system_messages) != len(prompts):
            raise ValueError("System messages and prompts must have matching lengths.")
        result = []
        for index, prompt in enumerate(prompts):
            messages = []
            if system_messages and system_messages[index]:
                messages.append({"role": "system", "content": system_messages[index]})
            messages.append({"role": "user", "content": prompt})
            result.append(messages)
        return result

    def single_generate(self, messages: list[dict], **kwargs: Any) -> str:
        with self._lock:
            index = len(self._requests)
            self._requests.append(deepcopy(messages))
            if index >= len(self._responses):
                raise RuntimeError("The fixed fake response sequence is exhausted.")
            response = self._responses[index]
        if isinstance(response, Exception):
            raise response
        return response

    def batch_generate(self, batch_messages: list[list[dict]], **kwargs: Any) -> list[str]:
        return [self.single_generate(messages, **kwargs) for messages in batch_messages]

    async def single_generate_async(self, messages: list[dict], **kwargs: Any) -> str:
        return self.single_generate(messages, **kwargs)
