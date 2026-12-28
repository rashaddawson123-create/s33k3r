"""Auto paper trader and go-live lock. All offline."""
import asyncio
import sqlite3
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from s33k3r import config
from s33k3r.kalshi15 import auto, calibration, golive, paper, research, track
from s33k3r.kalshi15.__main__ import main
from s33k3r.spot import journal, web
from s33k3r.spot.risk import RiskRuleError
from s33k3r.store import Store

# Saturday 2026-12-26 12:00 New York time: no scheduled news
OPEN = datetime(2026, 12, 26, 17, 0, tzinfo=__import__("datetime").timezone.utc).timestamp()
CLOSE, NOW = OPEN + 900, OPEN + 420


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path / "spot"))
    monkeypatch.setattr(research.B, "out_dir", lambda: tmp_path / "bt")
    return tmp_path


def look(now=NOW, yes=0.60, no=0.42, ticker="T1", strike=99_900.0, price=100_000.0, size=500.0, **kw):
    idx = [(now - 1800 + s, price + (5 if s % 20 < 10 else -5)) for s in range(1800)]
    return {"ts": now, "ticker": ticker, "yes_ask": yes, "no_ask": no, "yes_size": size, "no_size": size,
            "open_ts": OPEN, "close_ts": CLOSE, "strike": strike, "index": idx, "source": "recorder", **kw}


def trader(*looks):
    it = iter(looks)

    async def feed(_now):
        return next(it)
    auto.save({"on": True})
    return auto.AutoTrader(feed)


def step(t, now):
    return asyncio.run(t.step(now))


def settle(result, at=CLOSE + 60):
    async def res(_ticker):
        return result
    return asyncio.run(paper.settle_due(res, now=at))


# --------------------------------------------------------------------------------- the rule and fills
def test_opens_on_the_second_look_and_settles_itself():
    t = trader(look(), look(NOW + 2))
    assert step(t, NOW) is None and t.order["side"] == "yes" and paper.ticket() is None
    tk = step(t, NOW + 2)
    assert tk["price"] == 0.61 and tk["cost"] <= 10 and tk["strategy"] == "brti"       # ask + 1¢, 1% of $1,000
    out = settle("yes")
    r = journal.rows()[0]
    assert out["won"] and r["source"] == "brti-book" and r["emotion"] == "" and "Pillars not used" in r["lesson"]
    assert paper.ticket() is None and journal.stats()["notes_to_add"] == 0


def test_price_gone_is_a_miss_not_a_trade():
    t = trader(look(), look(NOW + 2, yes=0.75))
    step(t, NOW)
    assert step(t, NOW + 2) is None and paper.ticket() is None and auto.load()["missed"] == 1


def test_fills_when_the_price_moves_against_it():
    """BTC dropped under the strike between looks: a real order would still fill, so the paper one does too."""
    t = trader(look(), look(NOW + 2, yes=0.30, no=0.72, price=99_700))
    step(t, NOW)
    assert step(t, NOW + 2)["price"] == 0.61


def test_waits_for_a_new_quote_and_caps_at_the_size_on_offer():
    t = trader(look(), look(NOW + 2, ts=NOW), look(NOW + 4, size=3.0))
    step(t, NOW)
    assert step(t, NOW + 2) is None and t.order
    assert step(t, NOW + 4)["contracts"] == 3


@pytest.mark.parametrize("bad", [
    look(yes=0.99, no=0.10), look(strike=None), look(yes=None, no=None), {**look(), "index": look()["index"][-50:]}])
def test_no_signal(bad):
    assert auto.signal(bad, NOW) is None


def test_lab_and_trader_price_the_same():
    lk = look()
    its, vals = [r[0] for r in lk["index"]], [r[1] for r in lk["index"]]
    assert auto.signal(lk, NOW)["prob_win"] == research.brti_fair(its, vals, len(vals), lk["strike"], CLOSE - NOW, CLOSE)
    assert "4¢, any time" in research.BRTI_RULE


# --------------------------------------------------------------------------------------- risk rules
def test_off_by_default_and_no_data_is_no_trade():
    async def feed(_):
        raise AssertionError("must not look while off")
    t = auto.AutoTrader(feed)
    assert step(t, NOW) is None and t.message == "Off."
    t = trader(None)
    assert step(t, NOW) is None and "No fresh BRTI" in t.message


def test_one_ticket_at_a_time_and_one_entry_per_window():
    t = trader(look(), look(NOW + 2), look(NOW + 4))
    step(t, NOW)
    step(t, NOW + 2)
    assert step(t, NOW + 4) is None and "Holding" in t.message
    with pytest.raises(RiskRuleError, match="already open"):
        paper.open_ticket({"ticker": "X"})
    settle("no")
    t = trader(look(NOW + 6))
    assert step(t, NOW + 6) is None and "Already traded" in t.message


def test_your_own_open_ticket_blocks_it():
    paper.open_ticket({"ticker": "MINE", "close_ts": CLOSE})
    t = trader(look())
    assert step(t, NOW) is None and "your own" in t.message


def test_keeps_going_after_losses_without_locking_you():
    for n in range(5):
        t = trader(look(ticker=f"L{n}"), look(NOW + 2, ticker=f"L{n}"))
        step(t, NOW)
        assert step(t, NOW + 2), t.message
        settle("no")
    r, you = auto.results(), journal.state(datetime.fromtimestamp(CLOSE + 60))
    assert r["trades"] == 5 and r["pnl"] < -40                              # well past the $20 daily limit
    assert not you["locked"] and you["equity"] == 1000 and you["trades_today"] == 0 and you["streak"] == 0
    assert auto.budget() == pytest.approx(r["balance"] / 100) and auto.budget() < 10


def test_your_lock_stays_and_does_not_stop_the_bot():
    day = datetime.fromtimestamp(NOW)
    for _ in range(2):
        journal.log("long", 4, True, -1, 2, "x", now=day)
    assert journal.state(day)["locked"]
    t = trader(look(), look(NOW + 2))
    step(t, NOW)
    assert step(t, NOW + 2)["cost"] <= 10
    settle("yes")
    assert journal.state(day)["locked"]                                     # a bot win doesn't end your losing streak


def test_skips_news_windows():
    monday = OPEN + 2 * 86400 - 3.5 * 3600                                # 8:30 a.m. ET
    t = trader(look(monday + 60, open_ts=monday, close_ts=monday + 900))
    assert step(t, monday + 60) is None and "8:30" in t.message


def test_its_tickets_cannot_be_cancelled_or_hand_settled():
    t = trader(look(), look(NOW + 2))
    step(t, NOW)
    step(t, NOW + 2)
    with pytest.raises(RiskRuleError, match="auto trader"):
        paper.cancel(NOW + 3)
    with pytest.raises(RiskRuleError, match="settles itself"):
        paper.settle("yes", True, 1, "x", now=CLOSE + 1)
    settle("no")
    with pytest.raises(RiskRuleError, match="stays in the journal"):
        r = journal.rows()[0]
        journal.delete(0, r["date_time"], "bad luck")


def test_results_stay_separate_from_the_live_rules():
    day = datetime.fromtimestamp(NOW)
    journal.log("yes", 4, True, 0.5, None, "", now=day, pnl_usd=5, source="kalshi-auto", ticker="A", prob_win=.7, result="yes")
    journal.log("yes", 0, True, -1, None, "", now=day, pnl_usd=-9, source="brti-book", ticker="B", prob_win=.7, result="no")
    assert auto.results()["trades"] == 1 and auto.results()["pnl"] == -9
    assert track.compare(report={})["paper"]["trades"] == 1 and calibration.summary()["tickets"]["n"] == 1


# ------------------------------------------------------------------------------------ recorder feed
BOOK = '{"quotes": "book"}'


def record(path, now, strike_source="kalshi", ind=BOOK):
    s = Store(path)
    s.upsert_window({"ticker": "T1", "open_ts": OPEN, "close_ts": CLOSE, "strike": 99_900.0, "strike_source": strike_source})
    s.add_index([(now - 1800 + i, 100_000.0) for i in range(1800)])
    s.db.execute("INSERT INTO ticks (ts, ticker, yes_ask, no_ask, yes_ask_size, no_ask_size, ind) VALUES (?,?,?,?,?,?,?)",
                 [now - 1, "T1", 0.6, 0.42, 50, 50, ind])
    s.db.commit()
    return s


def test_reads_the_running_recorder_without_touching_it(tmp_path):
    p = tmp_path / "my data" / "s33k3r.db"
    s = record(p, NOW)                                                     # still open, like the live recorder
    before = s.db.total_changes
    lk = auto.recorder_look(NOW, p)
    assert lk["strike"] == 99_900 and lk["yes_size"] == 50 and auto.signal(lk, NOW)["side"] == "yes"
    s.add_index([(NOW + 1, 100_001.0)])                                    # the recorder can still write
    assert s.db.total_changes == before + 1
    assert auto.recorder_look(NOW + 60, p) is None                         # stopped recorder = no stale trades
    assert auto.recorder_look(NOW, tmp_path / "none.db") is None
    s.set_window("T1", strike_source="coinbase 1m (approx)")
    s.db.execute("UPDATE windows SET strike_source='coinbase 1m (approx)'")
    s.db.commit()
    assert auto.recorder_look(NOW, p)["strike"] is None                    # estimated strike isn't traded


# ------------------------------------------------------------------------------------- go-live lock
def report(windows=400, ev=10.0, se=2.0):
    return {"tick_lab": {"quotes": "book", "windows": windows, "rows": [{"rule": research.BRTI_RULE, "windows": windows, "ev_cents": ev, "se_cents": se}]}}


def wins(n, pnl=5.0):
    for i in range(n):
        journal.log("yes", 0, True, pnl / 10, None, "", now=datetime(2026, 12, 1), pnl_usd=pnl, source="brti-book", ticker=f"W{i}")


def test_real_money_is_locked_until_everything_is_there():
    assert golive.status()["locked"]
    with pytest.raises(RiskRuleError, match="LOCKED"):
        golive.authorize(1.0)
    wins(99)
    assert golive.status(report=report())["locked"]
    wins(1)
    assert not golive.status(report=report())["locked"]
    assert golive.status(report=report(windows=299))["locked"]
    assert golive.status(report=report(ev=3.0))["locked"]                  # range includes zero
    golive.authorize(5.0, report=report())
    with pytest.raises(RiskRuleError, match="live limit"):
        golive.authorize(5.01, report=report())                            # $5 cap even though equity grew
    journal.log("no", 0, True, -1, None, "", now=datetime(2026, 12, 2), pnl_usd=-600, source="brti-book", ticker="BIG")
    assert golive.status(report=report())["locked"]                        # 100 winners but losing money


def test_go_live_still_respects_the_session_lock_and_one_ticket():
    wins(100)
    paper.open_ticket({"ticker": "X"})
    with pytest.raises(RiskRuleError, match="one at a time"):
        golive.authorize(5.0, report=report())
    for _ in range(2):
        journal.log("long", 4, True, -1, 2, "x")
    with pytest.raises(RiskRuleError, match="SESSION LOCKED"):
        golive.authorize(5.0, report=report())


# ------------------------------------------------------------------------------------ page and CLI
def test_switch_from_the_page(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "none.db")

    async def nothing(*_a, **_k):
        return None
    monkeypatch.setattr(auto, "api_look", nothing)
    with TestClient(web.create_app()) as c:
        d = c.get("/api/kalshi/auto").json()
        assert not d["on"] and d["golive"]["locked"]
        d = c.post("/api/kalshi/auto", json={"on": True}).json()
        assert d["on"] and "No fresh BRTI" in d["message"]
        assert not c.post("/api/kalshi/auto", json={"on": False}).json()["on"]
    with TestClient(web.create_app(sim=True)) as c:
        assert c.post("/api/kalshi/auto", json={"on": True}).status_code == 409


def test_page_loop_trades_from_the_recorder(monkeypatch, tmp_path):
    p = tmp_path / "s33k3r.db"
    s = Store(p)
    now = time.time()
    s.upsert_window({"ticker": "LIVE", "open_ts": now - 400, "close_ts": now + 500, "strike": 99_900.0, "strike_source": "kalshi"})
    s.add_index([(now - 1800 + i, 100_000.0) for i in range(1801)])
    monkeypatch.setattr(config, "DB_PATH", p)
    monkeypatch.setattr(auto, "LOOP_SECS", 0.05)
    monkeypatch.setattr(auto.news, "blocked", lambda *a: None)
    auto.save({"on": True})
    with TestClient(web.create_app()) as c:
        for _ in range(60):
            s.db.execute("INSERT INTO ticks (ts, ticker, yes_ask, no_ask, ind) VALUES (?,?,?,?,?)", [time.time(), "LIVE", 0.6, 0.42, BOOK])
            s.db.commit()
            time.sleep(0.05)
            tk = c.get("/api/kalshi/auto").json()["ticket"]
            if tk:
                break
    assert tk and tk["ticker"] == "LIVE" and tk["strategy"] == "brti"


def test_cli(capsys):
    assert main(["auto"]) == 0 and "OFF" in capsys.readouterr().out
    assert main(["golive"]) == 0 and "Real money: LOCKED" in capsys.readouterr().out
    assert main(["serve", "--auto", "--sim"]) == 2 and not auto.load()["on"]
