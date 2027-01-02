"""Weekday bars for BTC and ETH from Binance's public hourly candles.

One bar per weekday, closing at 21:00 UTC (the 20:00 hour's close), like a US-listed Bitcoin fund. Each bar's
high, low and volume cover everything since the previous bar, so Monday's bar includes the weekend.
"""
from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pandas as pd

URL = "https://data-api.binance.vision/api/v3/klines"
SYMBOLS = {"BTC": "BTCUSDT", "ETH": "ETHUSDT"}
HOUR = 3_600_000
FIRST = 1_502_928_000_000  # 2017-08-17, both coins' first day
CLOSE_HOUR = 20
CACHE = Path(tempfile.gettempdir()) / "s33k3r-lab-prices"   # finished pages, so repeat commands are quick
COINBASE = "https://api.exchange.coinbase.com/products/{}-USD/candles"
PREMIUM = "https://data.binance.vision/data/futures/um/{}/premiumIndexKlines/BTCUSDT/1h/BTCUSDT-1h-{}.zip"
RETRIES = 4
WORKERS = 6             # pages at once, well inside Binance's public limit


class BadData(RuntimeError):
    """Prices are missing, late or don't add up. The bot waits rather than trade on them."""


def _page(http: httpx.Client, params: dict, url: str = URL) -> list:
    for attempt in range(RETRIES):
        try:
            r = http.get(url, params=params)
            if r.status_code == 200:
                return r.json()
            if r.status_code != 429 and r.status_code < 500:
                raise BadData(f"the price feed refused the request (error {r.status_code})")
        except (httpx.TransportError, json.JSONDecodeError):
            pass
        time.sleep(2 ** attempt)
    raise BadData("the price feed isn't answering")


def hourly(symbol: str, now_ms: int | None = None) -> pd.DataFrame:
    """Every finished hourly candle, oldest first, indexed by the hour's start (UTC)."""
    now_ms = now_ms or int(time.time() * 1000)
    CACHE.mkdir(parents=True, exist_ok=True)

    def page(start: int) -> list:
        end, kept = start + 1000 * HOUR, CACHE / f"{symbol}-{start}.json"
        if kept.exists():
            return json.loads(kept.read_text())
        rows = _page(http, {"symbol": symbol, "interval": "1h", "limit": 1000, "startTime": start, "endTime": end - 1})
        if end < now_ms - 48 * HOUR:   # long finished, so it won't change
            tmp = kept.with_suffix(f".{os.getpid()}")
            tmp.write_text(json.dumps(rows))
            os.replace(tmp, kept)
        return rows

    with httpx.Client(timeout=30) as http, ThreadPoolExecutor(WORKERS) as pool:
        pages = pool.map(page, range(FIRST, now_ms, 1000 * HOUR))
        rows = [x[:6] for page in pages for x in page if x[0] + HOUR <= now_ms]
    d = pd.DataFrame(rows, columns=["t", "open", "high", "low", "close", "volume"]).astype(float)
    d.index = pd.to_datetime(d.pop("t").astype("int64"), unit="ms")
    return d[~d.index.duplicated()].sort_index()


def weekday_bars(h: pd.DataFrame) -> pd.DataFrame:
    """Roll hourly candles into weekday bars, indexed by date. An unfinished bar is left out."""
    ends = h.index[(h.index.hour == CLOSE_HOUR) & (h.index.dayofweek < 5)]
    label = pd.Series(ends, ends).reindex(h.index, method="bfill")
    out = h.groupby(label).agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    out.index = pd.DatetimeIndex(out.index).normalize()
    return out


def load(now_ms: int | None = None) -> dict[str, pd.DataFrame]:
    d = {a: weekday_bars(hourly(s, now_ms)) for a, s in SYMBOLS.items()}
    common = d["BTC"].index.intersection(d["ETH"].index)
    return {a: x.loc[common] for a, x in d.items()}


def expected_bar(now: pd.Timestamp) -> pd.Timestamp:
    """The latest weekday whose 21:00 UTC close has passed."""
    d = now.normalize() if now.hour > CLOSE_HOUR else now.normalize() - pd.Timedelta(days=1)
    while d.dayofweek > 4:
        d -= pd.Timedelta(days=1)
    return d


def second_source(bar: pd.Timestamp) -> dict[str, float]:
    """Coinbase's price at the same close."""
    out = {}
    with httpx.Client(timeout=30) as http:
        for a in SYMBOLS:
            hour = f"{bar.date()}T{CLOSE_HOUR}:00:00Z"
            rows = _page(http, {"granularity": 3600, "start": hour, "end": hour}, COINBASE.format(a))
            want = int((bar + pd.Timedelta(hours=CLOSE_HOUR)).timestamp())
            out.update({a: float(x[4]) for x in rows if x[0] == want})
    return out


def check(d: dict[str, pd.DataFrame], now: pd.Timestamp, since: str, second: dict[str, float]) -> None:
    """Raise BadData unless every weekday since `since` is there and the newest prices are current and agree with
    a second exchange within 1.5%."""
    bars, want = d["BTC"].index, expected_bar(now)
    if bars[-1] != want:
        raise BadData(f"the newest price is from {bars[-1].date()}, but {want.date()} has already closed")
    missing = pd.bdate_range(since, want).difference(bars)
    if len(missing):
        raise BadData(f"no price for {missing[0].date()}")
    for a in SYMBOLS:
        c = d[a]["close"].loc[since:]
        if not (c > 0).all():
            raise BadData(f"{a} has a price of zero or less")
        if a not in second:
            raise BadData(f"couldn't double-check the {a} price on Coinbase")
        if abs(second[a] / c.iloc[-1] - 1) > 0.015:
            raise BadData(f"{a} is ${c.iloc[-1]:,.2f} on Binance but ${second[a]:,.2f} on Coinbase")


def _premium_file(http: httpx.Client, kind: str, name: str) -> list[tuple[int, float]]:
    """(hour, close) rows from one of Binance's daily or monthly files; empty if it was never published."""
    kept = CACHE / f"premium-{kind}-{name}.json"
    if kept.exists():
        return json.loads(kept.read_text())
    for attempt in range(RETRIES):
        try:
            r = http.get(PREMIUM.format(kind, name))
        except httpx.TransportError:
            r = None
        if r is not None and r.status_code == 404:
            return []
        if r is not None and r.status_code == 200:
            z = zipfile.ZipFile(io.BytesIO(r.content))
            rows = [(int(x[0]), float(x[4])) for x in csv.reader(io.TextIOWrapper(z.open(z.namelist()[0]))) if x[0].isdigit()]
            CACHE.mkdir(parents=True, exist_ok=True)
            tmp = kept.with_suffix(f".{os.getpid()}")
            tmp.write_text(json.dumps(rows))
            os.replace(tmp, kept)
            return rows
        time.sleep(2 ** attempt)
    raise BadData("the futures premium feed isn't answering")


def premium(now: pd.Timestamp) -> pd.Series:
    """What Bitcoin futures traders pay over spot: the 30-day mean of the daily mean, dated to the day after its last
    day, so a bar only sees days that were over. Missing if any of the 30 days is. Binance's monthly files lack some
    days that its daily files have, so those are filled in one by one."""
    months = pd.period_range("2020-01", now, freq="M")
    with httpx.Client(timeout=30) as http, ThreadPoolExecutor(WORKERS) as pool:
        rows = [x for part in pool.map(lambda m: _premium_file(http, "monthly", str(m)), months) for x in part]
        have = {t // 86_400_000 for t, _ in rows}
        days = [str(x.date()) for x in pd.date_range("2020-01-01", now.normalize() - pd.Timedelta(days=1))
                if x.value // 86_400_000_000_000 not in have]
        rows += [x for part in pool.map(lambda x: _premium_file(http, "daily", x), days) for x in part]
    s = pd.Series([x[1] for x in rows], pd.to_datetime([x[0] for x in rows], unit="ms")).sort_index()
    s = s[~s.index.duplicated()]
    return s.resample("1D").mean().rolling(30, min_periods=30).mean().shift(1, freq="D")


def _bonds(now: pd.Timestamp, index: pd.DatetimeIndex) -> pd.Series:
    from . import markets   # markets uses this module
    return markets.bonds_year_return(index)


# name an idea lists in NEEDS, and the column it becomes in d["BTC"]: how to get it
FEEDS = {"premium": lambda now, index: premium(now).reindex(index), "bonds_year_return": _bonds}


def add_feeds(d: dict[str, pd.DataFrame], names, now: pd.Timestamp) -> dict[str, pd.DataFrame]:
    """Add extra columns. Any gap after a feed's first day is bad data, so no exam is spent on a broken feed."""
    for name in sorted(set(names)):
        x = FEEDS[name](now, d["BTC"].index)
        first = x.first_valid_index()
        if first is None or x.loc[first:].isna().any():
            gap = "all of it" if first is None else str(x.loc[first:].index[x.loc[first:].isna()][0].date())
            raise BadData(f"the {name} feed is missing data ({gap})")
        d = {**d, "BTC": d["BTC"].assign(**{name: x})}
    return d
