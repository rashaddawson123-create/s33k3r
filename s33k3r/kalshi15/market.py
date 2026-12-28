"""Kalshi 15-minute windows: find the live one, read its strike and odds, read a settled result.

Public, read-only endpoints (no API key). Nothing here can place an order.
"""
from __future__ import annotations

import httpx

from .. import config
from ..feeds import book_quotes, market_view, parse_book


async def open_markets(http: httpx.AsyncClient, series: str) -> list[dict]:
    r = await http.get(f"{config.KALSHI_API}/markets", params={"series_ticker": series, "status": "open", "limit": 20})
    r.raise_for_status()
    return [market_view(m) for m in r.json().get("markets", [])]


async def market(http: httpx.AsyncClient, ticker: str) -> dict | None:
    r = await http.get(f"{config.KALSHI_API}/markets/{ticker}")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return market_view(r.json().get("market", {}))


async def with_book(http: httpx.AsyncClient, m: dict) -> dict:
    """The same window with its prices taken from the order book: the market list's prices run about 25 seconds late.
    Raises if the book can't be read, so an old price is never used instead."""
    from ..kalshi_auth import KalshiAuth
    url = f"{config.KALSHI_API}/markets/{m['ticker']}/orderbook"
    try:
        auth = KalshiAuth.from_env()
    except Exception:  # noqa: BLE001  bad key path: same as no key
        auth = None
    r = await http.get(url, params={"depth": 10}, headers=auth.headers("GET", url) if auth else None)
    r.raise_for_status()
    return {**m, **book_quotes(parse_book(r.json()))}


def current(markets: list[dict], now: float) -> dict | None:
    """The window trading right now: opened already, closes soonest."""
    live = [m for m in markets if m.get("open_ts") and m.get("close_ts") and m["open_ts"] <= now < m["close_ts"]]
    return min(live, key=lambda m: m["close_ts"]) if live else None


def strike_from_candles(m1: list[dict], open_ts: float) -> float | None:
    """Fallback strike when Kalshi hasn't published one: the close of the minute before the window opened
    (Kalshi uses the settlement index averaged over that minute, so this is an estimate)."""
    bar = next((b for b in m1 if b["t"] == open_ts - 60), None)
    return bar["c"] if bar else None


def result(m: dict | None) -> str | None:
    """'yes' or 'no' once Kalshi has settled the window, else None."""
    r = (m or {}).get("result") or ""
    return r.lower() if r.lower() in ("yes", "no") else None


async def fetch_result(ticker: str, http: httpx.AsyncClient | None = None) -> str | None:
    """'yes' / 'no' once Kalshi has posted how `ticker` settled, else None. Read-only."""
    own = http is None
    http = http or httpx.AsyncClient(timeout=12, headers={"User-Agent": "s33k3r-kalshi15/0.1 (paper)"})
    try:
        return result(await market(http, ticker))
    finally:
        if own:
            await http.aclose()
