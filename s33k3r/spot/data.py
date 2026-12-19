"""Candles for the spot engine: 5m, 15m and 1H from Coinbase (4H rolled up from 1H). If Coinbase fails after
retries, the same timeframes come from Kraken, then Bitstamp (both serve 4H directly).

Bars use the same shape as the rest of s33k3r: {"t", "o", "h", "l", "c", "v"}, oldest first,
`t` = bar start in unix seconds. The last bar may still be forming.
"""
from __future__ import annotations

import asyncio
import math
import random
import time

import httpx

from .. import prices

PRODUCT = "BTC-USD"
COINBASE = "https://api.exchange.coinbase.com"
MAX_BARS = 300  # Coinbase candles per request

# how many bars of each timeframe the pillars need (4H 200 EMA needs ~800 hourly bars plus warm-up)
NEED = {300: 300, 900: 300, 3600: 1000}


RETRIES = 3               # attempts per request on 429 / 5xx / network errors
BACKOFF = 0.6             # seconds before the 2nd attempt, doubled after that
KRAKEN = "https://api.kraken.com/0/public/OHLC"


class CandleError(RuntimeError):
    """No candle source answered."""


async def _get(http: httpx.AsyncClient, url: str, params: dict) -> httpx.Response:
    """GET with retries and exponential backoff on rate limits, server errors and dropped connections."""
    for attempt in range(RETRIES):
        try:
            r = await http.get(url, params=params)
            if r.status_code != 429 and r.status_code < 500:
                r.raise_for_status()
                return r
            if attempt == RETRIES - 1:
                r.raise_for_status()
        except httpx.TransportError:
            if attempt == RETRIES - 1:
                raise
        await asyncio.sleep(BACKOFF * 2 ** attempt)
    raise AssertionError("unreachable")


async def coinbase_candles(http: httpx.AsyncClient, granularity: int, bars: int,
                           product: str = PRODUCT, end: float | None = None) -> list[dict]:
    """The last `bars` candles of `granularity` seconds (60, 300, 900, 3600, 21600 or 86400)."""
    end = end or time.time()
    start = end - bars * granularity
    out: dict[float, dict] = {}
    t = start
    while t < end:
        chunk_end = min(t + MAX_BARS * granularity, end)
        r = await _get(http, f"{COINBASE}/products/{product}/candles",
                       {"granularity": granularity, "start": prices._iso(t), "end": prices._iso(chunk_end)})
        for ts, lo, hi, o, c, v in r.json():
            out[float(ts)] = prices._bar(ts, o, hi, lo, c, v)
        t = chunk_end
    return sorted(out.values(), key=lambda b: b["t"])


async def coinbase_set(http: httpx.AsyncClient) -> dict:
    # one timeframe at a time: a burst of parallel requests is what Coinbase's public API pushes back on
    m5 = await coinbase_candles(http, 300, NEED[300])
    m15 = await coinbase_candles(http, 900, NEED[900])
    h1 = await coinbase_candles(http, 3600, NEED[3600])
    return {"m5": m5, "m15": m15, "h1": h1, "h4": prices.aggregate([dict(b) for b in h1], 14400)}


async def kraken_candles(http: httpx.AsyncClient, minutes: int, pair: str = "XBTUSD") -> list[dict]:
    """Kraken's last 720 candles for `pair` (the newest one still forming)."""
    r = await _get(http, KRAKEN, {"pair": pair, "interval": minutes})
    j = r.json()
    if j.get("error"):
        raise CandleError(f"Kraken: {', '.join(j['error'])}")
    rows = next(v for k, v in j["result"].items() if k != "last")
    return [prices._bar(t, o, h, lo, c, v) for t, o, h, lo, c, _vw, v, _n in rows]


async def kraken_set(http: httpx.AsyncClient) -> dict:
    # Kraken serves 4H directly, so 720 bars cover the 4H 200 EMA without rolling up 1H
    return {"m5": await kraken_candles(http, 5), "m15": await kraken_candles(http, 15),
            "h1": await kraken_candles(http, 60), "h4": await kraken_candles(http, 240)}


async def bitstamp_candles(http: httpx.AsyncClient, step: int, pair: str = "btcusd", limit: int = 1000) -> list[dict]:
    r = await _get(http, f"https://www.bitstamp.net/api/v2/ohlc/{pair}/", {"step": step, "limit": limit})
    return [prices._bar(b["timestamp"], b["open"], b["high"], b["low"], b["close"], b["volume"])
            for b in r.json()["data"]["ohlc"]]


async def bitstamp_set(http: httpx.AsyncClient) -> dict:
    return {"m5": await bitstamp_candles(http, 300), "m15": await bitstamp_candles(http, 900),
            "h1": await bitstamp_candles(http, 3600), "h4": await bitstamp_candles(http, 14400)}


# tried in this order; the first that returns a full set wins
SOURCES = {"Coinbase": coinbase_set, "Kraken": kraken_set, "Bitstamp": bitstamp_set}


def _usable(d: dict) -> bool:
    return all(len(d[k]) >= 60 for k in ("m5", "m15", "h1")) and len(d["h4"]) >= 20


async def candles(http: httpx.AsyncClient) -> tuple[str, dict]:
    """(source name, {"m5", "m15", "h1", "h4"}) from the first exchange that answers in full."""
    errors = []
    for name, fetch in SOURCES.items():
        try:
            d = await fetch(http)
        except Exception as e:  # noqa: BLE001  fall through to the next exchange
            errors.append(f"{name}: {_why(e)}")
            continue
        if _usable(d):
            return name, d
        errors.append(f"{name}: too few candles")
    raise CandleError("; ".join(errors))


def _why(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}"
    return str(e) or type(e).__name__


async def spot_quotes(http: httpx.AsyncClient) -> dict[str, float]:
    """Live BTC price from every exchange that answers (Coinbase, Kraken, Bitstamp, Gemini)."""
    return await prices.spot(http)


async def fetch_all(http: httpx.AsyncClient | None = None) -> dict:
    """Everything one verdict needs: {"m5", "m15", "h1", "h4", "quotes", "source"}.
    Candles come from Coinbase, else Kraken, else Bitstamp; raises CandleError if none answers."""
    own = http is None
    http = http or httpx.AsyncClient(timeout=15, headers={"User-Agent": "s33k3r-spot/0.1 (paper)"})
    try:
        (source, d), quotes = await asyncio.gather(candles(http), spot_quotes(http))
    finally:
        if own:
            await http.aclose()
    return {**d, "quotes": quotes, "source": source}


def simulated(seed: int = 7, trend: float = 0.00004, now: float | None = None) -> dict:
    """Fake but realistic-looking candles for trying the command offline (`--sim`)."""
    rng = random.Random(seed)
    now = now or time.time()
    t0 = (now - NEED[3600] * 3600) // 300 * 300
    n = int((now - t0) // 300)
    p, m5 = 60_000.0, []
    for i in range(n):
        o = p
        c = o * math.exp(trend + rng.gauss(0, 0.0010))
        hi, lo = max(o, c) * (1 + abs(rng.gauss(0, 0.0007))), min(o, c) * (1 - abs(rng.gauss(0, 0.0007)))
        m5.append(prices._bar(t0 + 300 * i, o, hi, lo, c, abs(rng.gauss(40, 15))))
        p = c
    h1 = prices.aggregate([dict(b) for b in m5], 3600)
    last = m5[-1]["c"]
    return {"m5": m5[-NEED[300]:], "m15": prices.aggregate([dict(b) for b in m5], 900)[-NEED[900]:], "h1": h1,
            "h4": prices.aggregate([dict(b) for b in h1], 14400),
            "quotes": {"coinbase": last, "kraken": last * 1.0001, "bitstamp": last * 0.9999}}
