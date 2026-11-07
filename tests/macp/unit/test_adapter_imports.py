"""Probe initial imports and fail-closed dependencies in fresh interpreters."""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def probe(source):
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(source)], cwd=ROOT,
        capture_output=True, text=True, timeout=30, check=False,
    )


def test_core_agent_import_without_optional_runtimes_or_network():
    result = probe('''
        import importlib.abc
        import socket
        import sys

        class BlockOptional(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname.split('.')[0] in {
                    'docker', 'litellm', 'llama_index', 'pandas', 'numpy',
                    'datasets', 'sentence_transformers', 'selenium', 'fastmcp',
                }:
                    raise AssertionError('Unexpected optional import: ' + fullname)

        def deny(*args, **kwargs):
            raise AssertionError('Unexpected network request')

        socket.socket.connect = deny
        socket.create_connection = deny
        sys.meta_path.insert(0, BlockOptional())
        from evoagentx.agents import Agent
        from evoagentx.models import BaseLLM
        from evoagentx.tools import Tool, Toolkit
        agent = Agent(name='offline_probe', description='Check core imports.', is_human=True)
        assert isinstance(agent, Agent)
        assert BaseLLM.__abstractmethods__
        assert Tool is not None and Toolkit is not None
        assert 'evoagentx.models.openai_model' not in sys.modules
        assert 'evoagentx.storages.base' not in sys.modules
        from evoagentx.core.registry import MODEL_REGISTRY
        assert {'OpenAILLM', 'openai_llm', 'LiteLLM', 'litellm'} <= set(MODEL_REGISTRY.get_model_names())
        assert 'evoagentx.models.litellm_model' not in sys.modules
        print('Offline pinned interface probe passed.')
    ''')
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("package", ["evoagentx.models", "evoagentx.agents", "evoagentx.tools"])
def test_lazy_packages_advertise_exports_and_reject_unknown_attributes(package):
    result = probe(f'''
        from importlib import import_module
        package = import_module({package!r})
        assert set(package.__all__) <= set(dir(package))
        try:
            package.no_such_export
        except AttributeError:
            pass
        else:
            raise AssertionError('Unknown exports must fail')
    ''')
    assert result.returncode == 0, result.stdout + result.stderr


def test_configuration_lookup_retains_lazy_model_registration(monkeypatch):
    from evoagentx import models
    from evoagentx.core.registry import ModelRegistry

    registry = ModelRegistry()
    calls = []

    class ProbeLLM:
        pass

    class ProbeConfig:
        pass

    def import_provider(name, package):
        from types import SimpleNamespace

        calls.append(name)
        registry.register("probe_alias", ProbeLLM, ProbeConfig)
        return SimpleNamespace(ProbeLLM=ProbeLLM)

    monkeypatch.setitem(models._PROVIDERS, "ProbeLLM", "probe_provider")
    monkeypatch.setitem(models._EXPORTS, "ProbeLLM", ("probe_provider", "ProbeLLM"))
    monkeypatch.setitem(models._MODEL_ALIASES, "probe_alias", "ProbeLLM")
    monkeypatch.setattr(models, "import_module", import_provider)
    assert registry.get_model_config("probe_alias") is ProbeConfig
    assert registry.get_model("probe_alias") is ProbeLLM
    assert calls == [".probe_provider"]
