"""Data sources: coin spot price from several exchanges, and Kalshi 15-minute quotes.

All endpoints here are public and need no API keys.
The CF Benchmarks index that settles KXBTC15M is built from several
exchanges, so we take the median of the ones we can reach as a stand-in.
"""
from __future__ import annotations

import asyncio
import math
import random
import statistics
import time
from datetime import datetime, timezone

import httpx

from . import config, prices

UA = {"User-Agent": "s33k3r/0.1 (watch mode)"}


def parse_ts(s: str | None) -> float | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _num(x) -> float | None:
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _price(m: dict, key: str) -> float | None:
    """Kalshi prices: prefer the `<key>_dollars` string field, fall back to cents."""
    v = _num(m.get(f"{key}_dollars"))
    if v is not None:
        return v
    c = _num(m.get(key))
    return c / 100 if c is not None else None


def _start_price(m: dict) -> float | None:
    """The window's start price as Kalshi publishes it, from whichever field is filled."""
    for key in ("floor_strike", "reference_price_dollars", "reference_price",
                "opening_reference_price_dollars", "opening_reference_price"):
        v = _num(m.get(key))
        if v and v > 0:
            return v
    return None


def market_view(m: dict) -> dict:
    """Trim a Kalshi market object down to what the bot uses."""
    yb, ya, nb, na = (_price(m, k) for k in ("yes_bid", "yes_ask", "no_bid", "no_ask"))
    # A zero ask means nobody is offering; treat as missing.
    ya = ya if ya and ya > 0 else None
    na = na if na and na > 0 else None
    return {
        "ticker": m.get("ticker"),
        "title": m.get("title") or m.get("yes_sub_title") or "",
        "open_ts": parse_ts(m.get("open_time")),
        "close_ts": parse_ts(m.get("close_time")),
        "status": m.get("status"),
        "result": m.get("result") or "",
        "floor_strike": _start_price(m),
        "yes_bid": yb, "yes_ask": ya, "no_bid": nb, "no_ask": na,
        "yes_ask_size": _num(m.get("yes_ask_size_fp")),
        "no_ask_size": _num(m.get("no_ask_size_fp")),
        "volume": _num(m.get("volume_fp") or m.get("volume")),
    }


def parse_book(j: dict, depth: int = 10) -> dict:
    """Kalshi order book → best-first bid ladders for YES and NO.

    Kalshi only lists bids: a NO bid at X is the same as a YES ask at 1 − X.
    Returns {"yes": [[price, qty], …], "no": [[price, qty], …]} with the best (highest) bid first.
    """
    ob = j.get("orderbook_fp") or j.get("orderbook") or {}

    def side(name):
        lv = ob.get(f"{name}_dollars")
        if lv is not None:
            rows = [(_num(p), _num(q)) for p, q in lv]
        else:  # older cents format
            rows = [((_num(p) or 0) / 100, _num(q)) for p, q, *_ in (ob.get(name) or [])]
        rows = [(round(p, 4), q) for p, q in rows if p is not None and q]
        return [[p, q] for p, q in sorted(rows, key=lambda r: -r[0])[:depth]]

    return {"yes": side("yes"), "no": side("no")}


def book_quotes(book: dict) -> dict:
    """The prices you could really trade at right now, from the order book. A NO bid at X is a YES ask at 1 − X.
    Kalshi's market list has prices too, but on our recordings they ran about 25 seconds late (Dec 2026), which made
    the ask look about 6¢ cheaper than it was. A side with no bids gives no price, never an old one."""
    (yb, yq), (nb, nq) = ((book[s][0] if book.get(s) else (None, None)) for s in ("yes", "no"))
    return {"yes_bid": yb, "no_ask": None if yb is None else round(1 - yb, 4), "no_ask_size": yq,
            "no_bid": nb, "yes_ask": None if nb is None else round(1 - nb, 4), "yes_ask_size": nq}


def parse_trade(t: dict) -> dict | None:
    """One Kalshi trade → {ts, yes_price, count, side, id}.

    `side` is the taker's outcome: 'yes' = taker bought YES (sold NO),
    'no' = taker bought NO (sold YES). That's the buyer/seller flow.
    """
    ts = parse_ts(t.get("created_time"))
    yp = _num(t.get("yes_price_dollars"))
    if yp is None and t.get("yes_price") is not None:
        yp = _num(t.get("yes_price")) / 100
    n = _num(t.get("count_fp") if t.get("count_fp") is not None else t.get("count"))
    side = (t.get("taker_outcome_side") or t.get("taker_side") or "").lower()
    if ts is None or yp is None or not n or side not in ("yes", "no"):
        return None
    tid = t.get("trade_id") or t.get("id") or f"{ts}:{yp}:{n}:{side}"
    return {"ts": ts, "yes_price": yp, "count": n, "side": side, "id": str(tid)}


# --------------------------------------------------------------------------- real
def parse_index(j) -> list[tuple[float, float]]:
    """CF Benchmarks values from Kalshi's passthrough: {"data": {"payload": [{"time": ms, "value": "…"}]}}.
    Returns (unix_seconds, value) pairs, oldest first."""
    import json as _json
    d = j.get("data", j) if isinstance(j, dict) else j
    if isinstance(d, str):
        try:
            d = _json.loads(d)
        except ValueError:
            return []
    rows = d.get("payload", d) if isinstance(d, dict) else d
    if isinstance(rows, dict):
        rows = [rows]
    out = []
    for row in rows or []:
        try:
            t, v = float(row["time"]), float(row["value"])
        except (KeyError, TypeError, ValueError):
            continue
        if v > 0:
            out.append((t / 1000 if t > 1e11 else t, v))
    return sorted(out)


class LiveFeeds:
    @staticmethod
    def exchanges() -> dict:
        return prices.spot_sources()

    def __init__(self) -> None:
        self.http = httpx.AsyncClient(timeout=8.0, headers=UA)

    async def close(self) -> None:
        await self.http.aclose()

    async def btc_prices(self) -> dict[str, float]:
        """Live spot from every exchange that lists the coin (name kept from the BTC-only days)."""
        return await prices.spot(self.http)

    async def candles(self, granularity: int = 60, n: int = 300) -> list[dict]:
        """Recent candles (60 / 300 / 900 s), oldest first. The last one is still forming."""
        y = config.SYMBOLS
        if y.get("coinbase"):
            r = await self.http.get(f"https://api.exchange.coinbase.com/products/{y['coinbase']}/candles",
                                    params={"granularity": granularity})
            r.raise_for_status()
            rows = sorted(r.json(), key=lambda row: row[0])[-n:]
            return [{"t": float(t), "l": float(lo), "h": float(hi), "o": float(o),
                     "c": float(c), "v": float(v)} for t, lo, hi, o, c, v in rows]
        minutes = min(n * granularity // 60, 1500)
        now = time.time()
        _, ones = await prices.candles_range(self.http, now - minutes * 60, now)
        return (ones if granularity == 60 else prices.aggregate(ones, granularity))[-n:]

    async def orderbook(self, ticker: str, auth=None, depth: int = 10) -> dict:
        url = f"{config.KALSHI_API}/markets/{ticker}/orderbook"
        headers = auth.headers("GET", url) if auth else None
        r = await self.http.get(url, params={"depth": depth}, headers=headers)
        if r.status_code == 401:
            raise PermissionError("order book needs a Kalshi API key (add it to .env)")
        r.raise_for_status()
        return parse_book(r.json(), depth)

    async def trades(self, ticker: str, since_ts: float = 0.0, limit: int = 1000) -> list[dict]:
        """Recent public trades for a window, newest first, only those after `since_ts`.
        Public endpoint: works with or without an API key, so flow is recorded before the key is set."""
        url = f"{config.KALSHI_API}/markets/trades"
        r = await self.http.get(url, params={"ticker": ticker, "limit": limit})
        r.raise_for_status()
        out = []
        for t in r.json().get("trades") or []:
            d = parse_trade(t)
            if d and d["ts"] > since_ts:
                out.append(d)
        return out

    async def cf_index(self, auth, index_id: str) -> list[tuple[float, float]]:
        """The settlement index (last hour of values) through Kalshi's CF Benchmarks passthrough. Read-only."""
        url = f"{config.KALSHI_API}/cfbenchmarks/values"
        r = await self.http.get(url, params={"id": index_id}, headers=auth.headers("GET", url))
        if r.status_code in (401, 403):
            raise PermissionError(f"Kalshi said no ({r.status_code}): this key may not have CF Benchmarks access")
        r.raise_for_status()
        return parse_index(r.json())

    async def minute_close_at(self, ts: float) -> float | None:
        """1-minute close for the minute starting at `ts` (fallback strike)."""
        _, bars = await prices.candles_range(self.http, ts, ts + 60)
        bar = next((b for b in bars if b["t"] == ts), bars[0] if bars else None)
        return bar["c"] if bar else None

    async def coin_trades(self, coin: str, limit: int = 200) -> list[dict]:
        """Latest Coinbase trades for a coin, oldest first (for the second-by-second candles)."""
        from .bars import parse_coinbase_trades
        r = await self.http.get(f"https://api.exchange.coinbase.com/products/{config.COINS[coin]['coinbase']}/trades",
                                params={"limit": limit})
        r.raise_for_status()
        return parse_coinbase_trades(r.json())

    async def coin_candles(self, coin: str, tf: int, n: int = 300) -> list[dict]:
        """Candles for any coin, 1 minute to 1 day, oldest first."""
        from .bars import roll
        y, now = config.COINS[coin], time.time()
        if not y.get("coinbase"):                       # these sources only serve 1-minute candles
            _, ones = await prices.candles_range(self.http, now - min(n * tf, 86400), now, y["candles"])
            return roll(ones, tf)[-n:]
        gran = 3600 if tf == 14400 else tf              # Coinbase has no 4-hour candle: join four 1-hour ones
        rows: dict[float, list] = {}
        for page in range(4 if tf == 14400 else 1):
            end = now - page * 300 * gran
            r = await self.http.get(f"https://api.exchange.coinbase.com/products/{y['coinbase']}/candles",
                                    params={"granularity": gran, "start": prices._iso(end - 299 * gran), "end": prices._iso(end)})
            r.raise_for_status()
            rows.update({row[0]: row for row in r.json()})
        return roll([{"t": float(t), "l": float(lo), "h": float(hi), "o": float(o), "c": float(c), "v": float(v)}
                     for t, lo, hi, o, c, v in (rows[k] for k in sorted(rows))], tf)[-n:]

    async def open_markets(self, series: str | None = None) -> list[dict]:
        r = await self.http.get(f"{config.KALSHI_API}/markets",
                                params={"series_ticker": series or config.SERIES, "status": "open",
                                        "limit": 20})
        r.raise_for_status()
        return [market_view(m) for m in r.json().get("markets", [])]

    async def market(self, ticker: str) -> dict | None:
        r = await self.http.get(f"{config.KALSHI_API}/markets/{ticker}")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return market_view(r.json().get("market", {}))


# ---------------------------------------------------------------------------- sim
class SimFeeds:
    """Fake BTC + fake Kalshi windows on the real 15-minute clock.

    Lets you check the dashboard without network access: S33K3R_SIM=1.
    """

    def __init__(self) -> None:
        self.px = {"btc": 92_000.0, "eth": 3_200.0, "sol": 140.0, "xrp": 2.1, "doge": 0.15}.get(config.COIN, 100.0)
        self.last = time.time()
        self.sigma = 9e-5
        self.hist: list[tuple[float, float]] = []
        self.results: dict[str, str] = {}
        self.http = None
        self._others: dict[str, "SimFeeds"] = {}

    def _coin(self, coin: str) -> "SimFeeds":
        """A separate fake market for each other coin."""
        if coin == config.COIN:
            return self
        if coin not in self._others:
            o = self._others[coin] = SimFeeds()
            o.px = {"btc": 92_000.0, "eth": 3_200.0, "sol": 140.0, "xrp": 2.1, "doge": 0.15, "bnb": 640.0,
                    "hype": 38.0}.get(coin, 100.0)
        o = self._others[coin]
        o._step()
        return o

    def coin_price(self, coin: str) -> float:
        return self._coin(coin).px

    async def coin_trades(self, coin: str, limit: int = 200) -> list[dict]:
        o, now = self._coin(coin), time.time()
        if not hasattr(o, "_tr"):                       # a few minutes of made-up trades to start from
            p, o._tr, o._tid = o.px, [], 10_000
            for i in range(1500):
                p *= math.exp(random.gauss(0, o.sigma * 1.1))
                o._tr.append({"id": o._tid - i, "ts": now - i * 0.7, "price": p, "size": random.uniform(.001, .4)})
            o._tr.reverse()
        for _ in range(random.randint(1, 6)):
            o._tid += 1
            o._tr.append({"id": o._tid, "ts": now - random.random(), "price": o.px * (1 + random.gauss(0, 1.5e-5)),
                          "size": random.uniform(.001, .4)})
        o._tr = o._tr[-3000:]
        return o._tr[-limit:]

    async def coin_candles(self, coin: str, tf: int, n: int = 300) -> list[dict]:
        o = self._coin(coin)
        if tf <= 900:
            return (await o.candles(tf, n))[-n:]
        if not hasattr(o, "_big"):
            o._big = {}
        if tf not in o._big:
            p, rows, end = o.px, [], int(time.time() // tf * tf)
            for i in range(n):
                q = p * math.exp(random.gauss(0, o.sigma * math.sqrt(tf)))
                rows.append({"t": end - i * tf, "o": q, "c": p, "h": max(p, q) * 1.002, "l": min(p, q) * .998,
                             "v": random.uniform(50, 400)})
                p = q
            o._big[tf] = rows[::-1]
        return o._big[tf][-n:]

    async def close(self) -> None:
        pass

    def _step(self) -> None:
        now = time.time()
        dt = max(now - self.last, 0.0)
        self.px *= math.exp(random.gauss(0, self.sigma * math.sqrt(dt)))
        self.last = now
        self.hist.append((now, self.px))
        self.hist = [h for h in self.hist if h[0] > now - 3600]

    async def btc_prices(self) -> dict[str, float]:
        self._step()
        return {n: self.px * (1 + random.gauss(0, 2e-5)) for n in ("coinbase", "kraken", "bitstamp")}

    async def candles(self, granularity: int = 60, n: int = 300) -> list[dict]:
        ones = await self._minute_candles(max(n * granularity // 60, 300))
        if granularity == 60:
            return ones[-n:]
        out: list[dict] = []
        for c in ones:
            t = c["t"] // granularity * granularity
            if out and out[-1]["t"] == t:
                b = out[-1]
                b["h"], b["l"], b["c"], b["v"] = max(b["h"], c["h"]), min(b["l"], c["l"]), c["c"], b["v"] + c["v"]
            else:
                out.append({**c, "t": t})
        return out[-n:]

    async def _minute_candles(self, minutes: int = 300) -> list[dict]:
        """Fake history ending at the current price, plus real sim ticks per minute."""
        now_min = time.time() // 60 * 60
        if not hasattr(self, "_back"):
            px, back = self.px, []
            for _ in range(900):
                back.append(px)
                px *= math.exp(random.gauss(0, self.sigma * math.sqrt(60)))
            self._back = list(reversed(back))  # oldest first, ends near start price
            self._back_end = now_min
        out = []
        for i, c in enumerate(self._back):
            t = self._back_end - (len(self._back) - i) * 60
            prev = self._back[i - 1] if i else c
            hi, lo = max(c, prev), min(c, prev)
            out.append({"t": t, "o": prev, "h": hi * (1 + random.uniform(0, 3e-4)),
                        "l": lo * (1 - random.uniform(0, 3e-4)), "c": c, "v": random.uniform(5, 40)})
        by_min: dict[float, list[float]] = {}
        for t, p in self.hist:
            by_min.setdefault(t // 60 * 60, []).append(p)
        for t in sorted(by_min):
            ps = by_min[t]
            out.append({"t": t, "o": ps[0], "h": max(ps), "l": min(ps), "c": ps[-1],
                        "v": random.uniform(5, 40)})
        return out[-minutes:]

    async def minute_close_at(self, ts: float) -> float | None:
        before = [p for t, p in self.hist if ts <= t < ts + 60]
        return statistics.fmean(before) if before else None

    async def orderbook(self, ticker: str, auth=None, depth: int = 10) -> dict:
        coin = ticker.split("-")[0].lower()
        m = (await (self._coin(coin) if coin in config.COINS and coin != config.COIN else self).open_markets())[0]
        yb, nb = m["yes_bid"], m["no_bid"]
        lad = lambda best: [[round(best - 0.01 * i, 2), float(random.randint(20, 900))]  # noqa: E731
                            for i in range(depth) if best - 0.01 * i > 0]
        return {"yes": lad(yb), "no": lad(nb)}

    async def trades(self, ticker: str, since_ts: float = 0.0, limit: int = 1000) -> list[dict]:
        """A few fake trades each poll, leaning with the sim mid, so the flow recorder has data."""
        m = (await self.open_markets())[0]
        yp = m["yes_ask"] - 0.01
        now = time.time()
        out = []
        for i in range(random.randint(0, 5)):
            ts = now - random.uniform(0, 3)
            if ts <= since_ts:
                continue
            side = "yes" if random.random() < yp else "no"       # busier on the likelier side
            out.append({"ts": ts, "yes_price": round(yp, 2), "count": float(random.randint(1, 40)),
                        "side": side, "id": f"{ticker}:{ts:.3f}:{i}"})
        return out

    def _ticker(self, close_ts: float) -> str:
        d = datetime.fromtimestamp(close_ts, timezone.utc)
        return f"SIM-{d:%y%b%d%H%M}".upper()

    async def open_markets(self, series: str | None = None) -> list[dict]:
        coin = next((c for c, y in config.COINS.items() if y["series"] == series), None)
        if coin and self._coin(coin) is not self:
            return [{**m, "ticker": f"{coin.upper()}-{m['ticker']}"} for m in await self._coin(coin).open_markets()]
        now = time.time()
        close_ts = (now // 900 + 1) * 900
        open_ts = close_ts - 900
        from .model import fair_prob_yes  # local import to avoid a cycle
        strike = getattr(self, "_strike", {}).get(close_ts)
        if strike is None:
            # keep the last few rounds, so they can settle after the next one starts
            self._strike = dict([*getattr(self, "_strike", {}).items(), (close_ts, self.px)][-8:])
            strike = self.px
        p = fair_prob_yes(self.px, strike, self.sigma, close_ts - now)
        mid = min(max(p + random.gauss(0, 0.04), 0.02), 0.98)
        ya, na = round(mid + 0.01, 2), round(1 - mid + 0.01, 2)
        return [{
            "ticker": self._ticker(close_ts), "title": "SIM: BTC up in next 15 mins?",
            "open_ts": open_ts, "close_ts": close_ts, "status": "active", "result": "",
            "floor_strike": strike, "yes_bid": round(1 - na, 2), "yes_ask": ya,
            "no_bid": round(1 - ya, 2), "no_ask": na, "yes_ask_size": 250.0,
            "no_ask_size": 250.0, "volume": 1000.0,
        }]

    async def market(self, ticker: str) -> dict | None:
        for close_ts, strike in getattr(self, "_strike", {}).items():
            if self._ticker(close_ts) == ticker and time.time() > close_ts:
                last = [p for t, p in self.hist if close_ts - 60 <= t < close_ts]
                res = "yes" if (statistics.fmean(last) if last else self.px) >= strike else "no"
                return {"ticker": ticker, "result": res, "status": "finalized"}
        return {"ticker": ticker, "result": "", "status": "closed"}


def make_feeds():
    return SimFeeds() if config.SIM else LiveFeeds()
