"""Which markets the Kalshi mode can watch. BTC only for now.

To add another asset later (ETH, SOL, gold...), add one entry with its Kalshi 15-minute series and the
exchange symbols its candles come from. Everything else (pillars, sizing, journal, dashboard) is shared.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Asset:
    key: str            # short id used on the command line and in the URL: --asset btc
    name: str           # shown on the card
    series: str         # Kalshi 15-minute series ticker
    coinbase: str       # Coinbase product for candles
    kraken: str         # Kraken pair (fallback candles)
    bitstamp: str       # Bitstamp pair (second fallback)
    coin: str           # key in s33k3r.config.COINS, for live spot quotes from several exchanges


ASSETS: dict[str, Asset] = {
    "btc": Asset("btc", "BTC", "KXBTC15M", "BTC-USD", "XBTUSD", "btcusd", "btc"),
}
DEFAULT = "btc"


def get(key: str | None = None) -> Asset:
    key = (key or DEFAULT).lower()
    if key not in ASSETS:
        raise ValueError(f"unknown asset '{key}'. Available now: {', '.join(ASSETS)}")
    return ASSETS[key]
