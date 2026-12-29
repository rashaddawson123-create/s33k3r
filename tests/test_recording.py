"""Recording status, the usable-market counter and the 'recording stopped' phone alert. All offline."""
import asyncio
import random
import sqlite3
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from s33k3r.kalshi15 import alerts, auto, golive, recording, research
from s33k3r.kalshi15.__main__ import main
from s33k3r.spot import journal, web
from s33k3r.store import Store

NOW = 1_798_000_000.0
BOOK = '{"quotes": "book"}'


@pytest.fixture(autouse=True)
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("S33K3R_SPOT_DIR", str(tmp_path / "spot"))
    monkeypatch.delenv("S33K3R_NTFY_TOPIC", raising=False)
    monkeypatch.setattr(auto, "_db_path", lambda: tmp_path / "s33k3r.db")
    return tmp_path


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "s33k3r.db")


def tick(s, ts, ticker="T1", left=400, bid=0.5, ask=0.52, ind=BOOK):
    s.db.execute("INSERT INTO ticks (ts, ticker, secs_left, yes_bid, yes_ask, ind) VALUES (?,?,?,?,?,?)", [ts, ticker, left, bid, ask, ind])


def save_price(s, ts, ind=BOOK):
    tick(s, ts, ind=ind)
    s.add_index([(ts, 100_000.0)])


# --------------------------------------------------------------------------------------- the counter
@pytest.mark.parametrize("seed", range(25))
def test_counter_always_agrees_with_the_edge_check(store, seed):
    """Random mess: gaps in BRTI and prices, late-price ticks, missing quotes, strikes and results."""
    r = random.Random(seed)
    t0 = NOW - 40 * 900
    for k in range(40):
        op = t0 + k * 900
        store.db.execute("INSERT INTO windows (ticker, open_ts, close_ts, strike, result) VALUES (?,?,?,?,?)",
                         [f"W{k}", op, op + 900, r.choice([100_000, 100_000, 100_000, None, 0]), r.choice(["yes", "no", "yes", "no", ""])])
        a, b = sorted(r.uniform(0, 900) for _ in range(2))
        if r.random() < 0.7:
            store.add_index([(op + x, 100_000 + r.uniform(-50, 50)) for x in range(int(a), int(b), r.choice([1, 3, 9]))])
        for _ in range(r.choice([0, 1, 2, 6])):
            x = r.uniform(0, 900)
            tick(store, op + x, f"W{k}", r.choice([900 - x, 900 - x, 3, 0, None]), r.choice([.5, .5, .5, None]), r.choice([.52, .52, None]), r.choice([BOOK, BOOK, BOOK, "{}"]))
    store.db.commit()
    c = recording.Counter()
    want = research.tick_lab(store.db)["windows"]
    assert c.count(NOW)["usable"] == want
    assert c.count(NOW + 10_000)["usable"] == want              # and again from what it remembered


def test_counter_goal_pace_and_late_backfill(store):
    c = recording.Counter()
    assert c.count(NOW)["usable"] == 0 and c.count(NOW)["goal"] == golive.MIN_WINDOWS == 300
    store.db.execute("INSERT INTO windows (ticker, open_ts, close_ts, strike, result) VALUES ('T1',?,?,100000,'yes')", [NOW - 900, NOW])
    tick(store, NOW - 300)
    store.db.commit()
    assert c.count(NOW + 60)["usable"] == 0                     # no BRTI for it yet
    store.add_index([(NOW - 900 + i, 100_000.0) for i in range(900)])         # a restarted recorder fills in the last hour
    d = c.count(NOW + 120)
    assert (d["usable"], d["left"], d["last_24h"], d["days_left"]) == (1, 299, 1, None)
    assert c.count(NOW + 90_000)["last_24h"] == 0


def test_pace_on_the_first_day_uses_the_hours_so_far(store):
    store.add_index([(NOW - 3600 + i, 100_000.0) for i in range(3600)])
    for k in range(4):                                          # one hour in, nothing missed: 96 a day
        op = NOW - 3600 + k * 900
        store.db.execute("INSERT INTO windows (ticker, open_ts, close_ts, strike, result) VALUES (?,?,?,100000,'yes')", [f"W{k}", op, op + 900])
        tick(store, op + 500, f"W{k}")
    store.db.commit()
    assert recording.Counter().count(NOW)["days_left"] == pytest.approx(296 / 96)


def test_counter_without_recordings(tmp_path):
    assert recording.Counter().count(NOW)["usable"] == 0 and recording.last_saved() is None
    sqlite3.connect(tmp_path / "s33k3r.db").close()                            # a database with no tables yet
    assert recording.Counter().count(NOW)["usable"] == 0 and recording.last_saved() is None


def test_recording_needs_order_book_prices_and_brti(store):
    save_price(store, NOW)
    assert recording.last_saved() == NOW
    tick(store, NOW + 50)
    store.db.commit()
    assert recording.last_saved() == NOW                        # BRTI stopped: not usable, so not "recording"
    save_price(store, NOW + 60, ind="{}")
    assert recording.last_saved() is None                       # a recorder from before the price fix


# ----------------------------------------------------------------------------------------- the alert
class Ntfy:
    """What a phone would get: holds delayed messages, replaces them by sequence, delivers them when due."""

    def __init__(self):
        self.now, self.held, self.phone, self.posts, self.up = NOW, {}, [], 0, True

    def client(self):
        def handle(req):
            if not self.up:
                raise httpx.ConnectError("offline")
            if req.method == "DELETE":
                self.held.pop(req.url.path.rsplit("/", 1)[1], None)
                return httpx.Response(200)
            self.posts += 1
            msg = req.headers["Title"].removeprefix("S33K3R: ")
            if "Delay" in req.headers:
                self.held[req.headers["X-Sequence-ID"]] = (self.now + int(req.headers["Delay"][:-1]), msg)
            else:
                self.phone.append((self.now - NOW, msg))
            return httpx.Response(200)
        return httpx.AsyncClient(transport=httpx.MockTransport(handle))

    def deliver(self):
        for k, (due, msg) in list(self.held.items()):
            if due <= self.now:
                self.phone.append((due - NOW, msg))
                del self.held[k]


def simulate(store, minutes, recorder=lambda m: True, laptop=lambda m: True, online=lambda m: True, kalshi=lambda m: True):
    """Run the watchdog in 30-second steps; each function says whether that part is working at minute m."""
    n = Ntfy()

    async def go():
        async def is_open():
            return kalshi((n.now - NOW) / 60)
        dog = recording.Watchdog(is_open=is_open, http=n.client())
        for i in range(int(minutes * 2)):
            m, n.now = i / 2, NOW + i * 30
            n.up = online(m)
            n.deliver()
            if laptop(m):
                if recorder(m) and kalshi(m):
                    save_price(store, n.now)
                await dog.step(n.now)
    asyncio.run(go())
    return n


STOPPED, MAYBE, BACK = "recording stopped", "recording may have stopped", "recording again"


@pytest.fixture
def on():
    return alerts.setup("s33k3r-test")


def test_quiet_while_recording_and_under_the_daily_limit(store, on):
    n = simulate(store, 24 * 60)
    assert n.phone == [] and len(n.held) == 1 and n.posts <= 150


def test_a_dead_laptop_is_reported_without_it(store, on):
    n = simulate(store, 180, laptop=lambda m: m < 47 or m >= 120)
    assert [x[1] for x in n.phone] == [MAYBE, BACK]
    assert 10 <= n.phone[0][0] / 60 - 47 <= 20 and n.phone[1][0] / 60 == 120


def test_a_stopped_recorder_is_reported_once_by_the_dashboard(store, on):
    n = simulate(store, 180, recorder=lambda m: m < 30 or m >= 100)
    assert [x[1] for x in n.phone] == [STOPPED, BACK] and n.phone[0][0] / 60 - 30 <= 5


def test_short_hiccups_and_kalshi_breaks_are_quiet(store, on):
    assert simulate(store, 90, recorder=lambda m: not 30 <= m < 33).phone == []


def test_kalshi_break_is_quiet(store, on):
    assert simulate(store, 240, kalshi=lambda m: not 30 <= m < 150).phone == []


def test_recorder_dead_after_a_kalshi_break_is_reported(store, on):
    n = simulate(store, 240, kalshi=lambda m: not 30 <= m < 90, recorder=lambda m: m < 60)
    assert [x[1] for x in n.phone] == [STOPPED] and n.phone[0][0] / 60 >= 90


def test_no_internet_is_reported_by_ntfy(store, on):
    n = simulate(store, 120, online=lambda m: not 20 <= m < 60, recorder=lambda m: not 20 <= m < 60)
    assert [x[1] for x in n.phone] == [MAYBE, BACK]


def test_waking_up_is_not_a_stopped_recorder(store, on):
    n = simulate(store, 60, laptop=lambda m: not 20 <= m < 25, recorder=lambda m: not 20 <= m < 26)
    assert n.phone == []


def test_off_means_off_and_takes_back_the_held_message(store):
    n = simulate(store, 30, recorder=lambda m: m < 5)
    assert n.posts == 0
    alerts.setup("s33k3r-test")
    n = simulate(store, 5)
    assert len(n.held) == 1
    recording._save({**recording._load(), "held_until": time.time() + 600})
    assert asyncio.run(recording.cancel(http=n.client())) and n.held == {} and recording._load()["held_until"] == 0
    assert asyncio.run(recording.cancel(http=None))             # nothing held: doesn't even ask


def test_new_topic_is_protected_right_away(store, on):
    n = Ntfy()

    async def go():
        dog = recording.Watchdog(http=n.client())
        save_price(store, NOW)
        assert await dog.step(NOW) == "held" and await dog.step(NOW + 30) == "ok"
        recording._save({**recording._load(), "held_until": 0.0})             # what `alerts --setup` leaves behind
        assert await dog.step(NOW + 60) == "held"
    asyncio.run(go())


def test_recording_only_setup(capsys):
    assert main(["alerts", "--setup", "--recording-only"]) == 0 and "only when recording stops" in capsys.readouterr().out
    s = alerts.settings()
    assert s["recording"] and not s["buys"]
    assert main(["alerts", "--off"]) == 0 and not alerts.settings()["recording"]


# ------------------------------------------------------------------------------------ dashboard, stats
def test_dashboard_routes(store):
    save_price(store, time.time())
    c = TestClient(web.create_app(sim=True))
    d = c.get("/api/kalshi/recording").json()
    assert d["recording"] and d["goal"] == 300 and d["alerts_on"] is False
    assert 'id="recCount"' in c.get("/").text


def test_old_late_price_tickets_are_left_out_of_every_stat(capsys):
    for i in range(5):
        journal.log("yes", 0, True, -1, None, "", pnl_usd=-10, source=journal.LATE_SOURCE, ticker=f"OLD{i}")
    s = journal.stats()
    assert s["late"] == 5 and s["trades"] == s["pnl"] == s["worst_streak"] == s["kalshi"]["trades"] == 0 and s["win_rate"] is None
    journal.log("yes", 0, True, 0.5, None, "", pnl_usd=5, source=journal.AUTO_SOURCE, ticker="NEW")
    s = journal.stats()
    assert (s["trades"], s["win_rate"], s["pnl"], s["late"], s["profitable_rule_followed"]) == (1, 1.0, 5, 5, 1)
    assert len(journal.rows()) == 6
    from s33k3r.spot.__main__ import main as spot
    assert spot(["journal"]) == 0 and "Not counted: 5 older" in capsys.readouterr().out
