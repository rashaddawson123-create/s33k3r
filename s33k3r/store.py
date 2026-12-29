"""SQLite recorder. Every tick and every window is saved so later phases
(the call record, backtests, training) can use real data we collected ourselves."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS ticks (
    ts REAL NOT NULL,
    ticker TEXT,
    secs_left REAL,
    btc REAL,
    btc_sources TEXT,
    strike REAL,
    sigma REAL,
    p_fair REAL,
    yes_bid REAL, yes_ask REAL, no_bid REAL, no_ask REAL,
    yes_ask_size REAL, no_ask_size REAL,
    edge_yes REAL, edge_no REAL,
    signal TEXT,
    ind TEXT
);
CREATE INDEX IF NOT EXISTS ticks_ticker ON ticks(ticker, ts);
CREATE INDEX IF NOT EXISTS ticks_ts ON ticks(ts);         -- the chart reads recent odds every few seconds

CREATE TABLE IF NOT EXISTS orderbook (
    ts REAL NOT NULL, ticker TEXT, secs_left REAL,
    yes TEXT, no TEXT,                -- JSON [[price, qty], …], best bid first
    yes_depth REAL, no_depth REAL     -- contracts in the levels saved
);
CREATE INDEX IF NOT EXISTS orderbook_ticker ON orderbook(ticker, ts);

-- buyer/seller trade flow, cumulative over each window (live-only; history has no tick-by-tick book)
CREATE TABLE IF NOT EXISTS flow (
    ts REAL NOT NULL, ticker TEXT, secs_left REAL,
    yes_vol REAL, no_vol REAL,        -- contracts the taker bought YES / bought NO, so far this window
    trades INTEGER, last_price REAL
);
CREATE INDEX IF NOT EXISTS flow_ticker ON flow(ticker, ts);

-- the CF Benchmarks index Kalshi settles on (BRTI for BTC), about one value per second, while the bot runs
CREATE TABLE IF NOT EXISTS index_values (
    ts REAL PRIMARY KEY, value REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS scans (
    ts REAL NOT NULL, ticker TEXT, secs_left REAL,
    strategy TEXT, signal TEXT, reason TEXT
);
CREATE INDEX IF NOT EXISTS scans_ts ON scans(ts);

CREATE TABLE IF NOT EXISTS windows (
    ticker TEXT PRIMARY KEY,
    open_ts REAL, close_ts REAL,
    strike REAL, strike_source TEXT,
    p_5m REAL, mkt_5m REAL,
    p_1m REAL, mkt_1m REAL,
    signals INTEGER DEFAULT 0,
    result TEXT DEFAULT ''
);
"""


def _reason_kind(reason: str) -> str:
    """Group reasons with different numbers into one kind ('moved +0.05%, needs ≥ 0.12%' → 'move too small')."""
    r = reason.lower()
    for needle, kind in (("moved", "move too small"), ("other side of the start", "wrong side of start"),
                         ("went the other way", "last minutes disagree"), ("outside its time", "outside time window"),
                         ("estimate", "start price estimated"), ("spread", "spread too wide"),
                         ("outside", "price out of range"), ("already", "side balance"), ("rsi", "RSI filter"),
                         ("trend", "trend filter"), ("blend not used", "blend not passed"),
                         ("enough edge", "not enough edge"), ("missing or old", "stale data")):
        if needle in r:
            return kind
    return reason or "other"


# Ticks recorded with order book prices carry this in `ind`. Earlier ones used Kalshi's market list, which ran late.
BOOK_TICK = "instr(ind, '\"quotes\": \"book\"') > 0"


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")  # lets the downloader and live bot share the file
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(ticks)")}
        if "ind" not in cols:  # databases made by v0.1
            self.db.execute("ALTER TABLE ticks ADD COLUMN ind TEXT")
        self.db.commit()

    def add_tick(self, t: dict) -> None:
        self.db.execute(
            """INSERT INTO ticks VALUES (:ts,:ticker,:secs_left,:btc,:btc_sources,:strike,:sigma,
               :p_fair,:yes_bid,:yes_ask,:no_bid,:no_ask,:yes_ask_size,:no_ask_size,
               :edge_yes,:edge_no,:signal,:ind)""",
            {**t, "btc_sources": json.dumps(t.get("btc_sources") or {}),
             "ind": json.dumps(t.get("ind") or {})})
        self.db.commit()

    def add_book(self, ts: float, ticker: str, secs_left: float, book: dict) -> None:
        self.db.execute("INSERT INTO orderbook VALUES (?,?,?,?,?,?,?)",
                        [ts, ticker, secs_left, json.dumps(book["yes"]), json.dumps(book["no"]),
                         sum(q for _, q in book["yes"]), sum(q for _, q in book["no"])])
        self.db.commit()

    def add_flow(self, ts: float, ticker: str, secs_left: float,
                 yes_vol: float, no_vol: float, trades: int, last_price: float | None) -> None:
        self.db.execute("INSERT INTO flow VALUES (?,?,?,?,?,?,?)",
                        [ts, ticker, secs_left, yes_vol, no_vol, trades, last_price])
        self.db.commit()

    def flow_rows(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM flow").fetchone()[0]

    def add_index(self, points) -> int:
        """Save settlement-index values (ts, value); already-saved times are skipped."""
        cur = self.db.executemany("INSERT OR IGNORE INTO index_values VALUES (?,?)", list(points))
        self.db.commit()
        return cur.rowcount

    def index_rows(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(rowid), 0) FROM index_values").fetchone()[0]   # fast count

    def index_between(self, a: float, b: float) -> list[tuple[float, float]]:
        return [tuple(r) for r in self.db.execute(
            "SELECT ts, value FROM index_values WHERE ts >= ? AND ts < ? ORDER BY ts", [a, b])]

    def add_scan(self, ts, ticker, secs_left, strategy, signal, reason) -> None:
        self.db.execute("INSERT INTO scans VALUES (?,?,?,?,?,?)", [ts, ticker, secs_left, strategy, signal, reason])
        self.db.commit()

    def scans(self, limit: int = 100, strategy: str | None = None) -> list[dict]:
        q, a = "SELECT * FROM scans", []
        if strategy:
            q, a = q + " WHERE strategy=?", [strategy]
        return [dict(r) for r in self.db.execute(q + " ORDER BY ts DESC LIMIT ?", a + [limit])]

    def block_reasons(self, since: float, strategy: str | None = None) -> list[dict]:
        """Most common reasons a strategy didn't trade, since `since` (first reason of each row)."""
        q, a = "SELECT strategy, reason FROM scans WHERE ts>=? AND signal NOT IN ('YES','NO')", [since]
        if strategy:
            q, a = q + " AND strategy=?", a + [strategy]
        counts: dict[tuple, int] = {}
        for r in self.db.execute(q, a):
            reason = (r["reason"] or "").split(";")[0]
            key = (r["strategy"], _reason_kind(reason))
            counts[key] = counts.get(key, 0) + 1
        tot: dict[str, int] = {}
        for (sid, _), n in counts.items():
            tot[sid] = tot.get(sid, 0) + n
        return sorted(({"strategy": sid, "reason": k, "n": n, "share": n / tot[sid]}
                       for (sid, k), n in counts.items()), key=lambda x: -x["n"])

    def book_rows(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM orderbook").fetchone()[0]

    def upsert_window(self, w: dict) -> None:
        cols = ["ticker", "open_ts", "close_ts", "strike", "strike_source"]
        self.db.execute(
            f"""INSERT INTO windows ({",".join(cols)}) VALUES ({",".join("?" * len(cols))})
                ON CONFLICT(ticker) DO UPDATE SET strike=excluded.strike,
                strike_source=excluded.strike_source""",
            [w.get(c) for c in cols])
        self.db.commit()

    def set_window(self, ticker: str, **fields) -> None:
        if not fields:
            return
        sets = ",".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE windows SET {sets} WHERE ticker=?", [*fields.values(), ticker])
        self.db.commit()

    def bump_signals(self, ticker: str) -> None:
        self.db.execute("UPDATE windows SET signals=signals+1 WHERE ticker=?", [ticker])
        self.db.commit()

    def unsettled(self, before_ts: float) -> list[str]:
        rows = self.db.execute(
            "SELECT ticker FROM windows WHERE result='' AND close_ts < ? ORDER BY close_ts DESC LIMIT 20",
            [before_ts]).fetchall()
        return [r["ticker"] for r in rows]

    def recent_windows(self, n: int = 12) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM windows ORDER BY close_ts DESC LIMIT ?", [n]).fetchall()
        return [dict(r) for r in rows]

    def prev_results(self, open_ts: float, n: int = 8) -> list[str]:
        """Settled results of the windows right before one opening at open_ts, oldest first.
        Stops at the first gap or unsettled window (live record first, then downloaded history)."""
        by_close: dict[float, str] = {}
        tables = ["windows", "hist_windows"]
        for tbl in tables:
            try:
                for r in self.db.execute(f"SELECT close_ts, result FROM {tbl} WHERE close_ts <= ? AND "
                                         f"close_ts > ? ORDER BY close_ts DESC", [open_ts + 1, open_ts - 900 * n - 1]):
                    if r["result"] in ("yes", "no"):
                        by_close.setdefault(round(r["close_ts"]), r["result"])
            except Exception:  # noqa: BLE001  (no history table yet)
                continue
        out, t = [], round(open_ts)
        while len(out) < n and t in by_close:
            out.append(by_close[t])
            t -= 900
        return list(reversed(out))

    def minute_odds(self, since_ts: float) -> list[dict]:
        """Last recorded Kalshi YES mid and our chance in each minute (for the chart)."""
        rows = self.db.execute(
            """SELECT ts, ticker, yes_bid, yes_ask, p_fair FROM ticks
               WHERE ts >= ? ORDER BY ts""", [since_ts]).fetchall()
        by_min: dict[int, dict] = {}
        for r in rows:
            mid = (r["yes_bid"] + r["yes_ask"]) / 2 if r["yes_bid"] is not None and r["yes_ask"] is not None else None
            by_min[int(r["ts"] // 60 * 60)] = {"ticker": r["ticker"], "mid": mid, "p": r["p_fair"]}
        return [{"time": t, **v} for t, v in sorted(by_min.items())]

    def odds_line(self, since_ts: float, step: int) -> list[dict]:
        """Kalshi's UP price (mid) and our chance, last value in each `step` seconds. A step where
        Kalshi had no two-sided quote keeps mid=None: a gap on the chart, not an invented price."""
        rows = self.db.execute(
            """SELECT CAST(ts / ? AS INTEGER) * ? AS t, MAX(ts), ticker, yes_bid, yes_ask, p_fair
               FROM ticks WHERE ts >= ? GROUP BY t ORDER BY t""", [step, step, since_ts]).fetchall()
        return [{"time": r["t"], "ticker": r["ticker"], "p": r["p_fair"],
                 "mid": (r["yes_bid"] + r["yes_ask"]) / 2 if r["yes_bid"] is not None and r["yes_ask"] is not None else None}
                for r in rows]

    def results_since(self, since_ts: float) -> list[dict]:
        """Settled windows (recorded live or downloaded) for chart markers."""
        rows = [dict(r) for r in self.db.execute(
            "SELECT open_ts, close_ts, strike, result FROM windows WHERE result IN ('yes','no') AND close_ts >= ?", [since_ts])]
        try:
            rows += [dict(r) for r in self.db.execute(
                "SELECT open_ts, close_ts, strike, result FROM hist_windows WHERE result IN ('yes','no') AND close_ts >= ?", [since_ts])]
        except Exception:  # noqa: BLE001  (no history downloaded yet)
            pass
        return sorted({r["close_ts"]: r for r in rows}.values(), key=lambda r: r["close_ts"])

    def scoreboard(self) -> dict:
        """Brier score (lower = better) for us vs Kalshi's mid, on settled windows."""
        out = {}
        for label, pcol, mcol in (("5m", "p_5m", "mkt_5m"), ("1m", "p_1m", "mkt_1m")):
            r = self.db.execute(
                f"""SELECT COUNT(*) n,
                    AVG(({pcol} - (result='yes')) * ({pcol} - (result='yes'))) ours,
                    AVG(({mcol} - (result='yes')) * ({mcol} - (result='yes'))) mkt
                    FROM windows WHERE result IN ('yes','no')
                    AND {pcol} IS NOT NULL AND {mcol} IS NOT NULL""").fetchone()
            out[label] = {"n": r["n"], "ours": r["ours"], "kalshi": r["mkt"]}
        out["ticks"] = self.db.execute("SELECT COUNT(*) FROM ticks").fetchone()[0]
        return out
