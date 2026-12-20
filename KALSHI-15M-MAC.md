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

1. Look at the economic calendar (CPI, FOMC, jobs report and so on). If nothing big lands before the current
   window closes, tick **No major macro news before this window closes**. Until you tick it, pillar 4 fails.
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
python -m s33k3r.kalshi15 backtest --days 30
```

The first run downloads 30 days of settled Kalshi windows, their prices, and about 6 weeks of BTC candles, so it
takes several minutes. Later runs only fetch what's new (add `--no-download` to skip the download). It prints a
table and saves it so the dashboard's **Backtest** panel shows it after you reload the page.

How to read it: the **edge ≥3¢** row is the live rules. The **95% range** column matters most. If that range
includes $0, the rules can't be told apart from luck yet. The rows above and below show what other edge
rules would have done, and whether pillars 1–3 help. The backtest assumes you always got the quoted price
and that there was never news, so real results will likely be worse.

## Phone alerts (only at 4/4)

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

From then on you get one notification per window, only when all 4 pillars pass on live data, while the
dashboard is open. To get alerts without keeping the browser open, run this instead of `serve`:

```bash
python -m s33k3r.kalshi15 watch --news-clear
```

Only use `--news-clear` on days you've checked the calendar (no CPI, FOMC or jobs report). An alert is a
nudge to look, not an order: open the page, check again, and skip it if the window is almost over. Turn
alerts off with `python -m s33k3r.kalshi15 alerts --off`.

## The same thing from Terminal (optional)

```bash
python -m s33k3r.kalshi15 check --news-clear       # verdict card for the window open now
python -m s33k3r.kalshi15 take --news-clear        # on BUY, record a paper ticket
python -m s33k3r.kalshi15 settle --emotion 2 --lesson "waited for the push"   # after the close
python -m s33k3r.kalshi15 status                   # equity, today's P&L, lock, open ticket
```

## If something goes wrong

- **`command not found: python`**: you're outside the environment. Run `source .venv/bin/activate` first.
- **"Couldn't load live data"**: an exchange or Kalshi didn't answer. Wait a minute and press Run check, or
  use Sim.
- **"Address already in use"**: it's already running in another Terminal window. Use that one, or run
  `python -m s33k3r.kalshi15 serve --port 8001` and open http://127.0.0.1:8001.
