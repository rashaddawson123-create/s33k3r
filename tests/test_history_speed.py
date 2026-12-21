"""The Kalshi downloader: shared rate limit, 429 handling, several windows at once, resumable cache."""
import asyncio
import time

import httpx

from s33k3r import history


def _ws(n, close0=1_700_000_100):
    return [{"ticker": f"KXBTC15M-T-{close0 + 900 * i}", "open_ts": close0 + 900 * i - 900,
             "close_ts": close0 + 900 * i} for i in range(n)]


def _candles(req):
    e = int(req.url.params["end_ts"])
    return {"candlesticks": [{"end_period_ts": e - 60, "yes_bid": {"close_dollars": "0.40"},
                              "yes_ask": {"close_dollars": "0.42"}, "price": {"close_dollars": "0.41"}}]}


def test_rate_limit_spaces_requests():
    async def go():
        c = history.Client(httpx.MockTransport(lambda r: httpx.Response(200, json={})), concurrency=5, rate=50)
        t = time.monotonic()
        await asyncio.gather(*(c.get("https://x/a") for _ in range(20)))
        dt = time.monotonic() - t
        await c.close()
        return dt
    assert asyncio.run(go()) >= 19 / 50 * 0.9          # 20 starts at 50/s ≈ 0.38 s, however many run at once


def test_429_pauses_halves_rate_and_retries():
    seen = []

    def handler(req):
        seen.append(time.monotonic())
        if len(seen) == 1:
            return httpx.Response(429, headers={"retry-after": "0.3"})
        return httpx.Response(200, json={"ok": True})

    async def go():
        c = history.Client(httpx.MockTransport(handler), rate=100)
        j = await c.get("https://x/a")
        await c.close()
        return j, c
    j, c = asyncio.run(go())
    assert j == {"ok": True} and c.stats["throttled"] == 1 and c.rate == 50
    assert seen[1] - seen[0] >= 0.29                    # waited for Retry-After


def test_rate_recovers_after_successes():
    c = history.Client(httpx.MockTransport(lambda r: httpx.Response(200, json={})), rate=8)
    c._throttled(0)
    assert c.rate == 4
    for _ in range(100):
        c._success()
    assert c.rate == 8


def test_singles_run_concurrently_save_as_they_go_and_resume(tmp_path):
    db = history.connect(tmp_path / "h.db")
    ws = _ws(40)
    db.executemany("INSERT INTO hist_windows (ticker, open_ts, close_ts, strike, result) VALUES (?,?,?,?,?)",
                   [(w["ticker"], w["open_ts"], w["close_ts"], 1.0, "yes") for w in ws])
    flaky = {ws[3]["ticker"]}
    live = {"now": 0, "max": 0}

    async def handler(req):
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        await asyncio.sleep(0.01)
        live["now"] -= 1
        if any(t in str(req.url) for t in flaky):
            return httpx.Response(500)
        return httpx.Response(200, json=_candles(req))

    def save(w, rows):
        db.executemany("INSERT OR REPLACE INTO hist_quotes VALUES (?,?,?,?,?,?)", rows)
        db.execute("UPDATE hist_windows SET quotes_done=1 WHERE ticker=?", [w["ticker"]])

    async def go(todo):
        c = history.Client(httpx.MockTransport(handler), rate=10_000)
        orig = asyncio.sleep

        async def fast_sleep(s):                          # skip the retry backoff for the flaky window
            await orig(0)
        history.asyncio.sleep = fast_sleep
        try:
            n = await history.fetch_singles(c, todo, None, save, db, workers=5, commit_every=7)
        finally:
            history.asyncio.sleep = orig
            await c.close()
        return n

    assert asyncio.run(go(ws)) == 40
    assert 2 <= live["max"] <= 5                          # several at once, never more than 5
    done = {r[0] for r in db.execute("SELECT ticker FROM hist_windows WHERE quotes_done=1")}
    assert len(done) == 39 and ws[3]["ticker"] not in done          # the failing one is left for next run
    flaky.clear()
    todo = [w for w in ws if w["ticker"] not in done]
    assert asyncio.run(go(todo)) == 1
    assert db.execute("SELECT COUNT(*) FROM hist_windows WHERE quotes_done=1").fetchone()[0] == 40
