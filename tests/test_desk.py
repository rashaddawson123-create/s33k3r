"""Charts, practice trading, streaks, pressure, all markets and the call that stays on the card."""
import asyncio
import time

import pytest

from s33k3r import bars, config, engine as E, practice
from s33k3r.practice import PracticeError, fill, quote, streak
from s33k3r.store import Store

BOOK = {"yes": [[0.55, 10.0], [0.54, 100.0]], "no": [[0.42, 10.0], [0.40, 100.0]]}      # UP for sale at 58¢, then 60¢


def mkt(left=600.0, ticker="T1"):
    now = time.time()
    return {"ticker": ticker, "open_ts": now - 900 + left, "close_ts": now + left, "yes_ask": .58, "no_ask": .45,
            "yes_bid": .55, "no_bid": .42}


@pytest.fixture
def eng(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "e.db")
    monkeypatch.setattr(config, "SIM", True)
    return E.Engine()


# ------------------------------------------------------------------ candles
def test_trades_become_second_candles_and_repeat_reads_dont_double_count():
    b = bars.SecondBars()
    tr = [{"id": 1, "ts": 100.1, "price": 10, "size": 1}, {"id": 2, "ts": 100.9, "price": 12, "size": 2},
          {"id": 3, "ts": 103.0, "price": 9, "size": 1}]
    assert b.add_trades(tr) == 3 and b.add_trades(tr) == 0
    one = b.bars(1, now=110)
    assert one[0] == {"t": 100, "o": 10, "h": 12, "l": 10, "c": 12, "v": 3}
    assert [x["t"] for x in one] == [100, 101, 102, 103] and one[1]["c"] == 12 and one[1]["v"] == 0   # quiet seconds are flat
    assert b.bars(10, now=110) == [{"t": 100, "o": 10, "h": 12, "l": 9, "c": 9, "v": 4}]


def test_readings_never_overwrite_real_trades_and_long_holes_stay_empty():
    b = bars.SecondBars()
    b.add_trades([{"id": 1, "ts": 100.0, "price": 10, "size": 1}])
    b.add_price(100.5, 99)
    b.add_price(100 + bars.FILL_GAP + 50, 11)
    got = b.bars(1, now=400)
    assert got[0]["c"] == 10 and len(got) == 2


def test_parse_coinbase_trades_sorts_and_skips_bad_rows():
    t = bars.parse_coinbase_trades([{"trade_id": 2, "time": "2026-12-01T00:00:02Z", "price": "5", "size": "1"},
                                    {"trade_id": 1, "time": "2026-12-01T00:00:01Z", "price": "4", "size": "1"}, {"price": "x"}])
    assert [x["id"] for x in t] == [1, 2]


def test_every_candle_size_works_for_any_coin(eng):
    for coin in ("btc", "eth"):
        for tf in bars.TFS:
            d = asyncio.run(eng.candles_view(coin, tf))
            ts = [b["time"] for b in d["bars"]]
            assert len(ts) > 3 and ts == sorted(set(ts)) and all(t % tf == 0 for t in ts)
            assert all(b["low"] <= min(b["open"], b["close"]) and b["high"] >= max(b["open"], b["close"]) for b in d["bars"])


def test_trades_are_only_read_while_a_chart_is_open(eng):
    n = []

    async def trades(coin, limit=200):
        n.append(coin)
        return []
    eng.feeds.coin_trades = trades
    eng.desk.coin("btc")
    asyncio.run(eng.desk.poll())
    assert n == []
    eng.desk.coin("btc").asked = time.time()
    asyncio.run(eng.desk.poll())
    assert n == ["btc"]


# ----------------------------------------------------------------- practice
def test_quote_walks_the_book_and_includes_the_fee():
    assert fill([(0.58, 10), (0.60, 100)], 12) == pytest.approx(10 * .58 + 2 * .60)
    assert fill([(0.58, 10)], 11) is None
    q = quote(BOOK, "YES", 10)
    assert q["cost"] <= 10 and q["fee"] > 0 and q["win"] == q["contracts"]
    more = fill(practice.asks(BOOK, "YES"), q["contracts"] + 1)
    assert more + practice.fee(q["contracts"] + 1, more / (q["contracts"] + 1)) > 10        # it's the most you can get
    assert quote({"yes": [], "no": []}, "YES", 10)["contracts"] == 0


def test_buy_win_lose_sell_and_balance(tmp_path):
    p = practice.Practice(Store(tmp_path / "p.db").db)
    q = p.buy(mkt(), BOOK, "YES", 10, "btc")
    assert p.balance() == pytest.approx(100 - q["cost"])
    assert p.settle("T1", "yes") == 1 and p.settle("T1", "yes") == 0
    assert p.balance() == pytest.approx(100 - q["cost"] + q["contracts"])
    before = p.balance()
    q2 = p.buy(mkt(ticker="T2"), BOOK, "NO", 5, "btc")
    p.settle("T2", "yes")
    assert p.balance() == pytest.approx(before - q2["cost"])
    p.buy(mkt(ticker="T3"), BOOK, "YES", 5, "btc")
    tid = p.rows("open")[0]["id"]
    assert p.sell(tid, mkt(ticker="T3"), BOOK)["pnl"] < 0                                   # spread and two fees
    s = p.state(mkt(), BOOK)
    assert s["n"] == 3 and s["wins"] == 1 and s["curve"][-1] == pytest.approx(s["balance"])
    p.reset()
    assert p.balance() == 100 and p.state(None, None)["n"] == 0


def test_practice_refuses_what_a_real_order_could_not_do(tmp_path):
    p = practice.Practice(Store(tmp_path / "p.db").db)
    for args in [(mkt(), BOOK, "UP", 10), (None, BOOK, "YES", 10), (mkt(), None, "YES", 10), (mkt(2), BOOK, "YES", 10),
                 (mkt(), BOOK, "YES", 0.5), (mkt(), BOOK, "YES", 101), (mkt(), BOOK, "YES", float("nan")), (mkt(), BOOK, "YES", None)]:
        with pytest.raises(PracticeError):
            p.buy(*args, "btc")
    p.buy(mkt(), BOOK, "YES", 10, "btc")
    with pytest.raises(PracticeError):
        p.sell(p.rows("open")[0]["id"], mkt(ticker="NEXT"), BOOK)


def test_practice_never_touches_the_bots_calls(eng):
    eng.market, eng.book, eng.book_ticker, eng.book_ts = mkt(), BOOK, "T1", time.time()
    eng.practice.buy(eng.market, eng.fresh_book(), "YES", 10, "btc")
    eng.practice.settle("T1", "yes")
    assert eng.calls.summary()["calls"] == 0 and eng.proof_state()["n"] == 0
    eng.book_ts -= 60
    assert eng.fresh_book() is None                                                          # old prices can't be traded


# ------------------------------------------------- streaks, pressure, the call, markets
def test_streak():
    assert streak([]) == {"n": 0, "won": None, "best": 0, "last": []}
    s = streak([True, True, True, False, True, True])
    assert s["n"] == 2 and s["won"] and s["best"] == 3
    assert streak([True, False, False])["n"] == 2


def add_call(eng, ticker="T1", price=.52, edge=.07, side="YES", close=None):
    eng.calls.add(ticker, close or eng.market["close_ts"], side,
                  {"yes_ask": price, "no_ask": price, "p_fair": .61, "edge_yes": edge, "edge_no": edge, "secs_left": 800,
                   "rules_sig": "b1-x"}, strategy="early_blend")


def test_call_stays_all_round_and_says_when_the_price_ran_away(eng):
    eng.market = mkt(left=200)
    assert eng._call_now() is None
    add_call(eng)
    c = eng._call_now()
    assert c["side"] == "YES" and c["grade"] == "A" and c["price"] == .52 and c["status"] == "late"
    assert .52 <= c["max_price"] < c["now_ask"]                 # 58¢ now: too late
    eng.market = mkt(ticker="T2")
    assert eng._call_now() is None


def test_a_losing_side_that_got_cheap_never_looks_like_a_bargain(eng):
    eng.market = mkt(left=800)
    add_call(eng)
    st = eng.strat_state.setdefault("early_blend", {})
    eng.market.update(yes_ask=.50)
    st["p"] = .62
    assert eng._call_now()["status"] == "open"
    eng.market.update(yes_ask=.03)
    st["p"] = .05
    assert eng._call_now()["status"] == "passed"                # cheap because it's losing
    eng.market.update(yes_ask=.60)
    assert eng._call_now()["status"] == "late"
    eng.market.update(yes_ask=.50, close_ts=time.time() + 100)
    eng.calls.db.execute("UPDATE calls SET close_ts=?", [eng.market["close_ts"]])
    st["p"] = .62
    assert eng._call_now()["status"] == "passed"                # past the bot's entry minutes
    eng.market.update(yes_ask=None)
    assert eng._call_now()["status"] == "none"


def test_streaks_ignore_calls_made_on_late_prices(eng):
    eng.market = mkt()
    add_call(eng, "A")
    eng.calls.settle("A", "yes")
    eng.calls.db.execute("UPDATE calls SET rules_sig='old'")
    assert eng.calls.streak("early_blend")["n"] == 0
    add_call(eng, "B")
    eng.calls.settle("B", "yes")
    assert eng.calls.streak("early_blend") == {"n": 1, "won": True, "best": 1, "last": [True]}


def test_pressure_is_the_last_minute_only(eng):
    eng.market, eng._flow_ticker, now = mkt(), "T1", time.time()
    eng.flow_ts = now
    eng._last_minute.extend([(now - 90, "no", 500), (now - 30, "yes", 30), (now - 5, "no", 10)])
    p = eng._pressure(now)
    assert p["share"] == pytest.approx(.75) and p["trades"] == 2


def test_markets_lists_every_coin_and_survives_a_broken_one(eng):
    eng.market = mkt()
    add_call(eng)
    real = eng.feeds.orderbook

    async def flaky(ticker, *a, **k):
        if ticker.startswith("SOL"):
            raise RuntimeError("down")
        return await real(ticker, *a, **k)
    eng.feeds.orderbook = flaky
    d = asyncio.run(eng.markets_view())
    by = {r["coin"]: r for r in d["rows"]}
    assert set(by) == set(config.COINS) and by["btc"]["bot"]["call"]["side"] == "YES"
    assert "error" in by["sol"] and 0 < by["eth"]["yes_ask"] < 1


# ------------------------------------------------------- the real feeds, with pretend replies from the exchanges
def test_live_feeds_read_coinbase_and_kalshi(eng, monkeypatch):
    import httpx
    from s33k3r.feeds import LiveFeeds
    from s33k3r.markets import Markets
    now, seen = time.time(), []
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731

    def reply(req):
        seen.append(req.url)
        path, q = req.url.path, req.url.params
        if path.endswith("/trades") and "coinbase" in req.url.host:
            return httpx.Response(200, json=[{"trade_id": 9 - i, "time": iso(now - i), "price": str(3200 + i), "size": "0.5"} for i in range(5)])
        if path.endswith("/candles"):
            g, end = int(q["granularity"]), int(now) // int(q["granularity"]) * int(q["granularity"])
            return httpx.Response(200, json=[[end - i * g, 1, 4, 2, 3, 10] for i in range(8)])
        if path.endswith("/ticker"):
            return httpx.Response(200, json={"price": "3201.5"})
        if path.endswith("/orderbook"):
            return httpx.Response(200, json={"orderbook_fp": {"yes_dollars": [["0.55", "10"]], "no_dollars": [["0.42", "10"]]}})
        if path.endswith("/markets"):
            assert q["series_ticker"] == "KXETH15M"
            return httpx.Response(200, json={"markets": [{"ticker": "KXETH15M-X", "open_time": iso(now - 300), "close_time": iso(now + 600), "floor_strike": 3200}]})
        return httpx.Response(404)

    f = LiveFeeds()
    f.http = httpx.AsyncClient(transport=httpx.MockTransport(reply))

    async def go():
        tr = await f.coin_trades("eth", 5)
        assert [t["id"] for t in tr] == [5, 6, 7, 8, 9]
        four = await f.coin_candles("eth", 14400)
        assert all(b["t"] % 14400 == 0 for b in four) and sum(b["v"] for b in four) == 80      # 1-hour candles joined, none twice
        row = await Markets(f).one("eth")
        assert row["yes_ask"] == .58 and row["no_ask"] == .45 and row["strike"] == 3200 and row["price"] == 3201.5
    asyncio.run(go())
    assert all("s33k" not in str(u) for u in seen)


def test_buying_returns_a_receipt_next_to_the_finished_trades(eng, monkeypatch):
    from s33k3r import app
    monkeypatch.setattr(app, "engine", eng)
    eng.market, eng.book, eng.book_ticker, eng.book_ts = mkt(), BOOK, "T1", time.time()
    d = asyncio.run(app.practice_do("buy", {"side": "YES", "dollars": 10}))
    assert d["receipt"]["contracts"] > 0 and d["done"] == [] and len(d["open"]) == 1
    d = asyncio.run(app.practice_do("sell", {"id": d["open"][0]["id"]}))
    assert d["receipt"]["paid"] > 0 and len(d["done"]) == 1


def test_browser_never_mixes_old_and_new_files():
    """After an update every page file must be re-checked, or an old script can run on a new page."""
    from fastapi.testclient import TestClient
    from s33k3r.app import app
    c = TestClient(app)                                  # no `with`: the bot itself doesn't need to start
    for path in ("/", "/static/app.js", "/static/desk.js", "/static/app.css", "/static/desk.css"):
        r = c.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_live_chart_has_second_by_second_buttons():
    from s33k3r.app import STATIC
    page = (STATIC / "app.html").read_text()
    live = page[page.index('data-page="live"'):page.index('data-page="markets"')]
    for secs in (1, 10, 15, 60):
        assert f'data-ctf="{secs}"' in live


def test_main_chart_has_candles_and_line():
    from s33k3r.app import STATIC
    page = (STATIC / "app.html").read_text()
    assert 'data-ctype="candles"' in page and 'data-ctype="line"' in page


def test_the_call_comes_before_the_prices_and_only_once():
    from s33k3r.app import STATIC
    page = (STATIC / "app.html").read_text()
    assert page.count('id="callTitle"') == 1
    assert page.index('id="callTitle"') < page.index('id="tgTarget"') < page.index('id="chart"')


def test_small_text_stays_readable():
    """Nothing under 11px, and the dimmest grey keeps a 4.5 contrast on the panels."""
    import re
    from s33k3r.app import STATIC
    css = (STATIC / "app.css").read_text() + (STATIC / "desk.css").read_text()
    sizes = [float(x) for x in re.findall(r"font(?:-size)?:(?:[^;}]*? )?([0-9.]+)px(?=[ /;}])", css)]
    assert min(s for s in sizes if s) >= 11
    lum = lambda h: sum(w * (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4)
                        for w, v in zip((.2126, .7152, .0722), (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))))
    grey = re.search(r"--text3:#([0-9A-Fa-f]{6})", css)[1]
    assert (lum(grey) + .05) / (lum("0E0B1C") + .05) >= 4.5


def test_candles_are_always_in_order_with_no_repeats(eng):
    """Out-of-order candles left the Ethereum and Solana charts blank."""
    rows = [{"t": t, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1.0} for t in (60, 180, 120, 180, 240)]

    async def jumbled(*_a):
        return rows
    eng.desk.feeds = type("F", (), {"coin_candles": staticmethod(jumbled)})()
    assert [b["t"] for b in asyncio.run(eng.desk.candles("eth", 60))][:4] == [60, 120, 180, 240]


def test_page_knows_when_the_bot_needs_a_restart(monkeypatch):
    from fastapi.testclient import TestClient
    from s33k3r import app as A
    c = TestClient(A.app)
    assert c.get("/api/state").json()["old_code"] is False
    monkeypatch.setattr(A, "RUNNING", "older")
    assert c.get("/api/state").json()["old_code"] is True


def test_scripts_and_styles_carry_a_version():
    import re
    from fastapi.testclient import TestClient
    from s33k3r.app import app
    page = TestClient(app).get("/").text
    links = re.findall(r'"/static/(?:app|desk)\.(?:js|css)(\?v=\w+)?"', page)
    assert len(links) == 4 and all(links) and len(set(links)) == 1
