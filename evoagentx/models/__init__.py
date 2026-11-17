"""Load provider implementations only when explicitly requested."""

from importlib import import_module

_EXPORTS = {
    "BaseLLM": ("base_model", "BaseLLM"),
    "LLMOutputParser": ("base_model", "LLMOutputParser"),
    "PARSER_VALID_MODE": ("base_model", "PARSER_VALID_MODE"),
    "RAW_LLM_OUTPUT_DESCRIPTION": ("base_model", "RAW_LLM_OUTPUT_DESCRIPTION"),
    "Cost": ("model_utils", "Cost"),
    "CostManager": ("model_utils", "CostManager"),
    "create_llm_instance": ("model_utils", "create_llm_instance"),
    "get_openai_model_cost": ("model_utils", "get_openai_model_cost"),
    "infer_litellm_company_from_model": ("model_utils", "infer_litellm_company_from_model"),
}
for _name in (
    "LLMConfig", "OpenAILLMConfig", "AzureOpenAIConfig", "LiteLLMConfig",
    "SiliconFlowConfig", "NovitaConfig", "OpenRouterConfig", "AliyunLLMConfig",
):
    _EXPORTS[_name] = ("model_configs", _name)

_PROVIDERS = {
    "OpenAILLM": "openai_model", "LiteLLM": "litellm_model",
    "SiliconFlowLLM": "siliconflow_model", "OpenRouterLLM": "openrouter_model",
    "AliyunLLM": "aliyun_model", "NovitaLLM": "novita_model",
}
for _name, _module in _PROVIDERS.items():
    _EXPORTS[_name] = (_module, _name)

_MODEL_ALIASES = {
    "openai_llm": "OpenAILLM", "litellm": "LiteLLM", "siliconflow": "SiliconFlowLLM",
    "openrouter": "OpenRouterLLM", "aliyun_llm": "AliyunLLM", "novita": "NovitaLLM",
}
__all__ = list(_EXPORTS)


def __getattr__(name: str):
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module, attribute = _EXPORTS[name]
    value = getattr(import_module(f".{module}", __name__), attribute)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))


def _load_registered_model(name: str) -> None:
    """Preserve configuration-based registry lookup without eager SDK imports."""
    canonical = _MODEL_ALIASES.get(name, name)
    if canonical in _PROVIDERS:
        __getattr__(canonical)
