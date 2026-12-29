# S33K3R v2 · Kalshi 15-minute BTC mode: run it on a Mac

Paper trading only. The bot reads Kalshi's public prices and never places an order, and it needs no Kalshi
login or API key.

## The first time (about 5 minutes)

1. Open **Terminal**: press `⌘ Space`, type `Terminal` and press Return.
2. Check that Python 3 is installed:

   ```bash
   python3 --version
   ```

   If it prints `Python 3.10` or newer, carry on. If your Mac asks to install "command line developer tools",
   click **Install**, wait for it to finish, and run the line again.
3. Get the code. If you already have the `s33k3r` folder from the spot version, run only the second block.

   ```bash
   git clone https://github.com/rashaddawson123-create/s33k3r.git ~/s33k3r
   ```

   ```bash
   cd ~/s33k3r
   git checkout main
   git pull
   ```

4. Make the Python environment and install what it needs:

   ```bash
   cd ~/s33k3r
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

## Every time you use it

```bash
cd ~/s33k3r
source .venv/bin/activate
python -m s33k3r.kalshi15 serve
```

Then open **http://127.0.0.1:8000** in your browser. The Kalshi 15m page is the first page, and the
**Spot** tab at the top switches to the spot BTC/USD check. To stop it, click the Terminal window and press
`Ctrl + C`.

If there's no internet, or you just want to see how it works, start it on fake data with
`python -m s33k3r.kalshi15 serve --sim`, or press **Sim** at the top of the page.

## Using the page

1. There's nothing to tick for news: windows around the big US releases, Fed decisions and sudden volatility are
   skipped by themselves (see **News filter**).
2. The page checks again every 20 seconds. The big word is the verdict: **BUY YES**, **BUY NO** or
   **NO TRADE**. NO TRADE is normal and will be most of what you see.
3. On BUY, the boxes say exactly what to buy (for example `16 × YES @ 60¢`), what it costs (that is the
   most you can lose), and what you get if it wins. Press **Take paper trade** to record it. Nothing is sent to
   Kalshi.
4. After the window closes, you don't have to do anything: once Kalshi posts the result (usually a minute or
   two after the close) the app logs the win or loss in the journal by itself, marked **AUTO**. Then press
   **Add notes** on that row, pick your emotion from 1 to 5 and write a one-sentence lesson. (You can still
   settle by hand under **Paper ticket**; simulated tickets always need that.)
5. Two losses in a row, or $20 down on the day, locks the session until tomorrow: **SESSION LOCKED, STEP AWAY**.

## Auto paper trading: v2 trades by itself

Keep the recorder running in its own Terminal window. In a second window:

```bash
cd ~/s33k3r && source .venv/bin/activate
python -m s33k3r.kalshi15 serve --port 8001 --auto
```

Open http://127.0.0.1:8001. The **Auto paper trader** panel shows what it's doing, and has an on/off button. It works
while that Terminal window is open and the Mac is awake; you don't need the browser open.

- **The rule:** it prices the window from BRTI, the index Kalshi settles on, and buys when Kalshi's price is 4¢ or
  more cheaper than that chance, after the fee. The rule is fixed. It doesn't use the 4 pillars, and it's unproven:
  this is the test.
- **Fills:** the price has to still be there about 2 seconds later, and it pays 1¢ more than quoted. If the price
  is gone it counts as **missed**.
- **Risk rules:** 1% per ticket, one ticket at a time (yours or its own), one entry per window. It has
  its own paper balance and keeps going after losses, so it collects more data. Your own tickets still lock after two
  losses in a row or the daily limit, and its losses don't count toward your lock.
- **News:** it skips the scheduled news times and volatility jumps by itself. For any other event, add a line to
  `data/spot/news_days.csv` (see **News filter**).
- **Journal:** its rows are marked **BOT** and count toward the 100, but its results are kept apart from your own
  tickets and the backtest comparison. Its tickets can't be cancelled, settled by hand or deleted.

**Price fix, Dec 28, 2026:** prices used to come from Kalshi's market list, which ran about 25 seconds late and made
contracts look about 6¢ cheaper than they were. The recorder, the bot and the live checks now read the order book. The
300-window test, the bot's results and the count toward 100 only use what came after the fix. Older bot tickets stay in
the journal, marked **BOT · OLD PRICES**.

It reads the recorder's file without changing it. `python -m s33k3r.kalshi15 auto` prints its results, and
`auto --off` switches it off.

## Real money: locked

`python -m s33k3r.kalshi15 golive` (or the dashboard) shows what's still missing. All three are needed:

1. The BRTI rule holds up on 300+ recorded windows in `research`, with its whole 95% range above zero.
2. 100 profitable paper trades with the rules followed.
3. The auto trader's paper tickets are in profit overall, because 100 winners can still lose money.

After that the limit is 0.5% of equity and at most $5 a ticket, with the same session lock. Order placing isn't built.

## The journal

- **Progress & stats** shows your win rate, average R, how well you follow the rules, and how many profitable
  trades (with the rules followed) you have toward 100.
- **Delete** removes a row you typed in by mistake, such as a test entry. It asks why, and keeps a copy in
  `data/spot/journal_deleted.csv`. Rows that came from a Kalshi ticket can't be deleted, and a loss from today
  can't be deleted while the session is locked.
- From Terminal: `python -m s33k3r.spot journal` lists the rows with numbers, and
  `python -m s33k3r.spot journal --delete 1 --reason "test entry"` deletes row 1.

## Calibration

The **Calibration** chart answers: when the engine says 70%, does that side win about 70% of the time? It fills
in by itself while the page runs on **Live** (one dot per range of chances; dots on the dashed line mean the
odds are honest). It also shows Kalshi's own price at the same moments. If Kalshi is as accurate as the
engine, the engine's "edge" is probably noise. Give it at least 200 settled windows before reading much into
it. From Terminal: `python -m s33k3r.kalshi15 calibration`.

## Backtest: would these rules have made money?

```bash
cd ~/s33k3r
source .venv/bin/activate
python -m s33k3r.kalshi15 backtest --days 90
```

The first run downloads 90 days of settled Kalshi windows, their prices, and about 6 weeks more of BTC
candles, so it can take 10 minutes or more. Later runs only fetch what's new (add `--no-download` to skip the
download). It prints the tables and saves them so the dashboard's **Backtest** panel shows them after you
reload the page.

What it does, so the numbers are honest:

- **Costs:** every ticket pays Kalshi's taker fee and is filled **1¢ worse** than the quoted price (change
  that with `--slippage 2`). There's also a table at 0, 1 and 2¢.
- **Out of sample:** it picks the best settings on the first two-thirds of the days, then tests them on the
  last third, which they never saw. **Read the "OUT OF SAMPLE" lines first.** If the 95% range there includes
  $0, the edge can't be told apart from luck.
- **Engine vs Kalshi:** it tries blending the engine's chance with Kalshi's own price (engine weight 1,
  0.75, 0.5, 0.25) and shows which one predicted best.
- **News:** windows around the 8:30 a.m. New York data releases, FOMC afternoons and sudden volatility
  jumps are skipped, the same as live.

If the backtest finds better settings **and** they still work on the unseen third, `--apply` saves them:

```bash
python -m s33k3r.kalshi15 backtest --days 90 --no-download --apply
```

To see or change them yourself: `python -m s33k3r.kalshi15 settings` (for example
`--engine-weight 0.75 --min-edge 4`).

## Edge research: which ideas actually hold up?

```bash
python -m s33k3r.kalshi15 research
```

It uses the history the backtest downloaded and tests six ways of trading these windows: the live rules,
option pricing on its own, buying when Kalshi lags a fast BTC move, 90–98¢ favourites in the last minutes,
limit orders at the bid, a combination, the live rules restricted to their best-looking slices (YES only,
noon–6 pm New York time, cheaper contracts: every slice is listed on both stretches), and fading an
overreaction (betting on a snap-back after BTC and Kalshi's price both jump). Each one picks its settings on the first two-thirds of the days and
is judged on the last third, after fees and 1¢ slippage. It also shows where the live rules win and lose (by
price, minutes left, hour and edge size). The dashboard's **Edge research** panel shows the last run.

On the 90 days you downloaded (Sep 22 – Dec 21), none of them held up. While that's true, every BUY on the page
and in alerts says **UNPROVEN EDGE: practice only**.

## The longest backtest: everything since the series launched

```bash
python -m s33k3r.kalshi15 backtest --all
python -m s33k3r.kalshi15 research
```

`--all` downloads every settled window Kalshi has for KXBTC15M, back to the day the series started, plus BTC
candles for that stretch. The first run can take a long time (leave it running); later runs only fetch what's
new. Older windows sit in Kalshi's archive and need one request each, so it downloads 5 at a time at
about 10 requests a second (half Kalshi's limit), slows down by itself if Kalshi says "too many requests", and
saves as it goes: you can stop it with Ctrl-C and re-run the same command to carry on. Then `research` re-tests every idea on the whole history. Look at the **unseen** columns first.

## Multi-year accuracy (2018 to now, bull, bear and crash markets)

```bash
python -m s33k3r.kalshi15 accuracy
```

Kalshi's history is short, but BTC's isn't. This downloads free Binance 1-minute candles back to 2018 (about
2.5 MB a month, ~270 MB in all, first run only, into `data/binance/`), rebuilds a Kalshi-style window every
quarter hour, and checks at 10, 5 and 2 minutes left:

- **Brier and calibration** of the engine's chance (lower Brier is better; 0.25 is a coin flip)
- **how often the strike side won**, overall and when pillars 1–3 pass
- split by **regime** (bull, bear, sideways, crash) and by year

It can't test profit, because nobody knows what Kalshi would have charged before the market existed. The
dashboard's **Multi-year accuracy** panel shows the last run. `--since 2022` limits the years.

## Record the real settlement index (the one thing that looked promising)

Kalshi settles on CF Benchmarks' BRTI, averaged over the last minute. With your Kalshi read-only key in `.env`
(the same `KALSHI_KEY_ID` and `KALSHI_PRIVATE_KEY_PATH` you already used), two things now happen:

- live checks price the contract from BRTI itself, including the final-minute average, instead of exchange
  prices (the page's source line says **+ BRTI**)
- the original recorder saves BRTI every second plus Kalshi's prices every couple of seconds. The research
  command's **second-by-second lab** tests on those. The first 369 windows used late prices, so they don't
  count (at real prices the rule lost about 2–5¢ a contract). Leave the recorder running as much as you can, in its own Terminal window:

```bash
cd ~/s33k3r && source .venv/bin/activate
python -m s33k3r
```

That one uses port 8000, so start the S33K3R v2 dashboard on another port in a second Terminal window:
`python -m s33k3r.kalshi15 serve --port 8001`, then open http://127.0.0.1:8001. Run `research` again after a
couple of weeks (300+ recorded windows).

## News filter

Pillar 4 now skips, on its own:

- windows touching **8:30 a.m. New York time** on weekdays (CPI, jobs report, PPI, jobless claims)
- **FOMC** afternoons (2:00 statement, 2:30 press conference). The 2025–2027 dates are built in.
- **volatility jumps**, when the last 15 minutes move much more than usual

For any other event, add a line to `data/spot/news_days.csv`, for example `2028-01-26 14:00 FOMC` (date, New York
time, label). It can't know about surprise news before the price moves; the volatility check is what catches that.

## Paper vs backtest

The **Paper vs backtest** panel compares your paper tickets with what the backtest expected, and warns you if
your win rate falls well below it. It also shows the gate: **profitable paper trades with the rules followed,
out of 100**. Real orders stay off. From Terminal: `python -m s33k3r.kalshi15 track`.

## Phone alerts (recording stopped, and 4/4)

Alerts use **ntfy**, a free app with no account.

1. Install **ntfy** on your phone (App Store or Google Play).
2. On the Mac:

   ```bash
   cd ~/s33k3r
   source .venv/bin/activate
   python -m s33k3r.kalshi15 alerts --setup
   ```

   It prints a private topic name such as `s33k3r-3f9a1c2b7d10`.
3. In the ntfy app, tap **+**, type that topic name and tap **Subscribe**.
4. Test it: `python -m s33k3r.kalshi15 alerts --test`. Your phone should buzz.

From then on you get two kinds:

- **Recording stopped.** If the laptop dies, sleeps, goes offline, or you close v2, your phone hears about it 10 to 20
  minutes later. This works with the laptop off: v2 leaves a message with ntfy that is due in 20 minutes and keeps
  pushing it back while prices are being saved. When nobody pushes it back, ntfy sends it. If only the recorder stops,
  v2 tells you itself in about 4 minutes. You also get a quiet message when recording is back. Closing v2 on purpose
  sets it off too: run `alerts --off` first if you don't want that. It needs v2 running with live data (`serve`, not
  `--sim`). It stays quiet while Kalshi itself has no market open.
- **4/4.** One per window, only when all 4 pillars pass on live data, while the dashboard is open. To skip these and
  only hear about the recording, use `alerts --setup --recording-only`.

To get 4/4 alerts without keeping the browser open, run this instead of `serve`:

```bash
python -m s33k3r.kalshi15 watch
```

An alert is a
nudge to look, not an order: open the page, check again, and skip it if the window is almost over. Turn
alerts off with `python -m s33k3r.kalshi15 alerts --off`.

## The same thing from Terminal (optional)

```bash
python -m s33k3r.kalshi15 check       # verdict card for the window open now
python -m s33k3r.kalshi15 take        # on BUY, record a paper ticket
python -m s33k3r.kalshi15 settle --emotion 2 --lesson "waited for the push"   # after the close
python -m s33k3r.kalshi15 status                   # equity, today's P&L, lock, open ticket
```

## If something goes wrong

- **`command not found: python`**: you're outside the environment. Run `source .venv/bin/activate` first.
- **"Couldn't load live data"**: an exchange or Kalshi didn't answer. Wait a minute and press Run check, or
  use Sim.
- **"Address already in use"**: it's already running in another Terminal window. Use that one, or run
  `python -m s33k3r.kalshi15 serve --port 8001` and open http://127.0.0.1:8001.
