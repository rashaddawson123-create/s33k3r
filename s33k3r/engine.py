"""Watch-mode engine: polls prices and Kalshi, prices the live window,
records everything, and keeps a state snapshot for the dashboard."""
from __future__ import annotations

import asyncio
import math
import statistics
import time
from collections import deque

from . import config
from .feeds import book_quotes, make_feeds
from . import blend, indicators, rules as rules_mod, strategies as strat_mod
from .model import edge, fair_prob_yes, sigma_from_closes
from .kalshi_auth import KalshiAuth
from .calls import CallLog
from .store import Store

TIMEFRAMES = (60, 300, 900)


class Engine:
    def __init__(self) -> None:
        self.feeds = make_feeds()
        self.store = Store(config.DB_PATH)
        self.samples: deque[tuple[float, float]] = deque(maxlen=3000)  # (ts, btc) exchange median
        self.index: deque[tuple[float, float]] = deque(maxlen=5000)    # (ts, value) CF Benchmarks settlement index
        self.index_status = "off"
        self.index_saved = False
        self._settle_cache: dict = {}
        self.sources: dict[str, float] = {}
        self.price_ts = 0.0
        self.kalshi_ts = 0.0
        self.sigma: float | None = None
        self.candles: list[dict] = []
        self.setup_events: dict[str, list] = {}
        self.tf_candles: dict[int, list[dict]] = {tf: [] for tf in TIMEFRAMES}
        self.strategies = strat_mod.load()
        self.rules = self._primary()["rules"]          # rules of the strategy shown on the main signal
        self.strat_state: dict[str, dict] = {}         # latest decision per strategy
        self._last_sig: dict[str, str] = {}
        self._last_log: dict[str, tuple] = {}
        self.calls = CallLog(self.store.db, config.FEE_RATE)
        self.book: dict | None = None
        self.book_ts = 0.0
        self.book_ticker = ""
        self.flow: dict | None = None            # live buyer/seller trade flow for the current window
        self.flow_ts = 0.0
        self._flow_ticker = ""                   # per-window accumulators (reset when the window changes)
        self._flow_seen: set[str] = set()
        self._flow_yes = self._flow_no = 0.0
        self._flow_n = 0
        self._flow_last: float | None = None
        self.portfolio: dict | None = None
        if config.SIM:  # sample account so the layout can be checked without a real key
            from .portfolio import summarize
            now = time.time()
            iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
            self.portfolio = {**summarize(
                {"balance_dollars": "84.20", "portfolio_value_dollars": "4.40"},
                {"market_positions": [{"ticker": "SIM-SAMPLE", "position_fp": "-10.00",
                                       "market_exposure_dollars": "4.4000"}]},
                [{"ticker": "SIM-SAMPLE", "outcome_side": "no", "count_fp": "10.00", "yes_price_dollars": "0.56",
                  "no_price_dollars": "0.44", "is_taker": False, "fee_cost": "0.0200", "created_time": iso(now - 300)}],
                [{"ticker": "S1", "market_result": "yes", "yes_total_cost_dollars": "4.80", "no_total_cost_dollars": "0",
                  "revenue": 1000, "fee_cost": "0.18", "settled_time": iso(now - 3600)},
                 {"ticker": "S2", "market_result": "no", "yes_total_cost_dollars": "5.10", "no_total_cost_dollars": "0",
                  "revenue": 0, "fee_cost": "0.18", "settled_time": iso(now - 7200)}], now), "sample": True}
        try:
            self.auth = None if config.SIM else KalshiAuth.from_env()
            self.auth_error = None
        except Exception as e:  # noqa: BLE001  bad key file shouldn't stop the watch bot
            self.auth, self.auth_error = None, f"{type(e).__name__}: {e}"[:200]
        self.notes: list[str] = []
        self.blend_model = blend.load_model()
        self._blend_checked = time.time()
        self.market: dict | None = None
        self.strike: float | None = None
        self.strike_source = ""
        self.series: list[list[float | None]] = []  # [secs_in, p_fair, kalshi_mid, btc]
        self.last_tick: dict = {}
        self.errors: dict[str, str] = {}
        self._tasks: list[asyncio.Task] = []
        self._last_signal = ""

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        loops = (self._price_loop, self._candle_loop, self._kalshi_loop, self._settle_loop,
                 self._book_loop, self._flow_loop, self._portfolio_loop, self._index_loop)
        self._tasks = [asyncio.create_task(self._guard(f), name=f.__name__.strip("_").replace("_loop", ""))
                       for f in loops]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await self.feeds.close()

    async def _guard(self, fn) -> None:
        """Keep a loop alive through network errors."""
        name = fn.__name__.strip("_")
        while True:
            try:
                await fn()
                return                       # a loop that finishes on purpose (e.g. no API key) stays done
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.errors[name] = f"{type(e).__name__}: {e}"[:200]
                await asyncio.sleep(30 if name in ("portfolio_loop", "index_loop") else 3)

    # ---------------------------------------------------------------------- loops
    async def _price_loop(self) -> None:
        while True:
            prices = await self.feeds.btc_prices()
            if prices:
                self.sources = prices
                self.samples.append((time.time(), statistics.median(prices.values())))
                self.price_ts = time.time()
                self.errors.pop("price_loop", None)
            else:
                self.errors["price_loop"] = "no exchange answered"
            await asyncio.sleep(config.PRICE_POLL_SECS)

    async def _index_loop(self) -> None:
        """The index Kalshi settles on (CF Benchmarks RTI), read through Kalshi's API with your key.
        When it's fresh, the bot prices off it instead of its own exchange median."""
        idx = config.SYMBOLS.get("cf_index")
        if config.SIM or not config.USE_CF_INDEX or not idx:
            self.index_status = "off"
            return
        while True:
            if not self.auth:
                self.index_status = "needs your Kalshi key"
                await asyncio.sleep(10)
                continue
            try:
                pts = await self.feeds.cf_index(self.auth, idx)
            except PermissionError as e:
                self.index_status = str(e)
                await asyncio.sleep(300)
                continue
            last = self.index[-1][0] if self.index else 0
            new = [p for p in pts if p[0] > last]
            self.index.extend(new)
            if not self.index_saved:          # first read after start: keep the whole hour Kalshi sent
                new, self.index_saved = pts, True
            if new:
                self.store.add_index(new)
            self.index_status = "live" if self._index_fresh() else "no recent values"
            self.errors.pop("index_loop", None)
            await asyncio.sleep(config.INDEX_POLL_SECS)

    def _index_fresh(self, now: float | None = None) -> bool:
        return bool(self.index) and (now or time.time()) - self.index[-1][0] <= config.STALE_SECS

    def _spot(self, now: float) -> tuple[float | None, str]:
        if self._index_fresh(now):
            return self.index[-1][1], "cf index"
        return (self.samples[-1][1] if self.samples else None), "exchange median"

    async def _candle_loop(self) -> None:
        """Candles for volatility (1m) and the chart's timeframes (1m / 5m / 15m)."""
        while True:
            for tf in TIMEFRAMES:
                try:
                    got = await self.feeds.candles(tf, 300)
                    if got:
                        self.tf_candles[tf] = got
                except Exception as e:  # noqa: BLE001
                    self.errors[f"candles_{tf // 60}m"] = f"{type(e).__name__}: {e}"[:200]
                else:
                    self.errors.pop(f"candles_{tf // 60}m", None)
            candles = self.tf_candles[60]
            if candles:
                self.candles = candles
                try:
                    from . import setups as setups_mod
                    done = candles[:-1]                       # finished bars only
                    self.setup_events = {k: setups_mod.events(k, done) for k in setups_mod.SETUPS}
                except Exception as e:  # noqa: BLE001
                    self.errors["setups"] = f"{type(e).__name__}: {e}"[:200]
                s = sigma_from_closes([c["c"] for c in candles[:-1]][-60:])  # finished bars
                if s:
                    self.sigma = max(s, config.SIGMA_FLOOR)
                self.errors.pop("candle_loop", None)
            await asyncio.sleep(15)

    async def _kalshi_loop(self) -> None:
        while True:
            markets = await self.feeds.open_markets()
            now = time.time()
            live = [m for m in markets
                    if m["open_ts"] and m["close_ts"] and m["open_ts"] <= now < m["close_ts"]]
            live.sort(key=lambda m: m["close_ts"])
            if live:
                m = live[0]
                # The list says which window is open, but its prices run late, so prices come from the order book.
                # If the book can't be read this raises, and nothing is recorded at an old price.
                asked = time.time()
                book = await self.feeds.orderbook(m["ticker"], self.auth)
                got = time.time()
                if got - asked > config.STALE_SECS or got >= m["close_ts"]:
                    continue                     # the computer slept mid-request, or the window just closed
                self.book, self.book_ticker, self.book_ts = book, m["ticker"], got
                await self._on_market({**m, **book_quotes(book)})
                self.kalshi_ts = got
                self.errors.pop("kalshi_loop", None)
            else:
                self.market = None
                self.errors["kalshi_loop"] = f"no open {config.SERIES} window right now"
            await asyncio.sleep(config.KALSHI_POLL_SECS)

    async def _settle_loop(self) -> None:
        while True:
            tickers = set(self.store.unsettled(time.time() - 5)) | set(self.calls.unsettled_tickers(time.time() - 5))
            for ticker in tickers:
                m = await self.feeds.market(ticker)
                if m and m.get("result") in ("yes", "no"):
                    self.store.set_window(ticker, result=m["result"])
                    self.calls.settle(ticker, m["result"])
            await asyncio.sleep(30)

    # -------------------------------------------------------------------- pricing
    def _avg_between(self, a: float, b: float) -> float | None:
        """Average price in [a, b): the settlement index when we have it there, else our exchange median."""
        xs = [p for t, p in self.index if a <= t < b]
        if xs and (len(xs) >= 30 or self._index_fresh()):
            return statistics.fmean(xs)
        xs = [p for t, p in self.samples if a <= t < b]
        return statistics.fmean(xs) if xs else None

    def _index_avg(self, a: float, b: float, min_pts: int = 30) -> float | None:
        xs = [p for t, p in self.index if a <= t < b]
        return statistics.fmean(xs) if len(xs) >= min_pts else None

    async def _resolve_strike(self, m: dict) -> None:
        if m["floor_strike"]:
            self.strike, self.strike_source = m["floor_strike"], "kalshi"
            return
        cf = self._index_avg(m["open_ts"] - 60, m["open_ts"])
        if cf:  # the same 60-second average Kalshi uses, from the same index
            self.strike, self.strike_source = cf, "cf index avg"
            return
        own = self._avg_between(m["open_ts"] - 60, m["open_ts"])
        if own:
            self.strike, self.strike_source = own, "recorded avg"
            return
        try:
            cb = await self.feeds.minute_close_at(m["open_ts"] - 60)
        except Exception:  # noqa: BLE001
            cb = None
        if cb:
            self.strike, self.strike_source = cb, "coinbase 1m (approx)"

    async def _on_market(self, m: dict) -> None:
        new = self.market is None or self.market["ticker"] != m["ticker"]
        self.market = m
        if new:
            self.strike, self.strike_source, self.series = None, "", []
            self._last_signal = ""
        before = (self.strike, self.strike_source)
        if (self.strike is None or (m["floor_strike"] and self.strike_source != "kalshi")
                or (self.strike_source not in ("kalshi", "cf index avg")
                    and self._index_avg(m["open_ts"] - 60, m["open_ts"]))):
            await self._resolve_strike(m)
        if new or (self.strike, self.strike_source) != before:
            self.store.upsert_window({**m, "strike": self.strike, "strike_source": self.strike_source})
        self._tick()

    def _tick(self) -> None:
        m, now = self.market, time.time()
        if not m:
            return
        secs_left = m["close_ts"] - now
        btc, price_source = self._spot(now)
        obs = self._avg_between(m["close_ts"] - 60, now) if secs_left < 60 else None

        p_math = None
        if btc and self.strike and self.sigma:
            p_math = fair_prob_yes(btc, self.strike, self.sigma, secs_left, obs)

        mid = None
        if m["yes_bid"] is not None and m["yes_ask"] is not None:
            mid = (m["yes_bid"] + m["yes_ask"]) / 2

        # blended model (Kalshi price + our math + momentum…), re-read when retrained
        if now - self._blend_checked > 60:
            self.blend_model, self._blend_checked = blend.load_model(), now
        p_blend = None
        if self.blend_model and p_math is not None and mid is not None and btc:
            closes = [c["c"] for c in self.candles[:-1]][-60:] + [btc]
            p_blend = blend.live_prob(self.blend_model, secs_left, p_math, mid, m["yes_bid"], m["yes_ask"],
                                      closes, self.sigma)
        passed = bool(self.blend_model and self.blend_model.get("gate", {}).get("passed"))
        ind = indicators.compute(self.candles, btc, m["open_ts"], self.strike, self.sigma, secs_left)
        stale = ((now - self.price_ts > config.STALE_SECS and price_source != "cf index")) or p_math is None
        move = math.log(btc / self.strike) if btc and self.strike else None

        # every strategy decides on the same snapshot; the primary one drives the main signal
        primary = self._primary()
        prev_results = (self.store.prev_results(m["open_ts"])
                        if any(st["rules"].get("entry") == "streak" for st in self.strategies) else [])
        for st in self.strategies:
            r = st["rules"]
            wants_blend = r.get("model") == "blend"
            watch_only = wants_blend and not passed and bool(r.get("watch_unproven"))
            use_blend = wants_blend and (passed or watch_only) and p_blend is not None
            p_s = p_blend if use_blend else p_math
            e_y = edge(p_s, m["yes_ask"], config.FEE_CONTRACTS, config.FEE_RATE) if p_s is not None else None
            e_n = edge(1 - p_s, m["no_ask"], config.FEE_CONTRACTS, config.FEE_RATE) if p_s is not None else None
            sig, notes = rules_mod.evaluate(r, {
                "stale": stale, "p": p_s, "secs_left": secs_left, "yes_bid": m["yes_bid"], "yes_ask": m["yes_ask"],
                "no_ask": m["no_ask"], "edge_yes": e_y, "edge_no": e_n, "ind": ind, "move": move,
                "confirm": self._confirm(btc, now, int(r.get("confirm_minutes") or 3)),
                "strike_est": self.strike_source not in ("kalshi", "cf index avg"),
                "recent_sides": self._recent_sides(st["id"], r), "prev_results": prev_results, "now": now,
                "setups": {k: (v[-1] if v else None) for k, v in self.setup_events.items()}})
            if wants_blend and not use_blend:
                if sig in ("YES", "NO"):
                    sig = "NO TRADE"
                notes = notes + ["blend not used: " + ("it didn't pass its test" if self.blend_model and not passed
                                 else "no trained blend yet (python -m s33k3r.blend)" if not self.blend_model
                                 else "missing inputs this tick")]
            if use_blend and watch_only:
                notes = notes + ["not proven yet: watch only, don't trade on it"]
            fresh_s = sig in ("YES", "NO") and sig != self._last_sig.get(st["id"])
            self._last_sig[st["id"]] = sig
            agree = self._agree(sig) if sig in ("YES", "NO") else 0
            edge_called = (e_y if sig == "YES" else e_n) if sig in ("YES", "NO") else None
            self.strat_state[st["id"]] = {"signal": sig, "notes": notes, "p": p_s, "edge_yes": e_y, "edge_no": e_n,
                                          "grade": rules_mod.grade(edge_called, agree) if sig in ("YES", "NO") else None,
                                          "egrade": rules_mod.grade(edge_called) if sig in ("YES", "NO") else None,
                                          "model_used": "blend" if use_blend else "math"}
            self._log_scan(now, m["ticker"], secs_left, st, sig, notes, e_y, e_n)
            if fresh_s and st["active"]:
                self.calls.add(m["ticker"], m["close_ts"], sig,
                               {"yes_ask": m["yes_ask"], "no_ask": m["no_ask"], "p_fair": p_s, "secs_left": secs_left,
                                "edge_yes": e_y, "edge_no": e_n, "btc": btc, "agree": agree}, strategy=st["id"])
            if st is primary:
                fresh, signal, self.notes = fresh_s, sig, notes
                p, e_yes, e_no, use_main_blend = p_s, e_y, e_n, use_blend
        use_blend = use_main_blend
        self._last_signal = signal

        # checkpoints for the scoreboard (first tick at/after 5m and 1m left)
        if p is not None and mid is not None:
            row = next((w for w in self.store.recent_windows(3) if w["ticker"] == m["ticker"]), None)
            if row:
                if secs_left <= 300 and row["p_5m"] is None:
                    self.store.set_window(m["ticker"], p_5m=p, mkt_5m=mid)
                if secs_left <= 60 and row["p_1m"] is None:
                    self.store.set_window(m["ticker"], p_1m=p, mkt_1m=mid)

        self.series.append([round(900 - secs_left, 1), p, mid, btc])
        self.last_tick = {
            "ts": now, "ticker": m["ticker"], "secs_left": secs_left, "btc": btc,
            "btc_sources": self.sources, "price_source": price_source, "strike": self.strike, "sigma": self.sigma,
            "p_fair": p, "yes_bid": m["yes_bid"], "yes_ask": m["yes_ask"],
            "no_bid": m["no_bid"], "no_ask": m["no_ask"],
            "yes_ask_size": m["yes_ask_size"], "no_ask_size": m["no_ask_size"],
            "edge_yes": e_yes, "edge_no": e_no, "signal": signal, "ind": ind,
            "p_math": p_math, "p_blend": p_blend, "model_used": "blend" if use_blend else "math",
        }
        self.store.add_tick({**self.last_tick, "ind": {**(ind or {}), "quotes": "book"}})   # marks real prices
        if fresh:
            self.store.bump_signals(m["ticker"])

    # ----------------------------------------------------------------- strategies
    HEADLINE = "early_blend"                             # the proven edge drives the main signal

    def _headline(self) -> dict | None:
        """The one call worth acting on: the Early-blend strategy's signal, flagged `take` only when
        it's grade A on edge alone (the setup the year of data showed clears zero). Everything else is watching."""
        st = next((s for s in self.strategies if s["id"] == self.HEADLINE and s["active"]), None)
        if not st:
            return None
        ss = self.strat_state.get(self.HEADLINE) or {}
        sig = ss.get("signal")
        eg = ss.get("egrade")
        tedge = (ss.get("edge_yes") if sig == "YES" else ss.get("edge_no")) if sig in ("YES", "NO") else None
        # maker entry: post a limit at (or a tick above) the best bid instead of paying the ask —
        # you skip the spread, so the edge is bigger. Trade-off: your limit might not fill.
        m = self.market
        maker_px = maker_edge = taker_px = None
        if m and sig in ("YES", "NO") and ss.get("p") is not None:
            p_side = ss["p"] if sig == "YES" else 1 - ss["p"]
            taker_px = m["yes_ask"] if sig == "YES" else m["no_ask"]
            bid = m["yes_bid"] if sig == "YES" else m["no_bid"]
            if bid is not None and taker_px is not None and bid < taker_px:
                maker_px = round(bid + 0.01, 2)                 # improve the best bid by a tick…
                if maker_px >= taker_px:
                    maker_px = round(bid, 2)                     # …unless the spread is one tick: just join the bid
                maker_edge = edge(p_side, maker_px, config.FEE_CONTRACTS, config.FEE_RATE)
        return {"strategy": self.HEADLINE, "name": st["name"], "signal": sig, "grade": eg,
                "take": sig in ("YES", "NO") and eg == "A", "edge": tedge,
                "maker_price": maker_px, "maker_edge": maker_edge, "taker_price": taker_px,
                "model_used": ss.get("model_used"), "notes": ss.get("notes") or []}

    def _primary(self) -> dict:
        act = [s for s in self.strategies if s["active"]]
        return next((s for s in act if s["id"] == self.HEADLINE), act[0] if act else self.strategies[0])

    def _confirm(self, btc: float | None, now: float, minutes: int) -> float | None:
        """Log change over the last `minutes` (live samples, else 1-minute candles)."""
        if not btc:
            return None
        target = now - 60 * minutes
        past = [p for t, p in self.samples if abs(t - target) <= 20]
        if past:
            return math.log(btc / past[len(past) // 2])
        older = [c for c in self.candles if c["t"] + 60 <= target + 30]
        return math.log(btc / older[-1]["c"]) if older else None

    def _recent_sides(self, sid: str, r: dict) -> list[str]:
        if not r.get("side_balance"):
            return []
        return self.calls.recent_sides(sid, int(r.get("side_balance_n", 10)))

    def _log_scan(self, now, ticker, secs_left, st, sig, notes, e_y, e_n) -> None:
        """'Why no trade?' log: a row when a strategy's decision or reason changes (or every minute)."""
        reason = "; ".join(notes) if notes else {
            "WAIT": "outside its time window", "STALE": "missing or old data",
            "NO TRADE": "no side has enough edge"}.get(sig, "")
        if sig in ("YES", "NO"):
            e = e_y if sig == "YES" else e_n
            reason = f"edge {e * 100:+.1f}¢" + (f"; {reason}" if reason else "")
        key = (sig, reason)
        last = self._last_log.get(st["id"])
        if last and last[0] == key and now - last[1] < 60:
            return
        self._last_log[st["id"]] = (key, now)
        self.store.add_scan(now, ticker, secs_left, st["id"], sig, reason)

    def set_strategies(self, items: list[dict]) -> list[dict]:
        self.strategies = items
        self.rules = self._primary()["rules"]
        return items

    def set_rules(self, new: dict) -> dict:
        """Old single-rules endpoint: edits the primary strategy's rules."""
        self.set_strategies(strat_mod.update(self._primary()["id"], {"rules": new}))
        return self.rules

    # ---------------------------------------------------------------------- views
    async def _book_loop(self) -> None:
        """Record Kalshi's order book (top 10 levels each side) every few seconds."""
        saved = 0.0
        while True:
            m = self.market                      # the Kalshi loop reads the book; this saves it
            if m and self.book and self.book_ticker == m["ticker"] and self.book_ts > saved:
                saved = self.book_ts
                self.store.add_book(saved, m["ticker"], m["close_ts"] - saved, self.book)
                self.errors.pop("book_loop", None)
            await asyncio.sleep(config.BOOK_POLL_SECS)

    async def _flow_loop(self) -> None:
        """Record buyer/seller trade flow — who's hitting the ask — cumulatively for every window.
        This is the one signal we can't backtest (history has no tick-by-tick trades), so we build it live."""
        while True:
            m = self.market
            if m:
                if m["ticker"] != self._flow_ticker:       # new window → start a fresh tally
                    self._flow_ticker = m["ticker"]
                    self._flow_seen = set()
                    self._flow_yes = self._flow_no = 0.0
                    self._flow_n = 0
                    self._flow_last = None
                got = 0
                for d in await self.feeds.trades(m["ticker"]):
                    if d["id"] in self._flow_seen:
                        continue
                    self._flow_seen.add(d["id"])
                    if d["side"] == "yes":
                        self._flow_yes += d["count"]
                    else:
                        self._flow_no += d["count"]
                    self._flow_n += 1
                    self._flow_last = d["yes_price"]
                    got += 1
                now = time.time()
                tot = self._flow_yes + self._flow_no
                self.flow = {"ticker": m["ticker"], "yes_vol": self._flow_yes, "no_vol": self._flow_no,
                             "trades": self._flow_n, "last_price": self._flow_last,
                             "yes_share": (self._flow_yes / tot) if tot else None,
                             "secs_left": m["close_ts"] - now}
                self.flow_ts = now
                if got:                                     # only save a snapshot when something changed
                    self.store.add_flow(now, m["ticker"], m["close_ts"] - now,
                                        self._flow_yes, self._flow_no, self._flow_n, self._flow_last)
                self.errors.pop("flow_loop", None)
            await asyncio.sleep(config.FLOW_POLL_SECS)

    async def _portfolio_loop(self) -> None:
        """Your real Kalshi account (read-only), if an API key is set up."""
        if not self.auth:
            return
        from .portfolio import Portfolio
        pf = Portfolio(self.auth, self.feeds.http)
        while self.auth:
            pf.auth = self.auth
            self.portfolio = await pf.snapshot()
            self.errors.pop("portfolio_loop", None)
            await asyncio.sleep(config.PORTFOLIO_POLL_SECS)

    def state(self) -> dict:
        now = time.time()
        m = self.market
        t = dict(self.last_tick) if m else {}
        if m:
            t["secs_left"] = max(m["close_ts"] - now, 0)
        return {
            "mode": "SIM" if config.SIM else "WATCH",
            "coin": config.COIN, "series_ticker": config.SERIES,
            "now": now,
            "market": m,
            "tick": t,
            "strike_source": self.strike_source,
            "mid": ((m["yes_bid"] + m["yes_ask"]) / 2) if m and m["yes_bid"] is not None
                   and m["yes_ask"] is not None else None,
            "series": self.series[-500:],
            "price_age": now - self.price_ts if self.price_ts else None,
            "index": {"id": config.SYMBOLS.get("cf_index"), "status": self.index_status,
                      "saved": self.store.index_rows(),
                      "value": self.index[-1][1] if self.index else None,
                      "age": now - self.index[-1][0] if self.index else None},
            "kalshi_age": now - self.kalshi_ts if self.kalshi_ts else None,
            "errors": self.errors,
            "book": self.book if (self.book and time.time() - self.book_ts < 30) else None,
            "book_rows": self.store.book_rows(),
            "flow": self.flow if (self.flow and time.time() - self.flow_ts < 30) else None,
            "flow_rows": self.store.flow_rows(),
            "portfolio": self.portfolio or {"connected": False, "error": self.auth_error,
                                            "configured": bool(self.auth)},
            "settings": {**self.rules, "fee_rate": config.FEE_RATE},
            "notes": self.notes if m else [],
            "primary": self._primary()["id"],
            "headline": self._headline() if m else None,
            "strategies": [{"id": st["id"], "name": st["name"], "active": st["active"],
                            **{k: v for k, v in (self.strat_state.get(st["id"]) or {}).items()}}
                           for st in self.strategies] if m else [],
            "trends": self._trends(),
            "macd_hist": self._macd_hist(),
            "blend": {"trained": self.blend_model.get("trained"), "windows": self.blend_model.get("windows"),
                      "passed": bool(self.blend_model.get("gate", {}).get("passed"))} if self.blend_model else None,
        }

    def _trends(self) -> dict:
        """Trend (EMA 9 vs 21) on 1, 3, 5 and 15-minute candles, finished bars only."""
        ones = [c["c"] for c in (self.tf_candles.get(60) or [])[:-1]]
        threes = ones[len(ones) % 3 + 2::3] if ones else []          # every 3rd close, ending on the latest
        return {"1m": indicators.trend_of(ones), "3m": indicators.trend_of(threes),
                "5m": indicators.trend_of([c["c"] for c in (self.tf_candles.get(300) or [])[:-1]]),
                "15m": indicators.trend_of([c["c"] for c in (self.tf_candles.get(900) or [])[:-1]])}

    def _agree(self, side: str) -> int:
        """How many independent signals point the same way as the call: trend (3m/5m), MACD, order-book lean.
        Feeds the call's grade — more agreement bumps it up a tier."""
        want = "up" if side == "YES" else "down"
        n = 0
        tr = self._trends()
        n += sum(1 for k in ("3m", "5m") if tr.get(k) == want)
        mh = self._macd_hist()
        if mh is not None and ((mh > 0) == (side == "YES")):
            n += 1
        b = self.book
        if b and b.get("yes") and b.get("no"):
            dy = sum(r[1] for r in b["yes"]); dn = sum(r[1] for r in b["no"])
            share = dy / max(dy + dn, 1)
            if (share > 0.58 and side == "YES") or (share < 0.42 and side == "NO"):
                n += 1
        return n

    def _macd_hist(self) -> float | None:
        closes = [c["c"] for c in (self.tf_candles.get(60) or [])]
        if len(closes) < 35:
            return None
        return indicators.macd_series(closes)[2][-1]

    async def settlements(self, start: float, end: float) -> dict:
        """Your settled Kalshi results between two times (read-only), for the portfolio calendar."""
        if not self.auth:
            return {"connected": False, "rows": []}
        key = (int(start), int(end))
        hit = self._settle_cache.get(key)
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        from .portfolio import Portfolio, settlement_rows
        pf = Portfolio(self.auth, self.feeds.http)
        raw = await pf._all("/portfolio/settlements", "settlements",
                            {"min_ts": int(start), "max_ts": int(end)}, max_pages=25)
        out = {"connected": True, "rows": settlement_rows(raw)}
        self._settle_cache[key] = (time.time(), out)
        return out

    def chart(self, tf: int = 60) -> dict:
        tf = tf if tf in TIMEFRAMES else 60
        m = self.market
        out = indicators.chart_payload(
            self.tf_candles.get(tf) or [], list(self.samples)[-600:],
            m["open_ts"] if m else None, m["close_ts"] if m else None, self.strike,
            period=tf, sigma=self.sigma, now=time.time())
        since = out["bars"][0]["time"] if out["bars"] else time.time() - 7200
        out["odds"] = self.store.minute_odds(since) if tf == 60 else []
        out["results"] = self.store.results_since(since)
        out["calls"] = self.calls.markers(since)
        out["price"] = self._dense_price(since)
        return out

    def _dense_price(self, since: float) -> list[dict]:
        """A smooth, high-resolution price line (one point per second) for the near view:
        the CF Benchmarks index Kalshi settles on when we have it (smoothest and most accurate),
        otherwise the exchange median. Candles stay for the long views."""
        idx = [(int(t), v) for t, v in self.index if t >= since]
        pts = idx if len(idx) >= 30 else [(int(t), p) for t, p in self.samples if t >= since]
        by_sec: dict[int, float] = {}
        for t, v in pts:
            by_sec[t] = v                       # one point per second, last value wins
        return [{"time": t, "value": round(v, 2)} for t, v in sorted(by_sec.items())]

    def calls_state(self) -> dict:
        """How the bot's calls did: all strategies together, today and all time, plus each strategy."""
        day = time.time() - 86400
        out = self.calls.summary()                       # every switched-on strategy's calls together
        out["today"] = {k: v for k, v in self.calls.summary(since=day).items() if k not in ("open", "recent")}
        out["strategies"] = [{"id": st["id"], "name": st["name"], "active": st["active"],
                              **{k: v for k, v in self.calls.summary(st["id"]).items() if k not in ("open", "recent")}}
                             for st in self.strategies]
        hid = self.HEADLINE
        hname = next((st["name"] for st in self.strategies if st["id"] == hid), hid)
        out["watch"] = {"strategy": hid, "name": hname, "target_per_contract": 0.05,   # backtest: grade A ≈ +5¢
                        "all": self.calls.grade_a_by_edge(hid),
                        "today": self.calls.grade_a_by_edge(hid, since=day)}
        return out

    def history(self) -> dict:
        return {"windows": self.store.recent_windows(12), "score": self.store.scoreboard()}
