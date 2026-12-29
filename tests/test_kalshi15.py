"""S33K3R v2 Kalshi 15-minute mode: sizing, pillars, verdict, paper tickets, dashboard routes. All offline."""
import asyncio
import time
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from s33k3r.kalshi15 import assets, card, data, market, paper
from s33k3r.kalshi15 import pillars as K
from s33k3r.kalshi15 import verdict as V
from s33k3r.kalshi15.__main__ import main
from s33k3r.kalshi15.risk import contracts_for, edge_per_contract, fee_total, settle_pnl
from s33k3r.spot import journal, web
from s33k3r.spot.pillars import Pillar
from s33k3r.spot.risk import RiskConfig, RiskRuleError

NOW = 1_800_000_000 // 900 * 900 + 420          # 7 minutes into a window, 8 minutes left
OPEN, CLOSE = NOW - 420, NOW + 480


@pytest.fixture(autouse=True)
def tmpdir_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path))
    return tmp_path


# ------------------------------------------------------------------- sizing and fees
def test_fee_matches_kalshi_formula():
    assert fee_total(10, 0.50) == 0.18                 # 0.07 × 10 × .5 × .5 = 0.175 → rounded up
    assert fee_total(1, 0.62) == 0.02
    assert fee_total(0, 0.5) == 0 and fee_total(5, 1.0) == 0


def test_contracts_never_cost_more_than_the_budget():
    s = contracts_for(10, 0.62)
    assert s["contracts"] == 15 and s["fee"] == 0.25 and s["cost"] == 9.55 and s["cost"] <= 10
    for price in (0.03, 0.17, 0.5, 0.71, 0.89, 0.99):
        s = contracts_for(10, price)
        assert s["cost"] <= 10 and s["contracts"] >= 1
        assert contracts_for(10, price)["contracts"] * price + fee_total(s["contracts"] + 1, price) > 10 - price


def test_settle_r_is_pnl_over_stake():
    assert settle_pnl(True, 15, 9.55) == (5.45, 0.57)
    assert settle_pnl(False, 15, 9.55) == (-9.55, -1.0)


def test_edge_after_fees():
    assert edge_per_contract(0.70, 0.60, 15) == pytest.approx(0.70 - 0.60 - fee_total(15, 0.60) / 15)


# ------------------------------------------------------------------------- pillars
def m1(closes, t0=NOW - 60 * 60):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append({"t": t0 + 60 * i, "o": prev, "h": max(prev, c) + 5, "l": min(prev, c) - 5, "c": c, "v": 5.0})
        prev = c
    return out


def test_strike_buffer():
    assert K.strike_buffer("yes", 100_100, 100_000, 60).passed
    f = K.strike_buffer("yes", 100_030, 100_000, 60)
    assert not f.passed and "no man's land" in f.reason and "$100,060" in f.wait_for
    assert K.strike_buffer("no", 99_900, 100_000, 60).passed
    assert not K.strike_buffer("yes", 100_100, None, 60).passed


BASE = [100_000 + (40 if i % 2 else 0) for i in range(55)]          # choppy, RSI near 50
UP = BASE + [100_020, 100_045, 100_070, 100_095, 100_120]


def test_momentum_needs_a_push_away_from_the_strike():
    assert K.momentum("yes", m1(UP), 45).passed
    assert not K.momentum("no", m1(UP), 45).passed
    r = K.momentum("yes", m1(BASE + [100_030, 100_070, 100_110, 100_150, 100_080]), 45)
    assert not r.passed and "gave back" in r.reason
    assert not K.momentum("yes", m1(BASE), 45).passed


def test_momentum_rejects_overextended_rsi():
    rocket = [100_000 + 30 * i for i in range(60)]
    r = K.momentum("yes", m1(rocket), 20)
    assert not r.passed and "overextended" in r.reason


def _edge(**kw):
    a = dict(side="yes", prob_win=0.75, ask=0.62, size=contracts_for(10, 0.62), edge_val=0.11, secs_left=400,
             quotes={"a": 100.0, "b": 100.01}, data_age=30)
    return K.edge(**{**a, **kw})


def test_edge_pillar():
    assert _edge().passed
    assert "no edge" in _edge(edge_val=0.01).reason
    assert "thin" in _edge(ask=0.93, edge_val=0.04).reason
    assert "left" in _edge(secs_left=30).reason
    assert "just opened" in _edge(secs_left=880).reason
    assert "skipped: FOMC" in _edge(news_block="FOMC").reason
    assert "nobody is selling" in _edge(ask=None).reason
    assert "disagree" in _edge(quotes={"a": 100.0, "b": 100.5}).reason


def test_htf_must_agree_with_the_side(monkeypatch):
    monkeypatch.setattr(K.SP, "htf_trend", lambda h1, h4, p: Pillar("x", True, "1H higher highs/lows",
                                                                    data={"direction": "long"}))
    assert K.htf("yes", [], [], 1).passed
    r = K.htf("no", [], [], 1)
    assert not r.passed and "fights the trend" in r.reason


# ------------------------------------------------------------------------- verdict
def _mk(strike=99_950.0, yes_ask=0.60, no_ask=0.42):
    return {"ticker": "KXBTC15M-TEST", "open_ts": OPEN, "close_ts": CLOSE, "floor_strike": strike,
            "yes_ask": yes_ask, "no_ask": no_ask, "status": "open", "result": ""}


def _data(closes, mkt):
    bars = m1(closes, t0=NOW - 60 * len(closes))
    return {"m1": bars, "h1": [], "h4": [], "quotes": {"a": closes[-1], "b": closes[-1] + 1}, "market": mkt, "now": NOW}


@pytest.fixture
def trend_up(monkeypatch):
    monkeypatch.setattr(K.SP, "htf_trend", lambda h1, h4, p: Pillar("x", True, "1H higher highs/lows, 4H up",
                                                                    data={"direction": "long"}))




def test_buy_yes_when_all_four_pass(trend_up):
    v = V.evaluate(_data(UP, _mk()), RiskConfig(), now=NOW)
    assert v.call == "BUY YES" and v.score == 4
    p = v.plan
    assert p["side"] == "yes" and p["price"] == 0.60 and p["cost"] <= 10 and p["edge"] >= K.MIN_EDGE
    text = card.render(v)
    assert "BUY YES" in text and "max loss" in text and "4 / 4" in text


def test_no_trade_names_the_missing_factor(trend_up):
    v = V.evaluate(_data(UP, _mk(yes_ask=0.97, no_ask=0.05)), RiskConfig(), now=NOW)
    assert v.call == "NO TRADE" and v.missing.startswith("Edge") and v.wait_for
    event = (datetime.fromtimestamp(NOW, V.news.ET), "CPI")
    v = V.evaluate(_data(UP, _mk()), RiskConfig(), now=NOW, events=[event])        # scheduled news blocks a manual check
    assert v.call == "NO TRADE" and "CPI" in v.missing
    assert "Valid later if" in card.render(v)


def test_no_open_window_and_lock():
    d = _data(UP, None)
    v = V.evaluate(d, RiskConfig(), now=NOW)
    assert v.call == "NO TRADE" and "no Kalshi" in v.missing and "next window" in v.wait_for
    v = V.evaluate(d, RiskConfig(), locked=True, lock_reason="2 losses in a row")
    assert v.call == "SESSION LOCKED" and "STEP AWAY" in card.render(v)


def test_sim_verdicts_are_well_formed():
    for i in range(25):
        d = data.simulated(now=NOW + 33 * i)
        v = V.evaluate(d, RiskConfig())
        assert v.call in ("BUY YES", "BUY NO", "NO TRADE") and len(v.pillars) == 4
        if v.call.startswith("BUY"):
            assert v.score == 4 and v.plan["cost"] <= 10 and v.plan["edge"] >= K.MIN_EDGE
        else:
            assert v.missing


# ---------------------------------------------------------------------- paper tickets
def _buy(trend_up_fixture=None):
    return V.evaluate(_data(UP, _mk()), RiskConfig(), now=NOW)


def test_paper_ticket_lifecycle_and_two_loss_lock(trend_up):
    v = _buy()
    with pytest.raises(RiskRuleError):
        paper.take(V.KVerdict("NO TRADE"))
    t = paper.take(v, now=NOW)
    assert t["side"] == "yes" and paper.ticket()["ticker"] == "KXBTC15M-TEST"
    with pytest.raises(RiskRuleError, match="one setup at a time"):
        paper.take(v, now=NOW)
    with pytest.raises(RiskRuleError, match="still open"):
        paper.settle("no", True, 2, "x", now=NOW)
    out = paper.settle("no", True, 2, "strike too close", now=CLOSE + 5)
    assert not out["won"] and out["r"] == -1.0 and out["pnl"] == -t["cost"]
    row = journal.rows()[-1]
    assert row["direction"] == "yes" and float(row["pnl_usd"]) == -t["cost"] and row["r_multiple"] == "-1.00"

    paper.take(v, now=NOW)
    paper.settle("no", True, 3, "again", now=CLOSE + 5)
    st = journal.state(datetime.fromtimestamp(CLOSE + 5))
    assert st["locked"] and st["streak"] == 2
    with pytest.raises(RiskRuleError, match="LOCKED"):
        paper.take(v, now=CLOSE + 60)


def test_win_logs_positive_r_and_cancel_rules(trend_up):
    v = _buy()
    paper.take(v, now=NOW)
    with pytest.raises(RiskRuleError, match="can't be cancelled"):
        paper.cancel(now=CLOSE + 1)
    paper.cancel(now=NOW)
    assert paper.ticket() is None
    t = paper.take(v, now=NOW)
    out = paper.settle("yes", True, 1, "waited for the push", now=CLOSE + 5)
    assert out["won"] and out["pnl"] == round(t["contracts"] - t["cost"], 2) and out["r"] > 0


# -------------------------------------------------------------------- Kalshi parsing
def test_current_window_strike_and_result():
    ms = [{"open_ts": OPEN + 900, "close_ts": CLOSE + 900}, {"open_ts": OPEN, "close_ts": CLOSE, "ticker": "now"}]
    assert market.current(ms, NOW)["ticker"] == "now"
    assert market.current(ms, CLOSE + 2000) is None
    bars = m1([1.0, 2.0, 3.0], t0=OPEN - 120)
    assert market.strike_from_candles(bars, OPEN) == 2.0
    assert market.result({"result": "yes"}) == "yes" and market.result({"result": ""}) is None


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def test_fetch_all_reads_kalshi_and_falls_back_on_candles(monkeypatch):
    from s33k3r.spot import data as spot_data
    monkeypatch.setattr(spot_data, "BACKOFF", 0)
    data._htf.clear()
    now = time.time()
    o = now // 900 * 900

    def handler(req: httpx.Request):
        host, path = req.url.host, req.url.path
        if "kalshi" in host and path.endswith("/markets"):
            return httpx.Response(200, json={"markets": [{
                "ticker": "KXBTC15M-LIVE", "open_time": _iso(o), "close_time": _iso(o + 900), "status": "active",
                "floor_strike": 100000.5, "yes_ask_dollars": "0.5600", "no_ask_dollars": "0.4600"}]})
        if "kalshi" in host and path.endswith("/orderbook"):
            return httpx.Response(200, json={"orderbook_fp": {"yes_dollars": [["0.5400", "10"]], "no_dollars": [["0.4300", "10"]]}})
        if "coinbase" in host and "candles" in path:
            g = int(req.url.params["granularity"])
            end = now // g * g
            return httpx.Response(200, json=[[end - g * i, 99_990, 100_020, 100_000, 100_010, 3] for i in range(300)])
        return httpx.Response(404)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await data.fetch_all(http)
    d = asyncio.run(go())
    assert d["market"]["ticker"] == "KXBTC15M-LIVE" and d["market"]["floor_strike"] == 100000.5
    assert d["market"]["yes_ask"] == 0.57 and d["source"] == "Coinbase" and len(d["m1"]) >= 100


def test_only_btc_for_now_but_pluggable():
    assert assets.get().series == "KXBTC15M"
    with pytest.raises(ValueError, match="btc"):
        assets.get("gold")


# ----------------------------------------------------------------------- dashboard
@pytest.fixture
def client():
    return TestClient(web.create_app(sim=True))


def test_kalshi_is_the_default_page_and_spot_still_works(client):
    assert "Kalshi 15m" in client.get("/").text
    assert "S33K3R v2 · Spot" in client.get("/spot").text
    d = client.get("/api/kalshi/check?sim=true").json()
    assert d["verdict"]["call"] in ("BUY YES", "BUY NO", "NO TRADE") and d["candles"]
    assert d["asset"]["series"] == "KXBTC15M" and d["account"]["risk_usd"] == 10 and d["ticket"] is None


def test_dashboard_take_and_settle(client, monkeypatch, trend_up):
    monkeypatch.setattr("s33k3r.kalshi15.web.data.simulated", lambda asset=None: _data(UP, _mk()))
    monkeypatch.setattr("s33k3r.kalshi15.verdict.time.time", lambda: NOW)
    monkeypatch.setattr("s33k3r.kalshi15.verdict.news.blocked", lambda *a: "CPI")
    r = client.post("/api/kalshi/take", json={"sim": True})
    assert r.status_code == 409 and "NO TRADE" in r.json()["detail"]
    monkeypatch.setattr("s33k3r.kalshi15.verdict.news.blocked", lambda *a: None)
    assert "macro news" not in client.get("/").text
    r = client.post("/api/kalshi/take", json={"sim": True})
    assert r.status_code == 200 and r.json()["ticket"]["side"] == "yes"
    assert client.post("/api/kalshi/take", json={"sim": True}).status_code == 409
    assert client.post("/api/kalshi/settle", json={"emotion": 2, "lesson": "x"}).status_code == 400  # sim: pick result
    monkeypatch.setattr("s33k3r.kalshi15.paper.time.time", lambda: CLOSE + 10)
    r = client.post("/api/kalshi/settle", json={"result": "yes", "emotion": 2, "lesson": "held it", "rule_followed": True})
    assert r.status_code == 200 and r.json()["won"] and r.json()["journal"][0]["direction"] == "yes"


def test_cli_check_sim_and_refusals(capsys):
    assert main(["check", "--sim"]) == 0
    assert "S33K3R v2 VERDICT" in capsys.readouterr().out
    assert main(["settle", "--emotion", "2", "--lesson", "x"]) == 2
    assert main(["take", "--sim"]) in (0, 2)
