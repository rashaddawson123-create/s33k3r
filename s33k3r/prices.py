"""Where each coin's prices come from.

1-minute history (for volatility, the chart and backtests) and live spot quotes.
Coinbase covers BTC/ETH/SOL/XRP/DOGE. BNB and HYPE aren't on Coinbase, so they use
Binance.US, KuCoin, OKX or Hyperliquid instead. Each coin lists several sources;
the first one that answers is used, and a source that fails is simply skipped.

All candle functions return 1-minute bars, oldest first:
    {"t": start_unix_seconds, "o", "h", "l", "c", "v"}
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx

from . import config


def _bar(t, o, h, l, c, v) -> dict:  # noqa: E741
    return {"t": float(t), "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v)}


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


# ----------------------------------------------------------------- candles
async def coinbase(http: httpx.AsyncClient, symbol: str, start: float, end: float) -> list[dict]:
    """≤300 bars per request."""
    r = await http.get(f"https://api.exchange.coinbase.com/products/{symbol}/candles",
                       params={"granularity": 60, "start": _iso(start), "end": _iso(end)})
    r.raise_for_status()
    return sorted((_bar(t, o, h, lo, c, v) for t, lo, h, o, c, v in r.json()), key=lambda b: b["t"])


async def binanceus(http: httpx.AsyncClient, symbol: str, start: float, end: float) -> list[dict]:
    """≤1000 bars per request."""
    r = await http.get("https://api.binance.us/api/v3/klines",
                       params={"symbol": symbol, "interval": "1m", "startTime": int(start * 1000),
                               "endTime": int(end * 1000), "limit": 1000})
    r.raise_for_status()
    return [_bar(k[0] / 1000, k[1], k[2], k[3], k[4], k[5]) for k in r.json()]


async def kucoin(http: httpx.AsyncClient, symbol: str, start: float, end: float) -> list[dict]:
    """≤1500 bars per request; rows newest first: [time, open, close, high, low, volume, turnover]."""
    r = await http.get("https://api.kucoin.com/api/v1/market/candles",
                       params={"type": "1min", "symbol": symbol, "startAt": int(start), "endAt": int(end)})
    r.raise_for_status()
    rows = r.json().get("data") or []
    return sorted((_bar(k[0], k[1], k[3], k[4], k[2], k[5]) for k in rows), key=lambda b: b["t"])


async def okx(http: httpx.AsyncClient, symbol: str, start: float, end: float) -> list[dict]:
    """≤100 bars per request (older than `after`); rows newest first: [ts_ms, o, h, l, c, vol, …]."""
    out: list[dict] = []
    after = int(end * 1000) + 60_000
    while True:
        r = await http.get("https://www.okx.com/api/v5/market/history-candles",
                           params={"instId": symbol, "bar": "1m", "after": after, "limit": 100})
        r.raise_for_status()
        rows = r.json().get("data") or []
        if not rows:
            break
        bars = [_bar(int(k[0]) / 1000, k[1], k[2], k[3], k[4], k[5]) for k in rows]
        out += [b for b in bars if start <= b["t"] <= end]
        oldest = min(int(k[0]) for k in rows)
        if oldest <= start * 1000 or len(rows) < 100:
            break
        after = oldest
    return sorted({b["t"]: b for b in out}.values(), key=lambda b: b["t"])


async def hyperliquid(http: httpx.AsyncClient, symbol: str, start: float, end: float) -> list[dict]:
    """Only the most recent ~5,000 bars are available (≈3.5 days): fine live, short for history."""
    r = await http.post("https://api.hyperliquid.xyz/info",
                        json={"type": "candleSnapshot", "req": {"coin": symbol, "interval": "1m",
                                                                "startTime": int(start * 1000),
                                                                "endTime": int(end * 1000)}})
    r.raise_for_status()
    return [_bar(k["t"] / 1000, k["o"], k["h"], k["l"], k["c"], k["v"]) for k in r.json() or []]


CANDLES = {"coinbase": (coinbase, 300), "binanceus": (binanceus, 1000), "kucoin": (kucoin, 1500),
           "okx": (okx, 1500), "hyperliquid": (hyperliquid, 5000)}


async def _retry(fn, *args, tries: int = 5):
    """Retry on rate limits (429), server errors and dropped connections."""
    for attempt in range(tries):
        try:
            return await fn(*args)
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                raise
        except httpx.TransportError:
            if attempt == tries - 1:
                raise
        await asyncio.sleep(min(0.5 * 2 ** attempt, 8))


async def candles_range(http: httpx.AsyncClient, start: float, end: float,
                        sources: list | None = None) -> tuple[str | None, list[dict]]:
    """1-minute bars for [start, end] from the first source that returns data."""
    for name, symbol in sources or config.SYMBOLS.get("candles", []):
        fn, per = CANDLES[name]
        try:
            bars: list[dict] = []
            t = start
            while t < end:
                chunk_end = min(t + (per - 1) * 60, end)
                bars += await _retry(fn, http, symbol, t, chunk_end)
                t = chunk_end + 60
            if bars:
                return name, sorted({b["t"]: b for b in bars}.values(), key=lambda b: b["t"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
            continue
    return None, []


def aggregate(ones: list[dict], seconds: int) -> list[dict]:
    """Roll 1-minute bars up into 5m / 15m bars."""
    out: list[dict] = []
    for c in ones:
        t = c["t"] // seconds * seconds
        if out and out[-1]["t"] == t:
            b = out[-1]
            b["h"], b["l"], b["c"], b["v"] = max(b["h"], c["h"]), min(b["l"], c["l"]), c["c"], b["v"] + c["v"]
        else:
            out.append({**c, "t": t})
    return out


# -------------------------------------------------------------------- spot
def _kraken(j):
    return next(iter(j["result"].values()))["c"][0]


def spot_sources(symbols: dict | None = None) -> dict:
    """name -> (method, url, json_body, picker) for the current coin, or for `symbols`."""
    y, out = symbols or config.SYMBOLS, {}
    if y.get("coinbase"):
        out["coinbase"] = ("GET", f"https://api.exchange.coinbase.com/products/{y['coinbase']}/ticker", None,
                           lambda j: j["price"])
    if y.get("kraken"):
        out["kraken"] = ("GET", f"https://api.kraken.com/0/public/Ticker?pair={y['kraken']}", None, _kraken)
    if y.get("bitstamp"):
        out["bitstamp"] = ("GET", f"https://www.bitstamp.net/api/v2/ticker/{y['bitstamp']}/", None,
                           lambda j: j["last"])
    if y.get("gemini"):
        out["gemini"] = ("GET", f"https://api.gemini.com/v1/pubticker/{y['gemini']}", None, lambda j: j["last"])
    if y.get("binanceus"):
        out["binanceus"] = ("GET", f"https://api.binance.us/api/v3/ticker/price?symbol={y['binanceus']}", None,
                            lambda j: j["price"])
    if y.get("kucoin"):
        out["kucoin"] = ("GET", f"https://api.kucoin.com/api/v1/market/orderbook/level1?symbol={y['kucoin']}",
                         None, lambda j: j["data"]["price"])
    if y.get("hyperliquid"):
        coin = y["hyperliquid"]
        out["hyperliquid"] = ("POST", "https://api.hyperliquid.xyz/info", {"type": "allMids"},
                              lambda j: j[coin])
    return out


async def spot(http: httpx.AsyncClient, symbols: dict | None = None, most: int | None = None) -> dict[str, float]:
    srcs = dict(list(spot_sources(symbols).items())[:most])

    async def one(name):
        method, url, body, pick = srcs[name]
        try:
            r = await (http.post(url, json=body) if method == "POST" else http.get(url))
            r.raise_for_status()
            v = float(pick(r.json()))
            return name, v if v > 0 else None
        except Exception:  # noqa: BLE001  one slow or missing exchange shouldn't matter
            return name, None

    res = await asyncio.gather(*(one(n) for n in srcs))
    return {n: v for n, v in res if v}
