"""Settings. Override any of these in a .env file next to README.md."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.split(" #", 1)[0]  # allow trailing comments
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _i(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


SIM = os.environ.get("S33K3R_SIM", "0") == "1"           # fake data, for testing the UI
KALSHI_API = os.environ.get("KALSHI_API", "https://api.elections.kalshi.com/trade-api/v2")

# Kalshi 15-minute series and price sources for each coin.
# "cf_index": the CF Benchmarks index the market settles on, read through Kalshi's API (needs your key).
# "candles": 1-minute history sources, tried in order. Spot quotes come from every listed exchange.
COINS = {
    "btc": {"cf_index": "BRTI", "name": "Bitcoin", "series": "KXBTC15M", "coinbase": "BTC-USD", "kraken": "XBTUSD",
            "bitstamp": "btcusd", "gemini": "btcusd", "candles": [("coinbase", "BTC-USD")]},
    "eth": {"cf_index": "ETHUSD_RTI", "name": "Ethereum", "series": "KXETH15M", "coinbase": "ETH-USD", "kraken": "ETHUSD",
            "bitstamp": "ethusd", "gemini": "ethusd", "candles": [("coinbase", "ETH-USD")]},
    "sol": {"cf_index": "SOLUSD_RTI", "name": "Solana", "series": "KXSOL15M", "coinbase": "SOL-USD", "kraken": "SOLUSD",
            "bitstamp": "solusd", "gemini": "solusd", "candles": [("coinbase", "SOL-USD")]},
    "xrp": {"cf_index": "XRPUSD_RTI", "name": "XRP", "series": "KXXRP15M", "coinbase": "XRP-USD", "kraken": "XRPUSD",
            "bitstamp": "xrpusd", "gemini": "xrpusd", "candles": [("coinbase", "XRP-USD")]},
    "doge": {"cf_index": "DOGEUSD_RTI", "name": "Dogecoin", "series": "KXDOGE15M", "coinbase": "DOGE-USD", "kraken": "XDGUSD",
             "bitstamp": "dogeusd", "gemini": "dogeusd", "candles": [("coinbase", "DOGE-USD")]},
    # Not on Coinbase. USDT-priced sources can sit a few hundredths of a percent off the USD index.
    "bnb": {"cf_index": "BNBUSD_RTI", "name": "BNB", "series": "KXBNB15M", "binanceus": "BNBUSD", "kraken": "BNBUSD",
            "kucoin": "BNB-USDT",
            "candles": [("binanceus", "BNBUSD"), ("kucoin", "BNB-USDT"), ("okx", "BNB-USDT")]},
    "hype": {"cf_index": "HYPEUSD_RTI", "name": "Hyperliquid", "series": "KXHYPE15M", "hyperliquid": "HYPE", "kraken": "HYPEUSD",
             "kucoin": "HYPE-USDT",
             "candles": [("kucoin", "HYPE-USDT"), ("okx", "HYPE-USDT"), ("hyperliquid", "HYPE")]},
}

COIN = "btc"
SYMBOLS = COINS["btc"]
SERIES = "KXBTC15M"
DB_PATH = ROOT / "data" / "s33k3r.db"


def use_coin(coin: str) -> None:
    """Point everything (Kalshi series, exchange symbols, data folder) at one coin.
    BTC keeps data/ as before; other coins get data/<coin>/ so nothing mixes."""
    global COIN, SYMBOLS, SERIES, DB_PATH
    coin = coin.lower()
    if coin not in COINS:
        raise SystemExit(f"Unknown coin '{coin}'. Choose from: {', '.join(COINS)}")
    COIN, SYMBOLS = coin, COINS[coin]
    SERIES = os.environ.get("S33K3R_SERIES") or SYMBOLS["series"]
    default_db = ROOT / "data" / "s33k3r.db" if coin == "btc" else ROOT / "data" / coin / "s33k3r.db"
    DB_PATH = Path(os.environ.get("S33K3R_DB") or default_db)


use_coin(os.environ.get("S33K3R_COIN", "btc"))
# Coins whose live grade-A calls feed the Proof page.
WATCH_COINS = [c.strip().lower() for c in os.environ.get("S33K3R_WATCH_COINS", "btc").split(",")
               if c.strip().lower() in COINS] or ["btc"]
HOST = os.environ.get("S33K3R_HOST", "127.0.0.1")
PORT = _i("S33K3R_PORT", 8000)

PRICE_POLL_SECS = _f("PRICE_POLL_SECS", 2.0)    # exchange prices
BOOK_POLL_SECS = _f("BOOK_POLL_SECS", 5.0)      # Kalshi order book recorder
FLOW_POLL_SECS = _f("FLOW_POLL_SECS", 5.0)      # Kalshi trade-flow recorder (public trades tape)
PORTFOLIO_POLL_SECS = _f("PORTFOLIO_POLL_SECS", 30.0)
KALSHI_POLL_SECS = _f("KALSHI_POLL_SECS", 2.0)  # Kalshi quotes
STALE_SECS = _f("STALE_SECS", 10.0)             # older than this = no signal
INDEX_POLL_SECS = _f("INDEX_POLL_SECS", 3.0)    # CF Benchmarks settlement index via Kalshi (each call = 50 read tokens)
USE_CF_INDEX = os.environ.get("USE_CF_INDEX", "1") != "0"

# Signal settings (Watch mode only shows ideas; it never places orders)
MIN_EDGE = _f("MIN_EDGE", 0.03)          # $ per contract after fees
MIN_SECS_LEFT = _f("MIN_SECS_LEFT", 20)  # ignore the last few seconds
MAX_SECS_LEFT = _f("MAX_SECS_LEFT", 840) # ignore the first minute
FEE_RATE = _f("FEE_RATE", 0.07)          # 0.07 taker; check kalshi.com/fee-schedule
FEE_CONTRACTS = _i("FEE_CONTRACTS", 10)  # order size used for fee rounding
SIGMA_FLOOR = _f("SIGMA_FLOOR", 0.00003) # per-second vol floor (~0.23%/hr)
