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


def test_fake_and_agent_import_without_optional_runtimes_or_network():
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
        from macp.adapters.fake import FakeProvider
        from macp.agents.decisions import DecisionValidator
        from macp.agents.evo_backend import build_agent
        from macp.contracts.decisions import DecisionContext, OperationPolicy
        from macp.messaging.context import TaskContext
        provider = FakeProvider(['fixed output'])
        assignment = TaskContext(
            session_id='session_00000000000040008000000000000001', objective='Check pinned imports.',
            profile_id='coder', profile_version='v1', input_artifact_ids=(),
        )
        policy = OperationPolicy(version='probe_v1', enabled_operations=('report_result',))
        context = DecisionContext(
            policy=policy, run_policy_version=policy.version,
            known_profile_ids=frozenset(), known_reference_ids=frozenset(),
            known_capabilities=frozenset(), tool_argument_models={},
            tool_reference_validators={}, authorize=lambda _: True,
        )
        agent = build_agent(assignment, provider, DecisionValidator(context=context))
        assert isinstance(agent, Agent) and isinstance(provider, BaseLLM)
        assert provider.generate(prompt='Check', parse_mode='str').content == 'fixed output'
        assert provider.request_count == 1
        assert 'evoagentx.models.openai_model' not in sys.modules
        assert 'evoagentx.storages.base' not in sys.modules
        from evoagentx.core.registry import MODEL_REGISTRY
        assert {'OpenAILLM', 'openai_llm', 'LiteLLM', 'litellm'} <= set(MODEL_REGISTRY.get_model_names())
        assert 'evoagentx.models.litellm_model' not in sys.modules
        print('Offline pinned interface probe passed.')
    ''')
    assert result.returncode == 0, result.stdout + result.stderr


def test_missing_validation_dependency_stops_import_before_dispatch():
    result = probe('''
        import importlib.abc
        import sys

        class MissingValidator(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == 'pydantic':
                    raise ModuleNotFoundError('Planned missing validator')

        sys.meta_path.insert(0, MissingValidator())
        try:
            from macp.agents.turn_action import DurableTurnAction
        except ModuleNotFoundError:
            print('Missing validator failed closed.')
        else:
            raise AssertionError('Dispatch must not become available')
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
