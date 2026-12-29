import pytest

from s33k3r import config
from s33k3r.engine import Engine


@pytest.fixture
def eng(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "SIM", True)
    e = Engine()
    e.market = {"ticker": "T1", "yes_ask": 0.55, "no_ask": 0.47}
    return e


def state(eng, signal="NO TRADE", p=0.7, edges=(-0.01, -0.02), notes=()):
    eng.strat_state[eng._primary()["id"]] = {"signal": signal, "p": p, "edge_yes": edges[0],
                                             "edge_no": edges[1], "notes": list(notes)}
    return eng._skip()


def test_breakeven_is_price_plus_fee(eng):
    be = eng._breakeven()
    assert be["yes"] == pytest.approx(0.55 + 0.018)
    eng.market["no_ask"] = None
    assert eng._breakeven()["no"] is None


def test_skip_reasons_are_plain_and_only_for_skips(eng):
    assert state(eng, "STALE")["short"] == "price is old"
    assert state(eng)["short"] == "too expensive"
    assert state(eng, p=0.52)["short"] == "too close to call"
    assert "too far apart" in state(eng, notes=["YES +7.0¢ skipped: spread 9¢ too wide"])["short"]
    for sig in ("YES", "NO", "WAIT"):
        assert state(eng, sig) is None
    assert state(eng, edges=(0.2, -0.2)) is None          # some other rule stopped it
