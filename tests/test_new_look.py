"""Bringing over the new dashboard must not change what's recorded, or how the v2 pages look."""
import asyncio
import json
import time

import pytest

from s33k3r import config, engine as engine_mod, markets
from s33k3r.app import STATIC


@pytest.fixture
def eng(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SIM", True)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "x.db")
    return engine_mod.Engine()


def test_a_broken_dashboard_extra_never_stops_recording(eng, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(eng.calls, "mark", broken)
    monkeypatch.setattr(eng.moments, "observe", broken)
    now = time.time()
    m = {"ticker": "T", "open_ts": now - 300, "close_ts": now + 600, "floor_strike": 100.0, "yes_bid": .5, "yes_ask": .52,
         "no_bid": .48, "no_ask": .5, "yes_ask_size": 5, "no_ask_size": 5}
    eng.samples.append((now, 100.0)); eng.price_ts = now
    asyncio.run(eng._on_market(m))
    row = eng.store.db.execute("SELECT yes_ask, ind FROM ticks").fetchone()
    assert row[0] == .52 and json.loads(row[1])["quotes"] == "book"
    assert {"proof", "moments"} <= set(eng.errors)


def test_v2_pages_keep_their_own_styles():
    for page in ("kalshi.html", "spot.html"):
        text = (STATIC / page).read_text()
        assert "/static/v2-base.css" in text and "/static/app.css" not in text


def test_markets_page_reads_few_coins_at_once():
    busy = most = 0

    class Feeds:
        http = None

        def coin_price(self, coin):
            return 1.0

        async def open_markets(self, series=None):
            nonlocal busy, most
            busy += 1
            most = max(most, busy)
            await asyncio.sleep(0.01)
            busy -= 1
            return []

    async def go():
        mk = markets.Markets(Feeds())
        await asyncio.gather(*(mk.one(c) for c in config.COINS))
    asyncio.run(go())
    assert most == markets.AT_ONCE
