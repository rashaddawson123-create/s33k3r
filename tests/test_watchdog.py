import asyncio
import sqlite3

import httpx

from s33k3r import config, engine as E, watchdog
from s33k3r.moments import Moments


def test_problems_wait_for_startup_then_name_what_stopped():
    now = 10_000.0
    assert watchdog.problems({}, now, now - 60) == []
    seen = {"prices": now - 5, "Kalshi": now - 500, "trade flow": 0}
    assert watchdog.problems(seen, now, now - 1000) == ["Kalshi", "trade flow"]


def ping(address, bad, status=200, boom=False):
    got = []

    def reply(req):
        got.append((str(req.url), req.content.decode()))
        if boom:
            raise httpx.ConnectError(f"no route to {req.url}")
        return httpx.Response(status)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as c:
            return await watchdog.check_in(c, address, bad)
    return asyncio.run(go()), got


def test_check_in_only_when_healthy():
    assert ping("https://hc-ping.com/abc", []) == (True, [("https://hc-ping.com/abc", "ok")])
    assert ping("https://hc-ping.com/abc", ["Kalshi"])[1] == [("https://hc-ping.com/abc/fail", "Stopped: Kalshi")]
    assert ping("https://other.example/x", ["Kalshi"])[1] == []            # silence is what raises the alert there
    assert ping("https://hc-ping.com/abc", [], status=404)[0] is False
    assert ping("https://hc-ping.com/abc", [], boom=True)[0] is False       # and the error never leaks the address


def test_each_coin_has_its_own_address(monkeypatch):
    monkeypatch.setenv("HEARTBEAT_URL", "https://hc-ping.com/btc")
    assert watchdog.url() == "https://hc-ping.com/btc"
    monkeypatch.setattr(config, "COIN", "eth")
    assert watchdog.url() is None
    monkeypatch.setenv("HEARTBEAT_URL_ETH", "http://not-secure")
    assert watchdog.url() is None


def test_missed_adds_up_the_holes(tmp_path):
    p, now = tmp_path / "t.db", 1_000_000.0
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE ticks (ts REAL)")
    ts = [now - 8 * 86400, now - 7 * 86400 + 3600] + [now - 7 * 86400 + 3600 + 60 * i for i in range(1, 5)]
    db.executemany("INSERT INTO ticks VALUES (?)", [(t,) for t in ts + [ts[-1] + 7200]])
    db.commit()
    got = watchdog.missed(p, now)
    assert got["times"] == 2 and abs(got["hours"] - 3) < .01


def test_address_never_reaches_the_dashboard(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "SIM", True)
    monkeypatch.setenv("HEARTBEAT_URL", "https://hc-ping.com/super-secret")
    st = E.Engine().state()
    assert st["recording"]["on"] is True and "super-secret" not in repr(st)


def test_big_trade_needs_to_be_big_and_new():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    m, now = Moments(db), 1000.0
    t = lambda n, ts=now, side="yes": {"ts": ts, "yes_price": .5, "count": n, "side": side}  # noqa: E731
    m.trade(now, "T", t(5000))                                              # nothing to compare with yet
    for _ in range(300):
        m.trade(now, "T", t(20))
    m.trade(now, "T", t(400))                                               # $200: unusual, still small
    m.trade(now, "T", t(3000, ts=now - 60))                                 # old news
    assert not m.items
    m.trade(now, "T", t(2000, side="no"))
    m.trade(now + 1, "T", t(2500, side="no", ts=now + 1))                   # same side again right away: quiet
    assert [i["text"] for i in m.items] == ["Big DOWN trade: $1,000 at 50¢"]


def test_pages_that_read_the_database_stay_on_the_bots_thread(tmp_path, monkeypatch):
    """Two threads on one SQLite connection gave broken answers, so every page that touches it must be async."""
    import inspect
    from s33k3r import app as A
    for path in ("/api/state", "/api/chart", "/api/calls", "/api/decisions", "/api/proof", "/api/proof.csv", "/api/scans",
                 "/api/history", "/api/practice", "/api/practice/{action}"):
        r = next(r for r in A.app.routes if getattr(r, "path", "") == path)
        assert inspect.iscoroutinefunction(r.endpoint), path
