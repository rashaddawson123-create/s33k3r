# s33k3r

A bot that watches Kalshi's 15-minute Bitcoin up/down markets (`KXBTC15M`),
works out its own chance that each window settles YES, compares that to
Kalshi's prices after fees, and records everything so setups can be tested over time.

It runs on your computer and shows a dashboard at **http://localhost:8000**.
In a narrow window it's a single column that sits next to your charts; give it 900 px or more
and it switches to a big chart on the left with the signal and odds on the right.

> **Watch mode only (v0.1).** It shows ideas. It never places orders and needs no API keys.

## Run it (Ubuntu)

```bash
git clone https://github.com/Playerone05/s33k3r.git ~/s33k3r
cd ~/s33k3r
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m s33k3r
```

Open http://localhost:8000 and snap the browser window beside your charts.
Stop with `Ctrl+C`. Data is saved in `data/s33k3r.db` (never pushed to GitHub).

No network or markets closed? Try the fake-data mode to see the dashboard work:

```bash
S33K3R_SIM=1 S33K3R_DB=data/sim.db python -m s33k3r
```

## Share it with friends

The repo is public, so a friend can run their own copy in a couple of minutes. Each person uses
their **own** Kalshi key and sees their **own** account — nobody shares keys or logins, and the
signals are the same for everyone because they come from public market data.

```bash
git clone https://github.com/Playerone05/s33k3r.git ~/s33k3r
cd ~/s33k3r
./deploy/setup.sh
```

That installs everything, drops a Kalshi key template in `.env`, and turns on the 24/7 service
**plus hourly auto-update** — so whenever new changes are pushed to GitHub, their bot pulls them
and restarts on its own, usually within the hour. No manual `git pull` needed.

- Update right now instead of waiting: `systemctl --user start s33k3r-update.service`
- Auto-update only replaces code, and it uses `--ff-only`, so a friend's local edits are never clobbered (it just skips the update if they've changed files).

**Working signals out of the box (optional):** the live Early-blend signal needs a trained model
(`data/blend.json`). That one file is safe to share — it's model weights from public market data,
no account info — so if you commit yours, friends get signals immediately instead of each
downloading a year of history:

```bash
# on your machine, once:
git add -f data/blend.json && git commit -m "Share trained blend model" && git push
```

Friends who skip that can build their own: `python -m s33k3r.history --all` then `python -m s33k3r.blend`.

## What the dashboard shows

| Part | Meaning |
|---|---|
| Header | Big BTC price (median of exchanges) and how far it is above/below the window's start line |
| Signal | `BUY YES` / `BUY NO` when a side passes your signal rules; otherwise `NO TRADE` (with the reason), `WAIT` or `STALE`. Countdown to close. |
| Chart | 1m / 5m / 15m candles with EMA 9/21, Bollinger (20, 2), window VWAP, the **START** line, a **68% / 95% cone** showing where BTC could reasonably be at the close, the current window shaded, volume bars, a **volume profile** on the right (orange = POC, the most-traded price; lines at the value-area high/low), Kalshi odds band, round results (▲ UP / ▼ DN) and the bot's calls (C). Lower pane: RSI, MACD or CHOP (choppiness: high = sideways, low = trending). Every layer has a toggle. |
| Fair probability | Our UP/DOWN chance as a big bar with Kalshi's price marked, plus YES/NO ask, bid and edge |
| Bot's calls | How the calls did, today and all time: how many were right, average price, and the result per contract after fees (as if you'd bought 1 contract at the price when the call came in) |
| Signal rules | Edit live: min edge, time window, sides, price range, max spread, trend filter, RSI filter. Saved to `data/rules.json`. |
| Bot's calls / Scoreboard / Recent windows | Call log (right or wrong); Brier score ours vs Kalshi; recent results |

**One set of rules everywhere:** the live signal, the call record and the report card all use the same
rules, so a rule you change on the dashboard is exactly what `python -m s33k3r.report` tests on history.
Calls are scored at the real ask plus Kalshi's fee and settle on Kalshi's result. The bot never places
orders and keeps no pretend balance: you trade on Kalshi yourself.

Indicators are **context only** unless you turn on a filter rule (trend / RSI). Every indicator value is
saved on each tick, so backtests can check whether a filter actually helps before you rely on it.

## History + report card

Recent windows download 50 at a time (Kalshi's batch candlestick endpoint); windows in Kalshi's
historical archive can only be fetched one at a time, so those stay slower. Downloads resume where
they stopped. With `compare --download`, BTC goes first.

Download past windows, then replay the model over them:

```bash
python -m s33k3r.history --days 30     # ~2,900 windows; re-run any time, it only fills gaps
python -m s33k3r.report                # prints the report card and saves data/report.json
```

Open **http://localhost:8000/report** (also linked at the bottom of the dashboard) for the visual version.

The report card answers, at 14, 10, 5, 2 and 1 minute left:

1. **Accuracy**: Brier score, ours vs Kalshi's own price vs a coin flip (0.25). Lower is better.
2. **Calibration**: when we say 70%, does YES happen about 70% of the time? Same check for Kalshi.
3. **Signals as trades**: buy at the ask + fee whenever edge ≥ `MIN_EDGE` (first signal per window),
   split by time left, side, and edge size, with a 95% range so luck isn't mistaken for an edge.
4. **Verdict**: plain-English summary.

Kalshi keeps older markets in an archive (`/historical/...`). The downloader checks the
cutoff and asks both places. Approximations: spot is Coinbase's 1-minute close (live mode uses a
4-exchange median) and Kalshi prices are 1-minute candle closes.

## Strategies side by side

Several strategies make calls at once on the same live data, each with its own call record
(`data/strategies.json`). Presets:

| Strategy | Idea | On by default |
|---|---|---|
| **Math edge** | our probability vs Kalshi's ask (your existing signal rules) | yes |
| **Strong Momentum** | buy the side BTC is already moving toward: 2–12 min left, 20–85¢, spread ≤ 5¢, moved ≥ 0.12% from the start, the move *and* the last 3 minutes agree, edge ≥ 3¢, skip a side that already has 8 of the last 10 signals | yes |
| **Blend** | the trained model; only trades if it passed its test | no |
| **Early blend** | the trained blend, 12–14 min left, edge 5¢+. Calls even though the blend hasn't passed its test, marked "not proven: watch only" (`watch_unproven`) | yes |
| **Buy the leader** | buy whichever side Kalshi prices above 50¢, 2–10 min left, 55–85¢ | no |
| **Late favorite** | buy the 90–99¢ favorite in the last 5 minutes | no |
| **Fade the leader** | buy the cheap side (15–45¢), betting the favorite is overpriced | no |
| **Streak** | repeat the last 2 results when they agree, in the first 5 minutes, 30–70¢ | no |

| **Joovier superscalp** | 1-minute Heikin Ashi + 100 EMA: last swing on the right side of the EMA, 2+ clean pullback candles, then a high-volume doji → that direction | no |
| **ICC (Trades by Sci)** | 5-minute bars: close breaks the last swing (indication), price comes back to that level (correction), closes back beyond it (continuation), with the 1-hour trend | no |

Joovier and ICC are our own exact-rule readings of public descriptions (`s33k3r/setups.py`, no code
copied); the originals leave room for judgement. A setup counts for 2 min (Joovier) or 5 min (ICC) after
it forms (`setup_fresh_secs`), and the report checks them every minute of each window.

The four before them are common public strategies, added so you can test them on your own history. A public study
of 6,298 BTC windows ([Bot for Kalshi](https://www.botforkalshi.com/blog/kalshi-15-minute-bitcoin-markets))
found all of them slightly negative after fees. They don't use our math model: rule key `entry` picks the side
(`edge` = our model, `leader`, `fade`, `streak`; `streak_n` sets how many results must agree). Existing setups
get them once, switched off; delete any you don't want.

The Strong Momentum idea comes from [preceptress/btc-15-minute-prediction-model](https://github.com/preceptress/btc-15-minute-prediction-model)
(rules re-implemented here, no code copied). Its author notes the original 90% result came from only 10 trades,
so test it before trusting it:

```bash
python -m s33k3r.report --strategy strong_momentum
```

The report grades one strategy in full and prints every strategy side by side on the same windows, plus
**when it works best**: results by hour of day, weekday and volatility (calm / normal / wild).

Every strategy, every scan, logs what it decided and why (`scans` table): "moved +0.09%, needs ≥ 0.12%",
"last 3 min went the other way", "start price is our estimate, needs +12¢". While Kalshi hasn't published a
window's start price and the bot is using its own estimate, every strategy needs at least +12¢ of edge.

API for the upcoming Strategies page: `GET/POST /api/strategies`, `POST/DELETE /api/strategies/<id>`,
`GET /api/scans`.

## S33K3R v2: spot BTC/USD confluence check (paper trading)

A separate module (`s33k3r/spot/`) for spot BTC/USD day trades. It doesn't touch the Kalshi bot; it reuses the
candle and indicator code. It only approves a setup when all four pillars pass, and defaults to **NO TRADE**.

```bash
python -m s33k3r.spot account --balance 1000 --risk-pct 1.0 --daily-loss-pct 2.0   # once
python -m s33k3r.spot check --news-clear     # live verdict card (drop --news-clear until you've checked the calendar)
python -m s33k3r.spot check --sim            # offline demo on simulated candles
python -m s33k3r.spot result --direction long --score 4 --r -1 --rule-followed y --emotion 2 --lesson "..."
python -m s33k3r.spot status                 # equity, today's P&L, losing streak, lock
python -m s33k3r.spot serve --port 8000      # web dashboard on http://127.0.0.1:8000 (add --sim for offline demo)
```

The dashboard shows the same verdict as `check`: a verdict banner (call, score out of 4, BTC price, Live/Sim),
the four pillars with pass/fail, reason and what would make each pass, the paper account (equity, 1R, daily
drawdown against the limit, losing streak), a 15m chart with the engine's key levels and the plan's stop and
targets, the missing factor and "valid later if" level, and the journal with a form to log outcomes. The macro
news checkbox is the `--news-clear` flag. Logging a loss, a broken rule or an emotion of 4+ shows the grounding checks.

| Pillar | Exact rule |
|---|---|
| 1. HTF trend | 1H swing structure is higher highs + higher lows (or lower + lower), 4H structure isn't against it, price on the right side of the 1H 50 EMA or 4H 200 EMA |
| 2. Key location | price within ½ × 15m ATR of a level on the right side: prior UTC day high/low, today's VWAP, 15m / 1H / 4H swing shelf |
| 3. Momentum | closed 5m candle breaks the last 5m swing, or a 1.5× volume candle in the trade's direction; RSI(14) not above 75 (longs) / below 25 (shorts) |
| 4. R:R & execution | stop = structure − ½ × 15m ATR, at least 1 ATR away; reward to the first major level (prior day high/low, VWAP, 1H / 4H swing) ≥ 2R; exchanges within 0.10%; data fresh; `--news-clear` given |

Risk rules: 0.5–1.0% risk per trade, sized from the stop and capped at the account value (spot, no leverage, so
tight stops on a small account risk less than 1%); session locks at the daily loss limit (2–3%) or after 2 losses
in a row, until the next local day; stops can only be tightened (`risk.check_stop_move`). Outcomes go to
`data/spot/journal.csv` (date/time, direction, score, rule followed, R, P&L, emotional state 1–5, lesson).
Candles come from Coinbase (5m, 15m, 1H; 4H rolled up from 1H); each request retries 3 times with backoff on 429/5xx, and if Coinbase still fails the candles come from Kraken, then Bitstamp. Spot quotes come from Coinbase, Kraken, Bitstamp and Gemini. The dashboard reuses a live candle set for 60 seconds and shows which exchange it came from.

## S33K3R v2: Kalshi 15-minute mode (paper trading)

`s33k3r/kalshi15/` applies the v2 rules to Kalshi's 15-minute up/down markets (BTC now: `KXBTC15M`). Each
window asks whether BTC settles at or above the strike when the window ends; you buy YES or NO, a contract pays
$1 or $0, and the stake is the whole risk (no stop-loss). The verdict is **BUY YES**, **BUY NO** or **NO TRADE**.
It never places orders. Mac steps for beginners: [KALSHI-15M-MAC.md](KALSHI-15M-MAC.md).

```bash
python -m s33k3r.kalshi15 serve              # dashboard: Kalshi page at /, spot at /spot (add --sim for a demo)
python -m s33k3r.kalshi15 check --news-clear # verdict card for the window open now (--sim, --json)
python -m s33k3r.kalshi15 take --news-clear  # re-check; on BUY, record one paper ticket
python -m s33k3r.kalshi15 settle --emotion 2 --lesson "..."   # after the close: Kalshi's result → journal
python -m s33k3r.kalshi15 status | cancel
python -m s33k3r.kalshi15 calibration        # engine chance vs how often it won (live checks + tickets)
python -m s33k3r.kalshi15 backtest --days 90 # fees + slippage, out-of-sample test, engine/Kalshi blends, news skips
python -m s33k3r.kalshi15 serve --auto       # v2 opens and settles paper tickets itself (fixed BRTI rule)
python -m s33k3r.kalshi15 auto | golive      # its results | what still keeps real money locked
python -m s33k3r.kalshi15 track              # paper tickets vs the backtest, progress to 100
python -m s33k3r.kalshi15 research           # 6 edge ideas tested out of sample + BRTI second-by-second lab
python -m s33k3r.kalshi15 backtest --all      # the longest backtest: back to the series launch
python -m s33k3r.kalshi15 accuracy            # 2018 → now: price math + pillars by bull/bear/crash
python -m s33k3r.kalshi15 settings           # engine weight (blend with Kalshi's price) and minimum edge
python -m s33k3r.kalshi15 alerts --setup     # phone alerts via ntfy, only at a live 4/4, once per window
python -m s33k3r.kalshi15 watch --news-clear # keep checking without the browser (auto-logs, alerts)
python -m s33k3r.spot journal [--delete N --reason ...]   # numbered journal + stats; remove a typed-in row
```

The side is where price sits against the strike (at or above → YES, below → NO). All four must pass:

| Pillar | Exact rule |
|---|---|
| 1. HTF trend | the spot engine's 1H/4H rule (structure, 4H not against, right side of the 1H 50 / 4H 200 EMA) points the same way as the side |
| 2. Strike buffer | price at least 1 × 1-minute ATR from the strike on the side's side; closer is no man's land |
| 3. Momentum (1–5m) | closed 1m candles: the last 5 minutes moved ≥ ½ × 1m ATR away from the strike, the last minute gave back no more than half of it, 1m RSI(14) within 20–80 |
| 4. Edge & sanity | engine chance − Kalshi ask − fee ≥ 3¢ per contract; ask ≤ 90¢; 1–14 minutes left; exchanges within 0.10%; data fresh; macro news cleared |

The engine's chance is v1's settlement model (`model.fair_prob_yes`: driftless random walk with 1m volatility,
the final-minute average). Sizing: as many contracts as fit in 1% of equity ($10 on $1,000) including Kalshi's
fee, `round_up(0.07 × C × P × (1−P))`. One paper ticket at a time; settling logs P&L and R = P&L ÷ stake into the
same `data/spot/journal.csv`, so Kalshi and spot share one account, the −2% daily lock and the 2-losses lock.
Strike comes from Kalshi (`floor_strike`); if it isn't posted yet the close of the minute before the window is
used and shown as estimated. Other assets (ETH, gold…) plug in by adding an entry to `kalshi15/assets.py`.

## Run it 24/7, retrain weekly

```bash
./deploy/install.sh                  # or: ./deploy/install.sh --coins btc,sol
```

Installs two systemd user services: the bot (starts with the computer, restarts if it crashes, keeps
recording the order book) and a weekly retrain every Sunday 4:13 AM (`python -m s33k3r.retrain`: fills in new
history, rebuilds the report card and the blend). After `git pull`, run `systemctl --user restart s33k3r`.
`./deploy/install.sh --remove` undoes it; your data stays.

## Other coins (ETH, SOL, XRP, DOGE)

Kalshi runs the same 15-minute up/down markets on other coins. Less crowded markets may be priced less
carefully, so the same tools can check each one:

```bash
python -m s33k3r.compare --download        # 30 days for BTC, ETH, SOL, XRP, DOGE, BNB, HYPE, then grade + rank
python -m s33k3r.compare                   # re-grade what's already downloaded
python -m s33k3r.compare --download --days 14 --coins sol,xrp
python -m s33k3r.history --all              # everything Kalshi has for BTC (run overnight)
```

It prints a ranked table (also on **/report**) of each coin's accuracy vs Kalshi and the blend's trades
after fees on unseen windows, and says if any coin passed the gate.

Every command takes `--coin` (default `btc`):

```bash
python -m s33k3r --coin sol                 # live dashboard on SOL
python -m s33k3r.history --coin sol --days 30
python -m s33k3r.report --coin sol
python -m s33k3r.blend --coin sol
```

BTC keeps using `data/`; other coins get their own folder (`data/sol/`, …) with their own database,
rules, calls and reports, so nothing mixes. To run two dashboards at once, give one another
port: `python -m s33k3r --coin sol --port 8001`. BNB and HYPE aren't on Coinbase, so their prices come from Binance.US (BNB) and
KuCoin / OKX / Hyperliquid (HYPE), whichever answers first. Those are USDT prices, which can sit a few
hundredths of a percent off the USD index Kalshi settles on, so treat their results as slightly rougher.

## Limit orders (maker backtest)

Every other test buys at the ask and pays the taker fee. A limit order posts your own price and waits:
you skip most of the fee and earn the spread, but you tend to get filled when the price is moving against you.

```bash
python -m s33k3r.tape --days 30            # Kalshi's public trade tape for downloaded windows
python -m s33k3r.maker                     # replay resting orders against it
python -m s33k3r.maker --hold 60 --edge 0.03 --maker-fee 0
```

At each checkpoint it rests a buy at the bid (or 1¢ better) when a fair value (Kalshi's mid, our math, or
the blend on unseen windows) says it's worth it after the maker fee, for `--hold` seconds. Fills come from
real trades: **through** = someone traded past our price (honest), **touch** = traded at our price (only
if we were first in line, so optimistic). It reports fill rate, P&L with a 95% range, and **adverse
selection**: how often filled orders won vs what the fair value said. Check Kalshi's fee schedule for
whether a series charges maker fees (default assumes 0.0175).

## Order book recorder

The live bot saves Kalshi's order book (top 10 levels each side) every 5 seconds to the `orderbook` table,
and shows it as a ladder on the dashboard (red = offers to sell YES, green = bids). Kalshi's history doesn't
include the book, so this builds a dataset for later maker and order-flow research.

### Checking a lead on other coins

The full-year BTC test (Dec 2026) found the blend's only clearly positive results early in the round.
That was picked after looking, so check it on data it never saw, such as another coin:

```bash
python -m s33k3r.history --coin eth --all
python -m s33k3r.blend --coin eth --strategy early_blend
```

The last line prints how Early blend's rules did on ETH's unseen rounds.

## Strategies and the call grade

The roster was trimmed to what's worth keeping, plus new ideas to test:

- **Kept:** Strong Momentum (break-even in the backtest) and Early blend (the one positive lead). Math edge and
  Blend stay as the underlying model.
- **Retired** (tested, all lose after fees; code kept, off the roster): buy the leader, late favorite, fade,
  streak, Joovier, ICC.
- **Retired after testing** (all lost on BTC): S/R break, S/R bounce, Breakout, Mean reversion — the Trenches-style
  candle ideas. Code kept, off the roster.

**Every call now gets an A/B/C grade.** The grade is the call's *edge after fees* (what the bot expects to make
per contract), bumped up when other signals agree (trend, MACD, order-book lean). A = clearly +EV, C = marginal.
The report card breaks results down **by grade**, so you can answer the question sites like Trenches can't: do the
A-grade calls actually clear break-even? Run `python -m s33k3r.report` and look at the "by grade" rows. On the raw Math edge model the grade does NOT
separate (A/B/C all lose ~equally) because the model is overconfident where it disagrees with Kalshi — the grade
only works once the probability is calibrated, which is what the blend does. Run `python -m s33k3r.blend --strategy
early_blend` to see the grade on the calibrated model.

Note: trade-flow imbalance (buyer- vs seller-initiated) needs tick-by-tick trade data we don't have in history,
so it can only be a live signal going forward, not a backtest.

## The dashboard

http://localhost:8000 has four pages (top menu):

- **Live**: this round's target price, where the price is now and how big the lead is compared with a normal
  move, a countdown ring, the bot's call in plain words, Kalshi's odds next to the bot's, a chart with
  15m / 1H / 4H views (each round's target as a dashed line, how each round ended, and whether the bot's call
  was right), what the bot sees (trend on 1/3/5/15-minute candles, RSI, MACD, VWAP, order book), every
  switched-on strategy's current call, and how the bot's calls did today.
- **Portfolio**: a month calendar of your real Kalshi results (read-only, needs your key in `.env`), with
  each day's profit or loss, week totals, the rounds on a day you pick, a running total and open positions.
- **Strategies**: switch strategies on and off, see each one's live call record and backtest verdict, and
  the "why no trade" log.
- **Backtests**: your latest report card and blend test.

The old one-page dashboard is still at http://localhost:8000/classic.

## Settlement index (needs your key)

Kalshi settles on the CF Benchmarks index (BRTI for Bitcoin), averaged over the last minute, and lets API
keys read it (`/cfbenchmarks/values`). With your key connected, the bot reads it every 3 s and prices off it
instead of its own 4-exchange median; the window's start price is the index's 60-second average before open,
not our estimate. The dashboard says "BRTI (what Kalshi settles on)" under the price when it's in use, or why
not ("needs your Kalshi key", or Kalshi refusing because the key lacks CF Benchmarks access). Each read costs
50 of the 200 read tokens per second on Kalshi's basic tier. Turn it off with `USE_CF_INDEX=0` in `.env`.
Every index value is also saved to the database (`index_values` table), so keep the bot running: this
is the only way to get a record of the exact numbers Kalshi settles on. The report card still uses
Coinbase 1-minute closes for history.

## Your Kalshi account (read-only)

Create an API key on Kalshi (Account → API keys) and save the private key file outside this repo:

```bash
mkdir -p ~/.kalshi && chmod 700 ~/.kalshi
mv ~/Downloads/your-key-file.txt ~/.kalshi/s33k3r.pem && chmod 600 ~/.kalshi/s33k3r.pem
```

Then add two lines to `.env` in the repo folder (`nano .env`) and restart the bot:

```
KALSHI_KEY_ID=your-key-id
KALSHI_PRIVATE_KEY_PATH=/home/you/.kalshi/s33k3r.pem
```

The dashboard then shows your real balance, open positions, recent fills and settled P&L (24 h and 7 days),
refreshed every 30 s. The bot only reads: it never places or cancels orders. The key also lets the order
book recorder work if Kalshi requires login for it. **Never commit `.env` or the key file** (both are ignored).

## Blended model

```bash
python -m s33k3r.blend      # after history is downloaded
```

Our first report card showed Kalshi's price is slightly *more* accurate than our math, and that our biggest
"edges" were where we were most wrong. So instead of trying to beat Kalshi's price, the blend **uses it as an input**:
for each checkpoint a small logistic regression combines Kalshi's mid, our math chance, BTC momentum (1m, 5m),
RSI, EMA trend, volatility and the spread.

It's tested **walk-forward**: train on every window before a date, predict the next week it has never seen,
roll forward. Only those unseen predictions are scored, against Kalshi's price, Kalshi's price re-calibrated
on its own ("K recal": if the blend can't beat that, the extra inputs add nothing), and the old math.

**Gate:** the blend can drive live signals only if, on unseen windows, it beats Kalshi's price at 3+ of 5
checkpoints **and** its simulated trades (your signal rules, ask + fee) have a 95% range above zero.
Choose *Model → Blend* in Signal rules; if the blend hasn't passed, the bot keeps using the math model and says so.
Re-run `python -m s33k3r.blend` (e.g. weekly, after `history`) to retrain; the live bot picks it up within a minute.

## How the model works

KXBTC15M settles YES if the CF Benchmarks BTC index, averaged over the window's
**last 60 seconds**, is at least its average over the 60 seconds **before the window opened**.

1. **Spot**: median of four exchanges (a stand-in for the CF index).
2. **Strike**: Kalshi's `floor_strike` when the market shows it; otherwise our own
   recorded average for the minute before open; otherwise a Coinbase 1-minute close (approx).
3. **Volatility**: from the last 60 Coinbase 1-minute candles, refreshed every minute.
4. **Chance of YES**: random-walk math that accounts for the final-minute averaging,
   and inside the last minute uses the part of the average already seen.
5. **Edge** = chance − ask − fee, with Kalshi's fee `round_up(0.07 × C × P × (1−P))`.

Indicators are **context only**. The BUY calls still come only from the price model.
Every indicator value is saved on each tick, so the backtest phase can check whether any of them add an edge before the bot uses them.

## Settings

Copy `.env.example` to `.env` and change values there. Never put API keys in any
file that isn't `.env`: this repo is public.

## Roadmap

1. **Watch** (this version): live pricing, signals, recorder, scoreboard
2. **Watch the calls**: record each call at real asks + fees, settle it, results per setup
3. **Backtest & train**: history + report card ✅ → calibration layer → trained model with weekly retrain, promoted only if it beats the current one on unseen windows after fees
4. **Live** (only if the calls hold up): tiny stakes, daily loss cap, kill switch

## Ground rules

No future data in inputs · must beat Kalshi's own price · too-good backtest = bug ·
watch the calls before money · "no trade" is a valid answer.

```bash
pip install pytest && python -m pytest -q   # offline tests
```

Chart library: [TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts) v4.2.3 (Apache 2.0), bundled in `s33k3r/static/vendor/`.
