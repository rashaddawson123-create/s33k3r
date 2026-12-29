"""The bot must decide on the order book, not on Kalshi's market list, which runs late."""
import asyncio
import json
import time

import pytest

from s33k3r import config
from s33k3r import engine as E
from s33k3r.feeds import book_quotes

BOOK = {"yes": [[0.60, 40.0], [0.59, 5.0]], "no": [[0.38, 12.0]]}


def test_book_quotes():
    q = book_quotes(BOOK)
    assert (q["yes_bid"], q["yes_ask"], q["no_bid"], q["no_ask"]) == (0.60, 0.62, 0.38, 0.40)
    assert q["yes_ask_size"] == 12.0 and q["no_ask_size"] == 40.0          # who you buy from: the other side's bids
    q = book_quotes({"yes": [], "no": [[0.97, 9.0]]})
    assert q["yes_bid"] is None and q["no_ask"] is None and q["yes_ask"] == 0.03
    assert set(book_quotes({"yes": [], "no": []}).values()) == {None}


class Feeds:
    """The list still says 50 cents; the real book already moved to 60."""
    fail = False

    async def open_markets(self):
        now = time.time()
        return [{"ticker": "K1", "title": "", "open_ts": now - 100, "close_ts": now + 800, "status": "active", "result": "",
                 "floor_strike": 100.0, "yes_bid": .49, "yes_ask": .50, "no_bid": .50, "no_ask": .51,
                 "yes_ask_size": 1.0, "no_ask_size": 1.0, "volume": 1.0}]

    async def orderbook(self, ticker, auth=None, depth=10):
        if self.fail:
            raise RuntimeError("book down")
        return BOOK


@pytest.fixture
def eng(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "SIM", True)
    e = E.Engine()
    e.feeds = Feeds()
    e.samples.append((time.time(), 100.1))
    e.price_ts, e.sigma = time.time(), 1e-4
    return e


def spin(coro_fn, secs=0.15):
    async def go():
        t = asyncio.create_task(coro_fn())
        await asyncio.sleep(secs)
        err = t.exception() if t.done() else None
        t.cancel()
        return err
    return asyncio.run(go())


def test_live_loop_uses_the_book(eng):
    assert spin(eng._kalshi_loop) is None
    assert eng.last_tick["yes_ask"] == 0.62 and eng.last_tick["yes_bid"] == 0.60
    row = eng.store.db.execute("SELECT yes_ask, yes_ask_size, ind FROM ticks").fetchone()
    assert row["yes_ask"] == 0.62 and row["yes_ask_size"] == 12.0 and json.loads(row["ind"])["quotes"] == "book"
    spin(eng._book_loop)
    assert eng.store.db.execute("SELECT COUNT(*) FROM orderbook").fetchone()[0] == 1   # saved, not fetched twice


def test_no_reading_and_no_call_when_the_book_is_down(eng):
    eng.feeds.fail = True
    assert isinstance(spin(eng._kalshi_loop), RuntimeError)
    assert eng.last_tick == {} and eng.store.db.execute("SELECT COUNT(*) FROM ticks").fetchone()[0] == 0


def test_an_empty_side_gives_no_signal(eng):
    async def empty(*a, **k):
        return {"yes": [], "no": []}
    eng.feeds.orderbook = empty
    assert spin(eng._kalshi_loop) is None
    assert eng.last_tick["yes_ask"] is None and eng.last_tick["signal"] not in ("YES", "NO")


def test_the_running_bot_saves_the_price_a_minute_after_a_call(eng):
    eng.calls.add("K1", time.time() + 800, "YES", {"yes_ask": .55, "no_ask": .46, "edge_yes": .12, "edge_no": -.1}, "early_blend")
    eng.calls.db.execute("UPDATE calls SET opened_ts=opened_ts-62")
    spin(eng._kalshi_loop)
    assert eng.calls.db.execute("SELECT mid60 FROM calls WHERE strategy='early_blend'").fetchone()[0] == pytest.approx(.61)
