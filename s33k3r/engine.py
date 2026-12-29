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
from . import watchdog, blend, indicators, rules as rules_mod, strategies as strat_mod, proof, levels as levels_mod
from .moments import Moments
from .model import edge, fair_prob_yes, sigma_from_closes, taker_fee_per_contract
from .kalshi_auth import KalshiAuth
from .bars import BarDesk
from .calls import CallLog
from .markets import Markets
from .practice import Practice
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
        self.moments = Moments(self.store.db)
        self.practice = Practice(self.store.db, config.FEE_RATE)
        self.started = time.time()
        self.flow_ok = 0.0                       # when the trade recorder last got an answer
        self.beat: dict = {"on": bool(watchdog.url()), "ok": None, "missed": None}
        self.desk = BarDesk(self.feeds)                    # candles for the charts
        self.markets = Markets(self.feeds)
        self._last_minute: deque[tuple[float, str, float]] = deque(maxlen=5000)   # (ts, side, contracts) Kalshi trades
        self._lv: tuple[float, list] = (0.0, [])           # (when, levels) for the moments feed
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
                 self._book_loop, self._flow_loop, self._portfolio_loop, self._index_loop, self._bars_loop,
                 self._watchdog_loop)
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
                self._extra("charts", lambda: self.desk.coin(config.COIN).add_price(
                    self.price_ts, prices.get("coinbase") or self.samples[-1][1]))
                self.errors.pop("price_loop", None)
            else:
                self.errors["price_loop"] = "no exchange answered"
            await asyncio.sleep(config.PRICE_POLL_SECS)

    async def _bars_loop(self) -> None:
        """Second-by-second trades, only for charts somebody has open."""
        while True:
            await self.desk.poll()
            self.errors.pop("bars_loop", None)
            await asyncio.sleep(2)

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
            tickers = set(self.store.unsettled(time.time() - 5)) | set(self.calls.unsettled_tickers(time.time() - 5)) \
                | set(self.practice.unsettled(time.time() - 5))
            for ticker in tickers:
                m = await self.feeds.market(ticker)
                if m and m.get("result") in ("yes", "no"):
                    self.store.set_window(ticker, result=m["result"])
                    self.calls.settle(ticker, m["result"])
                    self._extra("practice", lambda: self.practice.settle(ticker, m["result"]))
                    self._extra("settled_moment", lambda: self._settled_moment(ticker, m["result"]))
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

    def _kalshi_now(self, now: float) -> float | None:
        """The NOW price Kalshi's site shows: the index averaged over its newest 60 seconds. Display only.
        None unless the index is fresh and nearly complete, so the page never shows a made-up match."""
        if not self._index_fresh(now):
            return None
        last = self.index[-1][0]
        return self._index_avg(last - 60 + 1e-6, last + 1e-6, 50)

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
                                "edge_yes": e_y, "edge_no": e_n, "btc": btc, "agree": agree,
                                "yes_ask_size": m.get("yes_ask_size"), "no_ask_size": m.get("no_ask_size"),
                                "rules_sig": proof.rules_sig(st["rules"])}, strategy=st["id"])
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
        self._extra("proof", lambda: self.calls.mark(m["ticker"], now, m["yes_bid"], m["yes_ask"]))   # price a minute after each call
        self._extra("moments", lambda: self._watch_moments(now, m, None if stale else btc, mid))

    def _extra(self, name: str, do) -> None:
        """Run something only the dashboard needs. If it breaks, the page says so and recording carries on."""
        try:
            do()
            self.errors.pop(name, None)
        except Exception as e:  # noqa: BLE001
            self.errors[name] = f"{type(e).__name__}: {e}"[:200]

    def _watch_moments(self, now: float, m: dict, price: float | None, mid: float | None) -> None:
        if now - self._lv[0] > 15:
            self._lv = (now, self._levels(60, price)[0])
        h = self._headline() or {}
        r = next((s["rules"] for s in self.strategies if s["id"] == self.HEADLINE and s["active"]), None)
        self.moments.observe({
            "now": now, "ticker": m["ticker"], "open_ts": m["open_ts"], "close_ts": m["close_ts"],
            "price": price, "strike": self.strike, "sigma": self.sigma, "mid": mid, "levels": self._lv[1],
            "flow": (self._flow_yes, self._flow_no, self._flow_n) if self._flow_ticker == m["ticker"] else None,
            "window": (r.get("max_secs_left", 900), r.get("min_secs_left", 0)) if r else None,
            "take": ("UP" if h["signal"] == "YES" else "DOWN", h.get("taker_price")) if h.get("take") else None})

    def _settled_moment(self, ticker: str, result: str) -> None:
        w = self.store.db.execute("SELECT close_ts FROM windows WHERE ticker=?", [ticker]).fetchone()
        if result not in ("yes", "no") or not w or time.time() - (w["close_ts"] or 0) > 900:
            return                                       # catching up on old rounds isn't news
        c = self.store.db.execute("SELECT pnl FROM calls WHERE ticker=? AND strategy=? LIMIT 1",
                                  [ticker, self.HEADLINE]).fetchone()
        self.moments.settled(time.time(), ticker, result, c["pnl"] if c else None)

    def _levels(self, tf: int, spot: float | None, by_sec: dict | None = None) -> tuple[list[dict], float]:
        """Support/resistance lined up with the price line, and the shift used. Candles come from an
        exchange, the line from the settlement index, so the two sit a few dollars apart."""
        candles = self.tf_candles.get(tf) or []
        if by_sec is None:
            by_sec = {p["time"]: p["value"] for p in self._dense_price(time.time() - 12 * tf)}
        gaps = [by_sec[t] - c["c"] for c in candles[-11:-1] for t in [int(c["t"]) + tf - 1] if t in by_sec]
        basis = statistics.median(gaps) if len(gaps) >= 3 else 0.0
        return levels_mod.shift(levels_mod.find_levels(candles, spot - basis if spot else None, tf), basis), basis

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
        # the most you can pay and still be grade A (edge after fees at or above the A cut)
        max_px = None
        if m and sig in ("YES", "NO") and ss.get("p") is not None:
            p_side = ss["p"] if sig == "YES" else 1 - ss["p"]
            a_cut = dict(rules_mod.GRADE_CUTS)["A"]
            for c in range(99, 0, -1):
                if edge(p_side, c / 100, config.FEE_CONTRACTS, config.FEE_RATE) >= a_cut:
                    max_px = c / 100
                    break
        # the strategy's entry window: when it stops looking for an entry this round
        r = st.get("rules") or {}
        win_end = (m["close_ts"] - r.get("min_secs_left", 0)) if m and m.get("close_ts") else None
        return {"strategy": self.HEADLINE, "name": st["name"], "signal": sig, "grade": eg,
                "take": sig in ("YES", "NO") and eg == "A", "edge": tedge,
                "maker_price": maker_px, "maker_edge": maker_edge, "taker_price": taker_px,
                "max_price": max_px, "window_end_ts": win_end,
                "model_used": ss.get("model_used"), "notes": ss.get("notes") or []}

    def _breakeven(self) -> dict | None:
        """How often each side has to win just to get your money back at today's ask: the price plus Kalshi's fee.
        Display only."""
        m = self.market
        return {side: (ask + taker_fee_per_contract(ask, config.FEE_CONTRACTS, config.FEE_RATE))
                if ask is not None and 0 < ask < 1 else None
                for side, ask in (("yes", m["yes_ask"]), ("no", m["no_ask"]))}

    def _skip(self) -> dict | None:
        """Why the main signal is passing on this moment, in plain words. None while it has a call or is
        waiting for its entry minutes. Display only: it changes no signal, grade or record."""
        ss = self.strat_state.get(self._primary()["id"]) or {}
        sig, p, notes = ss.get("signal"), ss.get("p"), " ".join(ss.get("notes") or [])
        if sig == "STALE":
            return {"short": "price is old", "why": "There's no fresh price to judge, so the bot won't guess."}
        if sig != "NO TRADE" or "blend not used" in notes:
            return None
        if "spread" in notes:
            return {"short": "buy and sell prices too far apart", "why": "You would lose too much just getting in and out."}
        if p is not None and abs(p - 0.5) < 0.05:
            return {"short": "too close to call", "why": f"The bot sees it as about {p * 100:.0f}% UP, close to a coin flip."}
        best = max((e for e in (ss.get("edge_yes"), ss.get("edge_no")) if e is not None), default=None)
        rules = self._primary()["rules"]
        if best is not None and best < float(rules.get("min_edge") or 0):
            return {"short": "too expensive", "why": "After fees, neither side is cheap enough for the chance the bot gives it."}
        return None                                      # another rule stopped it: its own note says which

    def _call_now(self) -> dict | None:
        """This round's call, kept until the round ends: what the bot said, at what price, and whether that price
        is still there. Display only: it changes no signal, grade or record."""
        m = self.market
        rows = [dict(r) for r in self.store.db.execute("SELECT * FROM calls WHERE ticker=? ORDER BY opened_ts", [m["ticker"]])]
        names = {s["id"]: s["name"] for s in self.strategies}
        c = next((r for r in rows if r["strategy"] == self.HEADLINE), None)
        others = [{"name": names.get(r["strategy"], r["strategy"]), "side": r["side"], "price": r["price"]}
                  for r in rows if r["strategy"] != self.HEADLINE]
        if not c:
            return {"others": others} if others else None
        g = rules_mod.grade(c["edge"])
        rules = next((s["rules"] for s in self.strategies if s["id"] == self.HEADLINE), {})
        need = dict(rules_mod.GRADE_CUTS)["A"] if g == "A" else float(rules.get("min_edge") or 0)
        top = next((k / 100 for k in range(99, 0, -1) if c["p"] is not None and
                    edge(c["p"], k / 100, config.FEE_CONTRACTS, config.FEE_RATE) >= need), None)
        yes = c["side"] == "YES"
        p = (self.strat_state.get(self.HEADLINE) or {}).get("p")
        p_now, ask = None if p is None else p if yes else 1 - p, m["yes_ask"] if yes else m["no_ask"]
        e_now = edge(p_now, ask, config.FEE_CONTRACTS, config.FEE_RATE) if p_now is not None else None
        in_time = m["close_ts"] - time.time() >= float(rules.get("min_secs_left") or 0)
        # "open" only while the bot would still make this call at today's price: a side that got cheap because it is
        # losing must never look like a bargain
        status = ("none" if ask is None else "late" if top is not None and ask > top + 1e-9
                  else "open" if in_time and e_now is not None and e_now >= need else "passed")
        return {"status": status, "side": c["side"], "price": c["price"], "opened_ts": c["opened_ts"], "grade": g, "edge": c["edge"],
                "max_price": top, "now_ask": m["yes_ask"] if yes else m["no_ask"],
                "now_bid": m["yes_bid"] if yes else m["no_bid"], "pays": 1 / (c["price"] + c["fee"]),
                "chance": None if p is None else p if yes else 1 - p, "others": others}

    def _pressure(self, now: float, secs: int = 60) -> dict | None:
        """Who has been buying in the last minute: contracts people paid up for on each side."""
        if self._flow_ticker != self.market["ticker"] or now - self.flow_ts > 30:
            return None
        got = [t for t in list(self._last_minute) if t[0] >= max(now - secs, self.market["open_ts"])]
        up, down = (sum(n for _, s, n in got if s == side) for side in ("yes", "no"))
        return {"up": up, "down": down, "trades": len(got), "share": up / (up + down) if up + down else None}

    def fresh_book(self) -> dict | None:
        m = self.market
        ok = m and self.book and self.book_ticker == m["ticker"] and time.time() - self.book_ts < config.STALE_SECS
        return self.book if ok else None

    def practice_state(self) -> dict:
        m = self.market
        return {**self.practice.state(m, self.fresh_book()), "close_ts": m["close_ts"] if m else None,
                "ticker": m["ticker"] if m else None}

    async def candles_view(self, coin: str, tf: int, since: float = 0) -> dict:
        """One chart's candles. This bot's own coin is nudged onto the index Kalshi settles on, so above and below
        the target mean the same thing here as on Kalshi."""
        bars, shift, now = await self.desk.candles(coin, tf), 0.0, time.time()
        out = {"coin": coin, "tf": tf, "now": now, "shift": 0.0, "round": None, "calls": [], "bars": bars}
        if coin == config.COIN:
            last = self.desk.coin(coin).last_price()
            if self._index_fresh(now) and last:
                cb = {int(b["t"]): b["c"] for b in self.desk.coin(coin).bars(1, 90, now)}
                gaps = [v - cb[int(t)] for t, v in self.index if int(t) in cb]
                shift = statistics.median(gaps) if len(gaps) >= 10 else 0.0
            m = self.market
            out.update(shift=shift, round={"open_ts": m["open_ts"], "close_ts": m["close_ts"], "strike": self.strike} if m else None)
            if bars and tf <= 900:
                out["calls"] = [c for c in self.calls.markers(bars[0]["t"]) if c["strategy"] == self.HEADLINE]
        dp = 2 if bars and bars[-1]["c"] >= 1000 else 4 if bars and bars[-1]["c"] >= 1 else 6
        out["bars"] = [{"time": int(b["t"]), **{k: round(b[j] + shift, dp) for k, j in
                        (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"))}, "volume": round(b["v"], 4)} for b in bars if b["t"] >= since]
        return out

    async def markets_view(self) -> dict:
        m, own = self.market, None
        if m:
            own = {"coin": config.COIN, "name": config.COINS[config.COIN]["name"], "price": self._spot(time.time())[0],
                   "open_ts": m["open_ts"], "close_ts": m["close_ts"], "strike": self.strike,
                   **{k: m[k] for k in ("yes_ask", "no_ask", "yes_bid", "no_bid")}}
        elif config.COIN:
            own = {"coin": config.COIN, "name": config.COINS[config.COIN]["name"], "price": self._spot(time.time())[0],
                   "error": "No open round right now."}
        return {"now": time.time(), "own": config.COIN, "rows": await self.markets.all(own, self.store.db)}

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
                    self._last_minute.append((d["ts"], d["side"], d["count"]))
                    self._flow_last = d["yes_price"]
                    self._extra("big_trades", lambda d=d: self.moments.trade(time.time(), m["ticker"], d))
                    got += 1
                now = self.flow_ok = time.time()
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

    def recording(self) -> dict:
        bad = watchdog.problems({"prices": self.price_ts, "Kalshi": self.kalshi_ts, "trade flow": self.flow_ok},
                                time.time(), self.started)
        return {**self.beat, "stopped": bad}

    async def _watchdog_loop(self) -> None:
        counted = 0.0
        while True:
            address = watchdog.url()
            if address and self.feeds.http:
                self.beat["ok"] = await watchdog.check_in(self.feeds.http, address, self.recording()["stopped"])
            if time.time() - counted > 3600:
                counted = time.time()
                self.beat["missed"] = await asyncio.to_thread(watchdog.missed, config.DB_PATH)
            self.errors.pop("watchdog_loop", None)
            await asyncio.sleep(60)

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
                      "age": now - self.index[-1][0] if self.index else None,
                      "avg60": self._kalshi_now(now)},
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
            "moments": self.moments.recent(),
            "call": self._call_now() if m else None,
            "recording": self.recording(),
            "breakeven": self._breakeven() if m else None,
            "skip": self._skip() if m else None,
            "pressure": self._pressure(now) if m else None,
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

    # dashboard chart views: how far back, candle size, seconds per point on the line
    VIEWS = {"15m": (900, 60, 5), "1H": (3600, 60, 20), "4H": (14400, 300, 300)}

    def chart_view(self, view: str) -> dict:
        """Everything the Live chart draws for one view (see static/app.js, pollChart)."""
        span, tf, step = self.VIEWS.get(view, self.VIEWS["15m"])
        m, now = self.market, time.time()
        close = m["close_ts"] if m else (now // 900 + 1) * 900
        since = close - span
        candles = self.tf_candles.get(tf) or []
        full = indicators.chart_payload(candles, list(self.samples)[-600:], m["open_ts"] if m else None,
                                        m["close_ts"] if m else None, self.strike, period=tf, sigma=self.sigma, now=now)
        spot = self._spot(now)[0]
        price = self._dense_price(since - tf)
        lv, basis = self._levels(tf, spot, {p["time"]: p["value"] for p in price})
        return {"view": view, "from": since, "step": step, "period": tf, "now": now, "spot": spot, "basis": round(basis, 4),
                "open_ts": m["open_ts"] if m else None, "close_ts": close, "strike": self.strike,
                "bars": [b for b in full["bars"] if b["time"] >= since - tf], "price": price, "cone": full["cone"],
                "levels": lv, "lookback_hours": round(len(candles) * tf / 3600, 1),
                "odds": self.store.odds_line(since, step), "results": self.store.results_since(since),
                "calls": self.calls.markers(since), "headline": self.HEADLINE}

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
                              **{k: v for k, v in self.calls.summary(st["id"]).items() if k not in ("open", "recent")},
                              "streak": self.calls.streak(st["id"])}
                             for st in self.strategies]
        hid = self.HEADLINE
        hname = next((st["name"] for st in self.strategies if st["id"] == hid), hid)
        out["watch"] = {"strategy": hid, "name": hname, "target_per_contract": 0.05,   # backtest: grade A ≈ +5¢
                        "all": self.calls.grade_a_by_edge(hid),
                        "today": self.calls.grade_a_by_edge(hid, since=day)}
        return out

    def decisions(self, n: int = 24) -> dict:
        """Decision log: one row per round — what the headline strategy decided, why, and how it turned out.
        A trading journal the bot keeps for itself, so you can audit every call AND every skip."""
        hid = self.HEADLINE
        st = next((s for s in self.strategies if s["id"] == hid), None) or {}
        r = st.get("rules") or {}
        lo_s, hi_s = r.get("min_secs_left", 0), r.get("max_secs_left", 900)
        db = self.store.db
        rows, counts = [], {"rounds": 0, "take": 0, "watch": 0, "skip": 0}
        for w in self.store.recent_windows(n):
            tk = w["ticker"]
            c = db.execute("SELECT * FROM calls WHERE ticker=? AND strategy=? LIMIT 1", [tk, hid]).fetchone()
            others = [dict(x) for x in db.execute(
                "SELECT strategy, side, result, pnl FROM calls WHERE ticker=? AND strategy!=?", [tk, hid])]
            row = {"ticker": tk, "open_ts": w["open_ts"], "close_ts": w["close_ts"], "strike": w["strike"],
                   "result": w["result"] or "", "others": others}
            if c:
                c = dict(c)
                ga = c["edge"] is not None and rules_mod.grade(c["edge"]) == "A"
                row.update({"decision": "take" if ga else "watch", "side": c["side"], "price": c["price"],
                            "grade": rules_mod.grade(c["edge"]) if c["edge"] is not None else None, "edge": c["edge"],
                            "secs_left": c["secs_left"], "pnl": c["pnl"] if c["result"] else None,
                            "reason": "grade A, watch only" if ga else "not grade A: watched, not taken"})
            else:
                sc = db.execute("SELECT reason, signal FROM scans WHERE ticker=? AND strategy=? AND secs_left BETWEEN ? AND ? "
                                "ORDER BY ts DESC LIMIT 1", [tk, hid, lo_s, hi_s]).fetchone()
                live = w["close_ts"] and w["close_ts"] > time.time() and not w["result"]
                if sc is None and live:
                    sc = db.execute("SELECT reason, signal FROM scans WHERE ticker=? AND strategy=? ORDER BY ts DESC LIMIT 1",
                                    [tk, hid]).fetchone()
                pending = bool(live) and (w["close_ts"] - time.time()) >= lo_s     # its window isn't over yet
                reason = (sc["reason"] if sc else "") or "no setup in its window"
                if pending and (sc is None or sc["signal"] == "WAIT"):
                    reason = f"its window opens at {int(hi_s // 60)} min left"
                row.update({"decision": "pending" if pending else "skip", "reason": reason})
            if row["decision"] != "pending":
                counts["rounds"] += 1
                counts[row["decision"]] += 1
            rows.append(row)
        return {"strategy": hid, "name": st.get("name", hid), "window": [lo_s, hi_s], "counts": counts, "rows": rows}

    def _proof_args(self) -> dict:
        st = next((s for s in self.strategies if s["id"] == self.HEADLINE), None)
        return {"strategy": self.HEADLINE, "coins": config.WATCH_COINS, "own_coin": config.COIN,
                "own_db": self.calls.db, "own_sig": proof.rules_sig(st["rules"]) if st else None}

    def proof_state(self) -> dict:
        """Live proof of the grade-A edge, combined across the watched coins (see proof.py)."""
        return proof.build(**self._proof_args())

    def proof_csv(self) -> str:
        return proof.to_csv(**self._proof_args())

    def history(self) -> dict:
        return {"windows": self.store.recent_windows(12), "score": self.store.scoreboard()}
