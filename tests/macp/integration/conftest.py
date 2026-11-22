"""Offline workspace adapter fixtures."""

import pytest

from macp.workspace.coder_demo import make_demo_case
from tests.macp.integration.week03_host import FakeTurnHost


@pytest.fixture
def week03_host(week02_no_network) -> FakeTurnHost:
    return FakeTurnHost(make_demo_case().host)
