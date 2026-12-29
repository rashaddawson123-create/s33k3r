import math
import random
import sqlite3

from s33k3r.moments import Moments

SIG = 0.0005 / math.sqrt(60)          # a normal minute moves 0.05%: $50 on $100,000, so "really past" = $5


def feed():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    return Moments(db)


def snap(now, price, **k):
    return {"now": now, "ticker": "T", "open_ts": 0, "close_ts": 900, "price": price, "strike": 100_000,
            "sigma": SIG, "mid": None, "levels": [], "flow": None, "window": None, "take": None, **k}


def kinds(m):
    return [i["kind"] for i in m.items]


def test_cross_needs_a_real_move_and_counts():
    m = feed()
    for i, p in enumerate((100_010, 100_001, 99_999, 99_997, 100_003)):      # wobbling on the line: silence
        m.observe(snap(100 + i, p))
    assert "cross" not in kinds(m)
    for i, p in enumerate((99_980, 100_020, 99_980)):
        m.observe(snap(200 + 50 * i, p))
    texts = [i["text"] for i in m.items if i["kind"] == "cross"]
    assert texts == ["Price crossed below the target", "Price crossed above the target",
                     "Price crossed below the target, 3rd time this round"]


def test_once_per_round_moments_do_not_repeat_even_after_a_restart():
    m = feed()
    for t in (10, 20, 100, 110, 790, 800):
        m.observe(snap(t, 100_040, window=(840, 720), take=("UP", .52) if t > 90 and t < 200 else None))
    want = ["open", "window", "take", "late"]
    assert kinds(m) == want
    again = Moments(m.db)
    for t in (111, 801):
        again.observe(snap(t, 100_040, window=(840, 720), take=("UP", .52)))
    assert kinds(again) == want
    assert again.items[2]["text"] == "Grade-A call: UP at 52¢"
    assert again.items[3]["text"] == "2 minutes left, price $40 above target"


def test_joining_mid_round_does_not_claim_a_new_round():
    m = feed()
    m.observe(snap(400, 100_040))
    assert kinds(m) == []


def test_level_test_then_break_or_turn_back():
    r = {"price": 100_100, "low": 100_095, "high": 100_105, "side": "resistance", "kind": "level"}
    for end, want in ((100_120, "Broke above resistance at $100,100"), (100_070, "Turned back from resistance at $100,100")):
        m = feed()
        for i, p in enumerate((100_050, 100_098, 100_102, 100_099, end)):
            m.observe(snap(300 + i, p, levels=[r]))
        assert [i["text"] for i in m.items] == ["Testing resistance at $100,100", want]


def test_same_level_moving_a_few_dollars_is_not_news_again():
    m = feed()
    lv = lambda p: {"price": p, "low": p - 5, "high": p + 5, "side": "support", "kind": "level"}  # noqa: E731
    for i, (p, l) in enumerate(((100_030, 100_000), (100_000, 100_000), (99_985, 100_000), (99_996, 99_996), (99_980, 99_996))):
        m.observe(snap(300 + 5 * i, p, strike=None, levels=[lv(l)]))
    assert [i["text"] for i in m.items] == ["Testing support at $100,000", "Broke below support at $100,000"]
    m.observe(snap(900 - 1, 99_996, strike=None, levels=[lv(99_996)]))
    assert len(m.items) == 3                                   # five minutes later it is news again


def test_fast_move_odds_jump_and_heavy_buying():
    m = feed()
    m.observe(snap(300, 100_050, mid=.5, flow=(100, 100, 20)))
    m.observe(snap(360, 100_200, mid=.7, flow=(180, 110, 40)))
    assert [(i["kind"], i["dir"]) for i in m.items] == [("fast", "up"), ("odds", "up"), ("flow", "up")]
    assert "89%" in m.items[2]["text"]
    m.observe(snap(361, 100_201, mid=.7, flow=(180, 110, 40)))
    assert len(m.items) == 3                                   # no repeats while it's still true


def test_first_trade_download_is_not_heavy_buying():
    m = feed()
    m.observe(snap(300, 100_050, flow=(0, 0, 0)))
    m.observe(snap(360, 100_050, flow=(500, 10, 90)))          # the whole round so far, arriving at once
    assert kinds(m) == []


def test_missing_data_is_silent():
    m = feed()
    m.observe(snap(10, None))
    m.observe(snap(11, 100_000, sigma=None))
    m.observe(snap(100, 100_000, strike=None))
    assert kinds(m) == []


def test_settled_text():
    m = feed()
    m.settled(1, "T", "yes", None)
    m.settled(2, "T", "no", -.53)
    assert [i["text"] for i in m.items] == ["Round settled UP", "Round settled DOWN. Bot's call lost −53¢"]


def test_feed_stays_quiet_on_an_ordinary_market():
    rng, m, px, total = random.Random(3), feed(), 100_000.0, 0
    seen = 0
    for rnd in range(40):
        strike = px
        for t in range(0, 900, 2):
            px *= math.exp(rng.gauss(0, SIG * math.sqrt(2)))
            m.observe(snap(rnd * 900 + t, px, ticker=f"R{rnd}", open_ts=rnd * 900, close_ts=rnd * 900 + 900, strike=strike))
        n = m.db.execute("SELECT COUNT(*) FROM moments").fetchone()[0]
        total, seen = n, max(seen, n - total)
    assert total / 40 < 12, total / 40


def test_a_finished_round_settles_and_reaches_the_feed(tmp_path, monkeypatch):
    import asyncio
    import time

    from s33k3r import config, engine as eng
    from s33k3r.feeds import SimFeeds
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(eng, "make_feeds", SimFeeds)
    e, close = eng.Engine(), time.time() - 20
    tk = e.feeds._ticker(close)
    e.feeds._strike = {close: e.feeds.px - 100, close + 900: e.feeds.px}        # the next round has already started
    e.store.upsert_window({"ticker": tk, "open_ts": close - 900, "close_ts": close, "strike": 1.0, "strike_source": "sim"})

    async def one_pass():
        task = asyncio.create_task(e._settle_loop())
        await asyncio.sleep(.2)
        task.cancel()
    asyncio.run(one_pass())
    assert [m["text"] for m in e.state()["moments"]] == ["Round settled UP"]
    e._settled_moment("missing", "yes")                                          # unknown or old rounds stay quiet
    assert len(e.moments.items) == 1
