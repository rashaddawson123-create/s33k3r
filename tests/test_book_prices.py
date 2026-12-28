"""Prices come from Kalshi's order book, never from its market list (which runs late), and results restart at the fix."""
import asyncio
import json
import sqlite3
import time
from datetime import datetime

import httpx
import pytest

from s33k3r import config, engine as engine_mod
from s33k3r.feeds import book_quotes
from s33k3r.kalshi15 import auto, data, golive, market, paper, research
from s33k3r.spot import journal

BOOK = {"yes": [[0.60, 40.0], [0.59, 9.0]], "no": [[0.37, 25.0]]}


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path / "spot"))
    monkeypatch.setattr(research.B, "out_dir", lambda: tmp_path / "bt")


def test_book_quotes():
    q = book_quotes(BOOK)
    assert (q["yes_bid"], q["yes_ask"], q["yes_ask_size"]) == (0.60, 0.63, 25.0)
    assert (q["no_bid"], q["no_ask"], q["no_ask_size"]) == (0.37, 0.40, 40.0)
    assert book_quotes({"yes": [], "no": []})["yes_ask"] is None


class Feeds:
    def __init__(self, book):
        self.book = book

    async def open_markets(self):
        now = time.time()
        return [{"ticker": "T1", "title": "", "open_ts": now - 300, "close_ts": now + 600, "status": "active", "result": "",
                 "floor_strike": 100.0, "yes_bid": 0.10, "yes_ask": 0.12, "no_bid": 0.88, "no_ask": 0.90,
                 "yes_ask_size": 1.0, "no_ask_size": 1.0, "volume": 1.0}]

    async def orderbook(self, ticker, auth=None, depth=10):
        if isinstance(self.book, Exception):
            raise self.book
        return self.book


def run_recorder(tmp_path, monkeypatch, book, loops=("_kalshi_loop",)):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "rec.db")
    e = engine_mod.Engine()
    e.feeds = Feeds(book)

    async def go():
        tasks = [asyncio.create_task(getattr(e, n)()) for n in loops]
        await asyncio.sleep(0.2)
        for t in tasks:
            t.cancel()
        return await asyncio.gather(*tasks, return_exceptions=True)
    monkeypatch.setattr(config, "KALSHI_POLL_SECS", 0.05)
    monkeypatch.setattr(config, "BOOK_POLL_SECS", 0.05)
    out = asyncio.run(go())
    return sqlite3.connect(config.DB_PATH), out


def test_recorder_saves_order_book_prices(tmp_path, monkeypatch):
    db, _ = run_recorder(tmp_path, monkeypatch, BOOK, ("_kalshi_loop", "_book_loop"))
    yb, ya, na, size, ind = db.execute("SELECT yes_bid, yes_ask, no_ask, yes_ask_size, ind FROM ticks").fetchone()
    assert (yb, ya, na, size) == (0.60, 0.63, 0.40, 25.0) and json.loads(ind)["quotes"] == "book"
    assert json.loads(db.execute("SELECT yes FROM orderbook").fetchone()[0]) == BOOK["yes"]


def test_recorder_saves_nothing_when_the_book_fails(tmp_path, monkeypatch):
    db, out = run_recorder(tmp_path, monkeypatch, RuntimeError("down"))
    assert isinstance(out[0], RuntimeError) and db.execute("SELECT COUNT(*) FROM ticks").fetchone()[0] == 0


def client(book_status=200):
    now = time.time()
    iso = lambda t: datetime.fromtimestamp(t).astimezone().isoformat()  # noqa: E731

    def handler(r):
        if r.url.path.endswith("/orderbook"):
            return httpx.Response(book_status, json={"orderbook_fp": {"yes_dollars": [["0.6000", "40.00"]], "no_dollars": [["0.3700", "25.00"]]}})
        return httpx.Response(200, json={"markets": [{"ticker": "T1", "open_time": iso(now - 300), "close_time": iso(now + 600),
                                                      "floor_strike": 100, "yes_ask_dollars": "0.12", "no_ask_dollars": "0.90"}]})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_bot_without_the_recorder_uses_the_book(monkeypatch):
    async def idx(*_a):
        return [(time.time() - 1, 100.0)]
    monkeypatch.setattr(data, "brti", idx)
    lk = asyncio.run(auto.api_look(client()))
    assert lk["yes_ask"] == 0.63 and lk["no_ask"] == 0.40 and lk["yes_size"] == 25
    assert asyncio.run(auto.api_look(client(500))) is None                   # no book = no look, never the late price


def test_live_check_uses_the_book(monkeypatch):
    async def two(*_a):
        return "x", {"h1": [], "h4": []}

    async def ones(*_a):
        return "x", []

    async def none(*_a):
        return {}
    monkeypatch.setattr(data, "htf", two)
    monkeypatch.setattr(data, "m1", ones)
    monkeypatch.setattr(data.prices, "spot", none)
    monkeypatch.setattr(data, "brti", none)
    assert asyncio.run(data.fetch_all(client()))["market"]["yes_ask"] == 0.63
    with pytest.raises(data.KalshiError):
        asyncio.run(data.fetch_all(client(500)))


def test_an_old_recorder_is_not_traded_on(tmp_path):
    from test_auto import NOW, record
    p = tmp_path / "s33k3r.db"
    record(p, NOW, ind="{}")
    assert auto.recorder_look(NOW, p) is None


def test_results_start_over_and_old_ones_are_kept():
    for i in range(3):
        journal.log("yes", 0, True, 1, None, "", pnl_usd=10, source="brti-auto", ticker=f"OLD{i}")
    auto._path().write_text('{"on": true, "missed": 7}')
    r = auto.results()
    assert len(journal.rows()) == 3 and (r["trades"], r["pnl"], r["balance"], r["late"]) == (0, 0, 1000, 3)
    assert journal.stats()["profitable_rule_followed"] == 0 and journal.state()["equity"] == 1000
    assert auto.load()["on"] and auto.load()["missed"] == 0
    auto.save({"missed": 1})
    assert auto.load()["missed"] == 1


@pytest.mark.parametrize("extra,source", [({}, "brti-auto"), ({"quotes": "book"}, "brti-book")])
def test_a_ticket_open_during_the_update_stays_with_the_old_ones(extra, source):
    paper.open_ticket({"ticker": "T", "side": "yes", "price": .5, "contracts": 10, "cost": 5.2, "prob_win": .6, "score": 0,
                       "close_ts": 100, "strategy": "brti", **extra})
    assert paper.settle("yes", True, None, "", now=200, auto=True)["row"]["source"] == source


def test_go_live_ignores_a_test_run_on_late_prices():
    row = {"rule": research.BRTI_RULE, "windows": 400, "ev_cents": 10, "se_cents": 1}
    checks = lambda lab: golive.status(report={"tick_lab": lab})["checks"][0]  # noqa: E731
    assert not checks({"windows": 400, "rows": [row]})["ok"]
    assert checks({"windows": 400, "rows": [row], "quotes": "book"})["ok"]


def test_market_with_book_keeps_the_window():
    m = asyncio.run(market.with_book(client(), {"ticker": "T1", "close_ts": 5, "yes_ask": 0.12}))
    assert m["close_ts"] == 5 and m["yes_ask"] == 0.63
