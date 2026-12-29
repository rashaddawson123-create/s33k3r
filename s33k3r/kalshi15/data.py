"""Everything one Kalshi verdict needs, live or simulated:

    {"m1", "h1", "h4", "quotes", "market", "source", "now"}

- m1      1-minute candles (last ~2 hours) for the strike buffer, momentum and volatility
- h1, h4  hourly and 4-hour candles for the higher-timeframe trend (same as the spot engine)
- quotes  live price from several exchanges (median = the engine's price)
- market  the Kalshi window trading now (ticker, strike, YES/NO asks, open/close times), or None
"""
from __future__ import annotations

import asyncio
import math
import random
import time

import httpx

from .. import config, prices
from ..model import fair_prob_yes, sigma_from_closes
from ..spot import data as spot_data
from . import market as mk
from .assets import Asset, get

M1_BARS = 120
HTF_CACHE_SECONDS = 300   # 1H/4H candles barely move in 5 minutes; 1m candles and odds are fetched every check
_htf: dict = {}


async def htf(http: httpx.AsyncClient, a: Asset) -> tuple[str, dict]:
    """(source, {"h1", "h4"}) from Coinbase, else Kraken, else Bitstamp. Cached 5 minutes."""
    hit = _htf.get(a.key)
    if hit and time.time() - hit[0] < HTF_CACHE_SECONDS:
        return hit[1], hit[2]

    async def coinbase():
        h1 = await spot_data.coinbase_candles(http, 3600, spot_data.NEED[3600], product=a.coinbase)
        return {"h1": h1, "h4": prices.aggregate([dict(b) for b in h1], 14400)}

    async def kraken():
        return {"h1": await spot_data.kraken_candles(http, 60, a.kraken),
                "h4": await spot_data.kraken_candles(http, 240, a.kraken)}

    async def bitstamp():
        return {"h1": await spot_data.bitstamp_candles(http, 3600, a.bitstamp),
                "h4": await spot_data.bitstamp_candles(http, 14400, a.bitstamp)}

    source, d = await _first(("Coinbase", coinbase), ("Kraken", kraken), ("Bitstamp", bitstamp),
                             ok=lambda d: len(d["h1"]) >= 60 and len(d["h4"]) >= 20)
    _htf[a.key] = (time.time(), source, d)
    return source, d


async def m1(http: httpx.AsyncClient, a: Asset) -> tuple[str, list[dict]]:
    """(source, 1-minute candles), newest last."""
    async def coinbase():
        return await spot_data.coinbase_candles(http, 60, M1_BARS, product=a.coinbase)

    async def kraken():
        return (await spot_data.kraken_candles(http, 1, a.kraken))[-M1_BARS:]

    async def bitstamp():
        return await spot_data.bitstamp_candles(http, 60, a.bitstamp, limit=M1_BARS)

    return await _first(("Coinbase", coinbase), ("Kraken", kraken), ("Bitstamp", bitstamp),
                        ok=lambda bars: len(bars) >= 30)


async def _first(*sources, ok):
    errors = []
    for name, fetch in sources:
        try:
            d = await fetch()
        except Exception as e:  # noqa: BLE001  fall through to the next exchange
            errors.append(f"{name}: {spot_data._why(e)}")
            continue
        if ok(d):
            return name, d
        errors.append(f"{name}: too few candles")
    raise spot_data.CandleError("; ".join(errors))


INDEX_FRESH = 10          # seconds: a BRTI value older than this isn't used


async def brti(http: httpx.AsyncClient, a: Asset) -> list[tuple[float, float]]:
    """The settlement index itself (CF Benchmarks BRTI, about one value a second for the last hour), read
    through Kalshi's API with your read-only key (KALSHI_KEY_ID + KALSHI_PRIVATE_KEY_PATH in .env).
    Empty without a key or if Kalshi says no: the check then falls back to the exchange median."""
    from ..feeds import parse_index
    from ..kalshi_auth import KalshiAuth
    idx = config.COINS.get(a.coin, {}).get("cf_index")
    try:
        auth = KalshiAuth.from_env()
    except Exception:  # noqa: BLE001  bad key path: same as no key
        return []
    if not auth or not idx:
        return []
    url = f"{config.KALSHI_API}/cfbenchmarks/values"
    try:
        r = await http.get(url, params={"id": idx}, headers=auth.headers("GET", url))
        r.raise_for_status()
        return parse_index(r.json())
    except Exception:  # noqa: BLE001
        return []


class KalshiError(RuntimeError):
    """Kalshi's market list didn't load."""


async def fetch_all(http: httpx.AsyncClient | None = None, asset: str | None = None) -> dict:
    a = get(asset)
    config.use_coin(a.coin)  # spot quotes read the coin's exchange symbols from config
    own = http is None
    http = http or httpx.AsyncClient(timeout=12, headers={"User-Agent": "s33k3r-kalshi15/0.1 (paper)"})
    try:
        async def markets():
            try:
                ms = await mk.open_markets(http, a.series)
                live = mk.current(ms, time.time())
                return [await mk.with_book(http, live)] if live else []
            except Exception as e:  # noqa: BLE001
                raise KalshiError(f"Kalshi markets didn't load ({spot_data._why(e)})") from e
        (hsrc, h), (msrc, ones), quotes, ms, index = await asyncio.gather(
            htf(http, a), m1(http, a), prices.spot(http), markets(), brti(http, a))
    finally:
        if own:
            await http.aclose()
    now = time.time()
    m = mk.current(ms, now)
    if m and not m.get("floor_strike"):
        est = mk.strike_from_candles(ones, m["open_ts"])
        m = {**m, "floor_strike": est, "strike_estimated": bool(est)}
    src = msrc if msrc == hsrc else f"{msrc}/{hsrc}"
    fresh = bool(index) and now - index[-1][0] <= INDEX_FRESH
    return {"m1": ones, **h, "quotes": quotes, "market": m, "source": src + (" + BRTI" if fresh else ""),
            "now": now, "asset": a.key, "index": index if fresh else []}


def simulated(now: float | None = None, seed: int | None = None, asset: str | None = None) -> dict:
    """Fake but realistic inputs for trying the mode offline: a sim window on the real 15-minute clock,
    with the YES ask scattered around the engine's own chance (NO ask = $1.02 − YES ask, like a real book),
    so some checks show an edge and most don't."""
    a = get(asset)
    now = now or time.time()
    seed = int(now // 60) if seed is None else seed
    rng = random.Random(seed)
    base = spot_data.simulated(seed=seed % 11, now=now)
    last = base["m5"][-1]["c"]
    t0 = (now // 60 - M1_BARS + 1) * 60
    p, ones = 1.0, []
    for i in range(M1_BARS):
        o = p
        c = o * math.exp(rng.gauss(0.00002, 0.0006))
        ones.append({"t": t0 + 60 * i, "o": o, "h": max(o, c) * (1 + abs(rng.gauss(0, 0.0002))),
                     "l": min(o, c) * (1 - abs(rng.gauss(0, 0.0002))), "c": c, "v": abs(rng.gauss(8, 3))})
        p = c
    k = last / ones[-1]["c"]                       # rescale so the 1m path ends at the sim spot price
    ones = [{**b, "o": b["o"] * k, "h": b["h"] * k, "l": b["l"] * k, "c": b["c"] * k} for b in ones]
    open_ts = now // 900 * 900
    strike = mk.strike_from_candles(ones, open_ts) or ones[0]["c"]
    spot = ones[-1]["c"]
    sigma = max(sigma_from_closes([b["c"] for b in ones[-61:]]) or 0, config.SIGMA_FLOOR)
    py = fair_prob_yes(spot, strike, sigma, open_ts + 900 - now)

    def ask(p):
        return min(max(round(p + rng.uniform(-0.09, 0.09), 2), 0.01), 0.99)

    tkr = f"{a.series}-SIM{int(open_ts + 900)}"
    m = {"ticker": tkr, "title": f"{a.name} up or down in 15 minutes (simulated)", "open_ts": open_ts,
         "close_ts": open_ts + 900, "status": "open", "result": "", "floor_strike": strike,
         "yes_ask": (ya := ask(py)), "no_ask": min(max(round(1.02 - ya, 2), 0.01), 0.99), "yes_bid": None, "no_bid": None, "sim": True}
    return {"m1": ones, "h1": base["h1"], "h4": base["h4"],
            "quotes": {"coinbase": spot, "kraken": spot * 1.0001, "bitstamp": spot * 0.9999},
            "market": m, "source": "Simulated", "now": now, "asset": a.key}
