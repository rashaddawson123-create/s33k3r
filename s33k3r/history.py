"""Download settled KXBTC15M windows and BTC 1-minute candles for backtests.

    python -m s33k3r.history --days 90          # ~8,600 windows
    python -m s33k3r.history --days 7 --no-quotes   # fast: results only, no Kalshi prices

Safe to re-run: it skips what's already saved and only fills gaps.

Kalshi keeps recent markets on the normal endpoints and moves older ones to an
archive (/historical/...); the cutoff between them comes from /historical/cutoff.
This script asks both and merges the results.
"""
from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
import time
from datetime import datetime, timezone

import httpx

from . import config, prices
from .feeds import _num, market_view, parse_ts

CHECKPOINTS = (840, 600, 300, 120, 60)  # seconds left in the window (what the report card grades)
MINUTES = tuple(range(840, 59, -60))     # Kalshi prices saved for every minute (for minute-by-minute tests)

SCHEMA = """
CREATE TABLE IF NOT EXISTS hist_windows (
    ticker TEXT PRIMARY KEY,
    open_ts REAL, close_ts REAL,
    strike REAL, result TEXT,
    quotes_done INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS hist_quotes (
    ticker TEXT, secs_left INTEGER,
    yes_bid REAL, yes_ask REAL, last REAL, volume REAL,
    PRIMARY KEY (ticker, secs_left)
);
CREATE TABLE IF NOT EXISTS btc_1m (
    t INTEGER PRIMARY KEY, o REAL, h REAL, l REAL, c REAL, v REAL
);
"""


def connect(path=None) -> sqlite3.Connection:
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")  # safe to run while the live bot is writing
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    n = fix_price_scale(db)
    if n:
        print(f"Repaired Kalshi prices in {n:,} rounds (they were saved 100× too small).")
    return db


def _ts(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    n = _num(v)
    return n if n is not None else parse_ts(v)


RATE = float(__import__("os").environ.get("S33K3R_KALSHI_RPS", "10"))  # requests a second
WORKERS = 5                # windows downloading at the same time


class Client:
    """Polite HTTP client for Kalshi's public API.

    * at most `concurrency` requests in flight and at most `rate` request starts a second, shared by every
      caller (Kalshi's basic tier allows 20 reads a second; 10 leaves room for the live dashboard);
    * on 429 (too many requests) everyone pauses for Retry-After (or a short backoff) and the rate halves,
      then creeps back up after a run of successes;
    * 5xx and network errors retry with backoff."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, concurrency: int = WORKERS,
                 rate: float | None = None) -> None:
        self.http = httpx.AsyncClient(timeout=20.0, transport=transport,
                                      headers={"User-Agent": "s33k3r/0.5 (history)"})
        self.sem = asyncio.Semaphore(concurrency)
        self.max_rate = rate or RATE
        self.rate = self.max_rate
        self._next = 0.0                    # earliest start time of the next request
        self._lock = asyncio.Lock()
        self._ok = 0
        self.stats = {"requests": 0, "throttled": 0}

    async def _slot(self) -> None:
        async with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + 1.0 / self.rate
        if start > now:
            await asyncio.sleep(start - now)

    def _throttled(self, retry_after: float) -> None:
        self.stats["throttled"] += 1
        self.rate = max(self.rate / 2, 0.5)
        self._ok = 0
        self._next = max(self._next, time.monotonic() + retry_after)

    def _success(self) -> None:
        self._ok += 1
        if self.rate < self.max_rate and self._ok >= 20:
            self.rate = min(self.max_rate, self.rate * 1.25)
            self._ok = 0

    async def get(self, url: str, params: dict | None = None, ok404: bool = False):
        for attempt in range(8):
            async with self.sem:
                await self._slot()
                self.stats["requests"] += 1
                try:
                    r = await self.http.get(url, params=params)
                except httpx.TransportError:
                    r = None
            if r is not None:
                if r.status_code == 404 and ok404:
                    self._success()
                    return None
                if r.status_code < 400:
                    self._success()
                    return r.json()
                if r.status_code == 400:
                    raise ValueError(f"400 from {url}: {r.text[:200]}")
                if r.status_code in (401, 403):
                    raise PermissionError(f"{r.status_code} from {url}")
                if r.status_code == 429:
                    try:
                        wait = float(r.headers.get("retry-after", ""))
                    except ValueError:
                        wait = min(2 ** attempt * 0.5, 10)
                    self._throttled(min(max(wait, 0.5), 30))
                    continue
            await asyncio.sleep(min(2 ** attempt * 0.5, 10))
        raise RuntimeError(f"gave up on {url} {params}")

    async def close(self) -> None:
        await self.http.aclose()


# ----------------------------------------------------------------- windows
async def fetch_cutoff(c: Client) -> float | None:
    try:
        j = await c.get(f"{config.KALSHI_API}/historical/cutoff")
    except Exception:  # noqa: BLE001
        return None
    return _ts(j.get("market_settled_ts")) if j else None


async def _page_markets(c: Client, path: str, params: dict, since: float) -> list[dict]:
    out, cursor = [], None
    while True:
        p = {**params, "limit": 1000}
        if cursor:
            p["cursor"] = cursor
        try:
            j = await c.get(f"{config.KALSHI_API}{path}", p)
        except ValueError:
            # The archive may not accept every filter; fall back to just the series.
            if set(params) - {"series_ticker"}:
                return await _page_markets(c, path, {"series_ticker": params["series_ticker"]}, since)
            raise
        batch = j.get("markets", []) or []
        out += batch
        cursor = j.get("cursor")
        if not cursor or not batch:
            return out


async def fetch_windows(c: Client, since: float, until: float) -> list[dict]:
    """All settled windows of the series that closed in [since, until)."""
    cutoff = await fetch_cutoff(c)
    raw = []
    live_params = {"series_ticker": config.SERIES, "status": "settled",
                   "min_close_ts": int(max(since, cutoff or since)), "max_close_ts": int(until)}
    raw += await _page_markets(c, "/markets", live_params, since)
    if cutoff and cutoff > since:
        hist_params = {"series_ticker": config.SERIES, "min_close_ts": int(since),
                       "max_close_ts": int(min(cutoff, until))}
        raw += await _page_markets(c, "/historical/markets", hist_params, since)

    seen, out = set(), []
    for m in raw:
        v = market_view(m)
        if (v["ticker"] in seen or v["result"] not in ("yes", "no")
                or not v["close_ts"] or not (since <= v["close_ts"] < until)):
            continue
        seen.add(v["ticker"])
        out.append(v)
    out.sort(key=lambda v: v["close_ts"])
    return out


# ------------------------------------------------------------------ quotes
async def fetch_singles(c: Client, ws: list[dict], cutoff: float | None, save, db, report=None,
                        workers: int = WORKERS, commit_every: int = 50) -> int:
    """Windows that need one request each (Kalshi's archive can't batch). `workers` download at once
    through the client's shared rate limit; each is saved (and marked done, so a re-run skips it) as soon
    as it arrives, and the database is committed every `commit_every` windows, so stopping loses little.
    A window that keeps failing is left for the next run. Returns how many windows were handled."""
    q: asyncio.Queue = asyncio.Queue()
    for w in ws:
        q.put_nowait(w)
    handled = 0
    since_commit = 0

    async def worker():
        nonlocal handled, since_commit
        while True:
            try:
                w = q.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                rows = await fetch_quotes(c, w, cutoff)
            except Exception:  # noqa: BLE001  (gave up after retries: try again next run)
                rows = None
            if rows is not None:
                save(w, rows)
                since_commit += 1
                if since_commit >= commit_every:
                    db.commit()
                    since_commit = 0
            handled += 1
            if report and (handled % 25 == 0 or handled == len(ws)):
                report(handled)

    await asyncio.gather(*(worker() for _ in range(max(1, min(workers, len(ws) or 1)))))
    db.commit()
    return handled


BATCH_TICKERS = 50          # Kalshi allows 100 tickers / 10,000 candles per batch request; 50 leaves room


def _close_of(obj, name):
    """A price in dollars. Kalshi sends `<name>_dollars` ("0.5600"), or `<name>` in cents (56) on older
    data, but its archive also sends `<name>` already in dollars (0.56): tell them apart by the value."""
    if not isinstance(obj, dict):
        return None
    v = _num(obj.get(f"{name}_dollars"))
    if v is not None:
        return v
    raw = obj.get(name)
    v = _num(raw)
    if v is None:
        return None
    looks_dollars = (isinstance(raw, str) and "." in raw) or (isinstance(raw, float) and v < 1 and v != int(v))
    return v if looks_dollars else v / 100


def fix_price_scale(db) -> int:
    """Repair rounds saved by the bug that divided dollar prices by 100 again (0.56 → 0.0056).
    A real round never has every price at 1¢ or below (a broken $1.00 became exactly 1¢), so those rounds
    get multiplied back by 100."""
    bad = [r[0] for r in db.execute(
        "SELECT ticker FROM hist_quotes GROUP BY ticker HAVING "
        "MAX(COALESCE(yes_bid,0)) <= 0.0100001 AND MAX(COALESCE(yes_ask,0)) <= 0.0100001 AND "
        "MAX(COALESCE(last,0)) <= 0.0100001 AND MAX(COALESCE(yes_bid,0) + COALESCE(yes_ask,0) + COALESCE(last,0)) > 0")]
    for i in range(0, len(bad), 500):
        chunk = bad[i:i + 500]
        db.execute(f"UPDATE hist_quotes SET yes_bid=yes_bid*100, yes_ask=yes_ask*100, last=last*100 "
                   f"WHERE ticker IN ({','.join('?' * len(chunk))})", chunk)
    db.commit()
    return len(bad)


def quote_rows(w: dict, candles) -> list[tuple]:
    """Kalshi YES bid/ask at each checkpoint, from a window's 1-minute candles."""
    by_end = {}
    for k in candles or []:
        end = _ts(k.get("end_period_ts"))
        if end is not None:
            by_end[int(end)] = k
    rows = []
    for left in MINUTES:
        k = by_end.get(int(w["close_ts"] - left))
        if not k:
            continue
        yb, ya = _close_of(k.get("yes_bid"), "close"), _close_of(k.get("yes_ask"), "close")
        last = _close_of(k.get("price"), "close")
        rows.append((w["ticker"], left, yb, ya if ya and ya > 0 else None, last,
                     _num(k.get("volume_fp") or k.get("volume"))))
    return rows


async def fetch_quotes(c: Client, w: dict, cutoff: float | None) -> list[tuple]:
    """One window at a time (the only way for windows in Kalshi's historical archive)."""
    archived = cutoff is not None and w["close_ts"] < cutoff
    path = (f"/historical/markets/{w['ticker']}/candlesticks" if archived
            else f"/series/{config.SERIES}/markets/{w['ticker']}/candlesticks")
    j = await c.get(f"{config.KALSHI_API}{path}",
                    {"start_ts": int(w["open_ts"]), "end_ts": int(w["close_ts"]), "period_interval": 1},
                    ok404=True)
    return quote_rows(w, (j or {}).get("candlesticks"))


async def fetch_quotes_batch(c: Client, ws: list[dict]) -> dict[str, list[tuple]]:
    """Up to BATCH_TICKERS recent windows in one request (GET /markets/candlesticks)."""
    j = await c.get(f"{config.KALSHI_API}/markets/candlesticks",
                    {"market_tickers": ",".join(w["ticker"] for w in ws),
                     "start_ts": int(min(w["open_ts"] for w in ws)),
                     "end_ts": int(max(w["close_ts"] for w in ws)), "period_interval": 1})
    got = {m.get("market_ticker") or m.get("ticker"): m.get("candlesticks") for m in (j or {}).get("markets") or []}
    return {w["ticker"]: quote_rows(w, got.get(w["ticker"])) for w in ws}


# --------------------------------------------------------------------- btc
async def fetch_btc(c: Client, since: float, until: float, have: set[int]) -> list[tuple]:
    """1-minute candles for the coin, from the first price source that has them.
    (Name kept from the BTC-only days; works for every coin.)"""
    gaps, t = [], int(since // 60 * 60)
    step = 1440 * 60                                     # check one day at a time for missing minutes
    while t < until:
        day = range(t, min(t + step, int(until)), 60)
        if any(m not in have for m in day):
            gaps.append((t, min(t + step - 60, int(until))))
        t += step
    out: list[tuple] = []
    used = None
    for i in range(0, len(gaps), 8):
        batch = gaps[i:i + 8]
        res = await asyncio.gather(*(prices.candles_range(c.http, s, e) for s, e in batch))
        for name, bars in res:
            used = used or name
            out += [(int(b["t"]), b["o"], b["h"], b["l"], b["c"], b["v"]) for b in bars]
        progress("price candles", min(i + 8, len(gaps)), len(gaps))
    if gaps and not out:
        print(f"  No price history found for {config.COIN.upper()} from any source "
              f"({', '.join(n for n, _ in config.SYMBOLS.get('candles', []))}).")
    elif used and used != "coinbase":
        print(f"  prices from {used}")
    return out


# -------------------------------------------------------------------- main
def progress(label: str, done: int, total: int) -> None:
    if total:
        sys.stdout.write(f"\r  {label}: {done}/{total} ({done / total:.0%})   ")
        sys.stdout.flush()
        if done >= total:
            sys.stdout.write("\n")


async def run(days: float, quotes: bool = True, transport=None, db_path=None,
              now: float | None = None, warmup: float = 7200) -> dict:
    """`warmup` = extra seconds of price candles before the first window (the Kalshi backtest asks for
    ~42 days so the 1H 50 EMA / 4H 200 EMA trend rule has the same history the live check has)."""
    now = now or time.time()
    since, until = now - days * 86400, now
    db = connect(db_path)
    c = Client(transport)
    try:
        print(f"Kalshi {config.SERIES}: settled windows from the last {days:g} days…")
        cutoff = await fetch_cutoff(c)
        windows = await fetch_windows(c, since, until)
        db.executemany(
            """INSERT INTO hist_windows (ticker, open_ts, close_ts, strike, result) VALUES (?,?,?,?,?)
               ON CONFLICT(ticker) DO UPDATE SET strike=excluded.strike, result=excluded.result""",
            [(w["ticker"], w["open_ts"], w["close_ts"], w["floor_strike"], w["result"]) for w in windows])
        db.commit()
        print(f"  {len(windows)} windows saved")
        if not windows:
            print(f"  No settled {config.SERIES} windows found. If this coin's series has a different "
                  "name on Kalshi, set S33K3R_SERIES=<name>.")

        if quotes:
            todo = [dict(r) for r in db.execute(
                "SELECT * FROM hist_windows WHERE quotes_done=0 AND close_ts>=? ORDER BY close_ts",
                [since])]
            print(f"Kalshi prices for {len(todo)} windows (1-min candles)…")
            recent = [w for w in todo if cutoff is None or w["close_ts"] >= cutoff]
            archived = [w for w in todo if not (cutoff is None or w["close_ts"] >= cutoff)]
            done = 0

            def save(w, rows):
                db.executemany("INSERT OR REPLACE INTO hist_quotes VALUES (?,?,?,?,?,?)", rows)
                db.execute("UPDATE hist_windows SET quotes_done=1 WHERE ticker=?", [w["ticker"]])

            # recent windows: many per request; anything the batch didn't cover goes one at a time below
            single = list(archived)
            chunks = [recent[i:i + BATCH_TICKERS] for i in range(0, len(recent), BATCH_TICKERS)]
            batch_ok = True
            for i in range(0, len(chunks), 5):
                group = chunks[i:i + 5]
                if not batch_ok:
                    single += [w for ch in group for w in ch]
                    continue
                results = await asyncio.gather(*(fetch_quotes_batch(c, ch) for ch in group),
                                               return_exceptions=True)
                for ch, res in zip(group, results):
                    if isinstance(res, Exception):
                        batch_ok = False                      # Kalshi refused batching: fall back for the rest
                        single += ch
                        continue
                    for w in ch:
                        if res.get(w["ticker"]):
                            save(w, res[w["ticker"]])
                            done += 1
                        else:
                            single.append(w)
                db.commit()
                progress("windows", done, len(todo))
            if not batch_ok:
                print("\n  (batch download not allowed here; using one window at a time)")

            single.sort(key=lambda w: w["close_ts"])
            if len(single) > 200:
                print(f"\n  {len(single):,} archived windows need one request each: {WORKERS} at a time, about "
                      f"{c.rate:g} a second (≈ {len(single) / c.rate / 60:.0f} min). Safe to stop with Ctrl-C: "
                      "a re-run picks up where it left off.")
            done += await fetch_singles(c, single, cutoff, save, db, lambda n: progress("windows", done + n, len(todo)))
            if todo and done < len(todo):
                progress("windows", len(todo), len(todo))

        print(f"{config.COIN.upper()} 1-minute candles…")
        # Only fetch prices for the stretch that actually has Kalshi windows (with --all or a long
        # --days, the market may be younger than the range asked for).
        first = db.execute("SELECT MIN(open_ts) FROM hist_windows WHERE close_ts>=?", [since]).fetchone()[0]
        start = (max(since, first) if first else since) - warmup   # extra history for volatility / trend lookback
        if first and first > since + 86400:
            print(f"  Kalshi's history for {config.SERIES} starts "
                  f"{datetime.fromtimestamp(first):%b %d, %Y}; downloading prices from there.")
        have = {r[0] for r in db.execute("SELECT t FROM btc_1m WHERE t>=?", [int(start)])}
        rows = await fetch_btc(c, start, until, have)
        db.executemany("INSERT OR REPLACE INTO btc_1m VALUES (?,?,?,?,?,?)", rows)
        db.commit()
        n_btc = db.execute("SELECT COUNT(*) FROM btc_1m").fetchone()[0]
        n_w = db.execute("SELECT COUNT(*) FROM hist_windows").fetchone()[0]
        n_q = db.execute("SELECT COUNT(DISTINCT ticker) FROM hist_quotes").fetchone()[0]
        print(f"Done. {n_w} windows ({n_q} with Kalshi prices), {n_btc:,} price minutes in {db_path or config.DB_PATH}")
        print(f"Next: python -m s33k3r.report --coin {config.COIN}")
        return {"windows": n_w, "quoted": n_q, "btc_minutes": n_btc}
    finally:
        await c.close()
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--coin", default=config.COIN, choices=list(config.COINS), help="which coin (default btc)")
    ap.add_argument("--days", type=float, default=30, help="how far back (default 30)")
    ap.add_argument("--all", action="store_true", help="everything Kalshi has for this series")
    ap.add_argument("--no-quotes", action="store_true", help="skip Kalshi prices (much faster)")
    a = ap.parse_args()
    config.use_coin(a.coin)
    asyncio.run(run(3650 if a.all else a.days, quotes=not a.no_quotes))


if __name__ == "__main__":
    main()
