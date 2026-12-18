"""Candles for the spot engine: 5m, 15m and 1H straight from Coinbase, 4H rolled up from 1H.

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


async def coinbase_candles(http: httpx.AsyncClient, granularity: int, bars: int,
                           product: str = PRODUCT, end: float | None = None) -> list[dict]:
    """The last `bars` candles of `granularity` seconds (60, 300, 900, 3600, 21600 or 86400)."""
    end = end or time.time()
    start = end - bars * granularity
    out: dict[float, dict] = {}
    t = start
    while t < end:
        chunk_end = min(t + MAX_BARS * granularity, end)
        r = await http.get(f"{COINBASE}/products/{product}/candles",
                           params={"granularity": granularity, "start": prices._iso(t), "end": prices._iso(chunk_end)})
        r.raise_for_status()
        for ts, lo, hi, o, c, v in r.json():
            out[float(ts)] = prices._bar(ts, o, hi, lo, c, v)
        t = chunk_end
    return sorted(out.values(), key=lambda b: b["t"])


async def spot_quotes(http: httpx.AsyncClient) -> dict[str, float]:
    """Live BTC price from every exchange that answers (Coinbase, Kraken, Bitstamp, Gemini)."""
    return await prices.spot(http)


async def fetch_all(http: httpx.AsyncClient | None = None) -> dict:
    """Everything one verdict needs: {"m5", "m15", "h1", "h4", "quotes"}."""
    own = http is None
    http = http or httpx.AsyncClient(timeout=15, headers={"User-Agent": "s33k3r-spot/0.1 (paper)"})
    try:
        m5, m15, h1, quotes = await asyncio.gather(
            coinbase_candles(http, 300, NEED[300]), coinbase_candles(http, 900, NEED[900]),
            coinbase_candles(http, 3600, NEED[3600]), spot_quotes(http))
    finally:
        if own:
            await http.aclose()
    return {"m5": m5, "m15": m15, "h1": h1, "h4": prices.aggregate([dict(b) for b in h1], 14400), "quotes": quotes}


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
