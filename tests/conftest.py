import pytest

from s33k3r import history


@pytest.fixture(autouse=True)
def _fast_history_client(monkeypatch):
    """The real download is limited to a few requests a second; the fake Kalshi server in tests needn't be."""
    monkeypatch.setattr(history, "RATE", 10_000.0)
