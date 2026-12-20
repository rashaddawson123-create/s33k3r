import asyncio

import pytest
from fastapi.testclient import TestClient

from s33k3r.kalshi15 import calibration as C
from s33k3r.kalshi15.__main__ import main
from s33k3r.spot import journal, web


@pytest.fixture(autouse=True)
def tmpdir_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path))
    return tmp_path


def plan(ticker, close, py, ya=0.6, na=0.42):
    return {"ticker": ticker, "close_ts": close, "prob_yes": py, "strike": 1.0, "yes_ask": ya, "no_ask": na}


def test_market_yes_is_mid_of_book():
    assert C.market_yes(0.60, 0.42) == pytest.approx(0.59)
    assert C.market_yes(None, 0.30) == pytest.approx(0.70) and C.market_yes(None, None) is None


def test_record_once_per_window_minute_and_resolve():
    assert C.record(plan("A", 1000, 0.7), "NO TRADE", 2, now=500)
    assert not C.record(plan("A", 1000, 0.71), "NO TRADE", 2, now=510)     # same minute bucket
    assert C.record(plan("A", 1000, 0.8), "BUY YES", 4, now=560)
    assert C.record(plan("B", 1900, 0.2), "NO TRADE", 1, now=1500)
    assert not C.record(None, "SESSION LOCKED", 0)
    asked = []

    async def fetch(t):
        asked.append(t)
        return {"A": "yes", "B": None}[t]
    assert asyncio.run(C.resolve(fetch, now=1100)) == 1 and asked == ["A"]   # B hasn't closed yet
    s = C.summary()
    assert s["watched"]["windows"] == 1 and s["watched"]["engine"]["n"] == 2 and s["watched"]["pending"] == 1


def test_score_bins_use_the_favoured_side():
    sc = C.score([(0.8, 1), (0.8, 0), (0.2, 0), (0.55, 1)])
    assert sc["n"] == 4 and sc["brier"] == pytest.approx((0.04 + 0.64 + 0.04 + 0.2025) / 4)
    top = next(b for b in sc["bins"] if b["lo"] == 0.8)
    assert top["n"] == 3 and top["actual"] == pytest.approx(2 / 3)


def test_tickets_from_journal_and_endpoint():
    journal.log("no", 4, True, 0.4, 2, "x", pnl_usd=4, source="kalshi", ticker="T", prob_win=0.75, result="no")
    s = C.summary()
    assert s["tickets"]["n"] == 1 and s["tickets"]["bins"][0]["actual"] == 1.0
    d = TestClient(web.create_app(sim=True)).get("/api/kalshi/calibration").json()
    assert d["tickets"]["n"] == 1 and d["watched"]["engine"]["n"] == 0


def test_sim_checks_are_not_recorded(capsys):
    assert main(["check", "--sim"]) == 0
    assert C.predictions() == []
    assert main(["calibration"]) == 0 and "nothing settled yet" in capsys.readouterr().out
