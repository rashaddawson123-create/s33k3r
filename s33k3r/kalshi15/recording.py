"""Is the recorder still saving prices, how many markets are usable so far, and a phone alert when it stops.

Reads the recorder's database read-only. It never changes what is recorded, the trading rule or a ticket.

The counter uses the edge check's own definition of a usable market (research.tick_lab): settled, with a strike, and at
least one order book price that had a BRTI value to go with it. tests/test_recording.py checks that the two always agree.

The alert has to work when the laptop itself is off, so it can't be sent by the laptop at that moment. Instead the
dashboard leaves a message with ntfy that is due in HOLD_SECS, and keeps replacing it with a later one while recording
is healthy (ntfy calls this a dead man's switch). If the laptop dies, sleeps, goes offline, or the dashboard is closed,
nobody replaces it and ntfy delivers it. If only the recorder stops, the dashboard notices and sends an alert itself.

ntfy.sh allows 250 messages a day without an account. One check-in every CHECKIN_SECS is 144.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

import httpx

from ..spot import journal
from ..store import BOOK_TICK
from . import alerts, assets, auto, golive, market, research

GOAL = golive.MIN_WINDOWS
FRESH_SECS = 60             # prices and BRTI newer than this = recording
CONFIRM_SECS = 180          # stopped for this long before an alert: a short hiccup isn't worth a buzz
CHECKIN_SECS = 600
HOLD_SECS = 1200            # so a dead laptop is reported 10 to 20 minutes after it went quiet
RETRY_SECS = 60
STEP_SECS = 30
RECHECK_SECS = 7200         # a restarted recorder can still fill in up to an hour of BRTI for a finished market
COUNT_TTL = 20
MIN_FOR_PACE = 4            # markets before "days to go" is shown
SEQUENCE = "s33k3r-recording"


def _open(db_path: Path | None = None) -> sqlite3.Connection | None:
    p = Path(db_path or auto._db_path())
    if not p.exists():
        return None
    try:
        return sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return None


# ------------------------------------------------------------------------------------ is it recording
def last_saved(db_path: Path | None = None) -> float | None:
    """When a usable price was last saved: the older of the newest order book price and the newest BRTI value."""
    db = _open(db_path)
    if not db:
        return None
    try:
        t = db.execute(f"SELECT ts, {BOOK_TICK} FROM ticks ORDER BY rowid DESC LIMIT 1").fetchone()
        i = db.execute("SELECT MAX(ts) FROM index_values").fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return min(t[0], i[0]) if t and t[1] and i[0] else None


# ----------------------------------------------------------------------------------- usable markets
def _usable(db: sqlite3.Connection, ticker: str, first_ok: float) -> bool:
    for (ts,) in db.execute(f"SELECT ts FROM ticks WHERE ticker=? AND {BOOK_TICK} AND yes_bid IS NOT NULL AND yes_ask IS "
                            "NOT NULL AND secs_left >= 5 ORDER BY ts", [ticker]):
        at = ts - research.STALE
        if at < first_ok:
            continue
        last = db.execute("SELECT MAX(ts) FROM index_values WHERE ts <= ?", [at]).fetchone()[0]
        if last is not None and at - last <= 5:
            return True
    return False


class Counter:
    """Counts usable markets, looking at each finished market once instead of re-reading every price."""

    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path
        self.done: dict[str, bool] = {}
        self.lock = threading.Lock()
        self.cached: tuple[float, dict] | None = None

    def count(self, now: float | None = None) -> dict:
        now = now or time.time()
        with self.lock:
            if self.cached and 0 <= now - self.cached[0] < COUNT_TTL:
                return self.cached[1]
            out = self._count(now)
            self.cached = (now, out)
            return out

    def _count(self, now: float) -> dict:
        usable, day, start = 0, 0, now
        db = _open(self.db_path)
        if db:
            try:
                # the edge check needs 120 BRTI values before a price counts
                first = db.execute("SELECT ts FROM index_values ORDER BY ts LIMIT 1 OFFSET 119").fetchone()
                wins = db.execute("SELECT ticker, close_ts, strike FROM windows WHERE result IN ('yes','no')").fetchall()
                for ticker, close_ts, strike in wins if first else []:
                    ok = self.done.get(ticker)
                    if ok is None:
                        ok = bool(strike) and _usable(db, ticker, first[0])
                        if ok or now - close_ts > RECHECK_SECS:
                            self.done[ticker] = ok
                    usable += ok
                    day += ok and now - close_ts <= 86400
                    start = min(start, close_ts - 900) if ok else start
            except sqlite3.Error:                      # no recordings yet, or busy: the next look tries again
                if self.cached:
                    return self.cached[1]
                usable, day = 0, 0
            finally:
                db.close()
        left = max(0, GOAL - usable)
        per_day = day / min(1.0, max(now - start, 900) / 86400)      # the first day is judged on the hours it has had
        return {"usable": usable, "goal": GOAL, "left": left, "last_24h": day,
                "days_left": left / per_day if left and day >= MIN_FOR_PACE else None}


# ------------------------------------------------------------------------------------- phone alert
def _path(path: Path | None = None) -> Path:
    return (path or journal.folder()) / "recording_alert.json"


def _load(path: Path | None = None) -> dict:
    p = _path(path)
    s = json.loads(p.read_text()) if p.exists() else {}
    return {"held_until": 0.0, "last_ok": 0.0, "down": False, **s}


def _save(s: dict, path: Path | None = None) -> None:
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(s))
    tmp.replace(p)


def _clock(ts: float) -> str:
    return time.strftime("%a %I:%M %p", time.localtime(ts)).replace(" 0", " ")


async def window_open(http: httpx.AsyncClient | None = None) -> bool:
    """False only when Kalshi answers and has no market open (its maintenance breaks): nothing to record then."""
    own = http is None
    http = http or httpx.AsyncClient(timeout=8, headers={"User-Agent": "s33k3r-kalshi15/0.1 (paper)"})
    try:
        return market.current(await market.open_markets(http, assets.get("btc").series), time.time()) is not None
    except Exception:  # noqa: BLE001  Kalshi didn't answer: can't blame it on a break
        return True
    finally:
        if own:
            await http.aclose()


async def cancel(path: Path | None = None, http: httpx.AsyncClient | None = None, now: float | None = None) -> bool:
    """Take back the message ntfy is holding, so switching alerts off doesn't cause one. True if none is left."""
    s = _load(path)
    if s["held_until"] <= (now or time.time()):
        return True
    try:
        ok = await alerts.withdraw(SEQUENCE, http=http, path=path)
    except httpx.HTTPError:
        ok = False
    if ok:
        _save({**s, "held_until": 0.0}, path)
    return ok


class Watchdog:
    """One `step()` every STEP_SECS while the live dashboard runs."""

    def __init__(self, db_path: Path | None = None, path: Path | None = None, is_open=window_open, http=None):
        self.db_path, self.path, self.is_open, self.http = db_path, path, is_open, http
        self.next_checkin, self.retrying = 0.0, False
        self.stale_since: float | None = None
        self.last_step: float | None = None

    async def _send(self, title: str, body: str, **kw) -> bool:
        try:
            return await alerts.send(title, body, http=self.http, path=self.path, **kw)
        except httpx.HTTPError:
            return False

    async def step(self, now: float | None = None) -> str:
        """Returns what it did, for the tests: off, ok, held, waiting, paused, stopped, down or failed."""
        now = now or time.time()
        slept = self.last_step is not None and now - self.last_step > 3 * STEP_SECS
        self.last_step = now
        if not alerts.settings(self.path)["recording"]:
            self.next_checkin, self.stale_since = 0.0, None
            if _load(self.path)["down"]:
                _save({**_load(self.path), "down": False}, self.path)
            return "off"
        s = _load(self.path)
        if not s["held_until"] and not self.retrying:    # nothing held yet, or alerts were just set up again
            self.next_checkin = 0.0
        saved = last_saved(self.db_path)
        if saved is not None and now - saved <= FRESH_SECS:
            self.stale_since = None
            return await self._healthy(s, now)
        if self.stale_since is None or slept:          # just stopped, just started, or the laptop just woke up
            self.stale_since = now
        if now - self.stale_since < CONFIRM_SECS:
            return "waiting"
        if s["down"]:
            return "down"
        if not await self.is_open():
            return "paused" if await self._check_in(s, now) else "failed"
        since = f"Last price saved {_clock(saved)}. " if saved else ""
        if not await self._send("S33K3R: recording stopped",
                                f"{since}Your laptop is on, but the recorder isn't saving usable prices. Double-click Start "
                                "S33K3R v2 on the Desktop. If its window is still open, check it for an error.",
                                tags="warning"):
            return "failed"                              # still offline? the message ntfy holds covers that
        _save({**s, "down": True}, self.path)
        await cancel(self.path, self.http, now)               # already told: don't send the held one too
        self.next_checkin = 0.0
        return "stopped"

    async def _healthy(self, s: dict, now: float) -> str:
        if s["down"] or 0 < s["held_until"] <= now:      # an alert went out, and it's fixed
            when = f" Check-ins had stopped around {_clock(s['last_ok'])}." if s["last_ok"] else ""
            if not await self._send("S33K3R: recording again", f"Prices are being saved again.{when}",
                                    priority="default", tags="white_check_mark"):
                return "failed"
            s = {**s, "down": False, "held_until": 0.0}
            self.next_checkin = 0.0
        s["last_ok"] = now
        if now < self.next_checkin:
            _save(s, self.path)
            return "ok"
        return "held" if await self._check_in(s, now) else "failed"

    async def _check_in(self, s: dict, now: float) -> bool:
        """Replace the message ntfy is holding with one due later."""
        if now < self.next_checkin:
            return True
        ok = await self._send("S33K3R: recording may have stopped",
                              f"No check-in from your laptop since {_clock(now)}. It may be off, asleep or offline, or v2 was "
                              "closed. Wake it, then double-click Start S33K3R v2 on the Desktop.",
                              tags="warning", sequence=SEQUENCE, delay_secs=HOLD_SECS)
        self.retrying = not ok
        self.next_checkin = now + (CHECKIN_SECS if ok else RETRY_SECS)
        _save({**s, "held_until": now + HOLD_SECS} if ok else s, self.path)
        return ok


def status(counter: Counter, now: float | None = None) -> dict:
    now = now or time.time()
    saved = last_saved(counter.db_path)
    return {**counter.count(now), "last_saved": saved, "recording": saved is not None and now - saved <= FRESH_SECS,
            "alerts_on": alerts.settings()["recording"]}
