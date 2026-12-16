import pytest


@pytest.fixture(autouse=True)
def enable_demo_tools_for_functional_tests(monkeypatch):
    monkeypatch.setenv('HARNESS_ENABLE_DEMO_TOOLS', '1')
