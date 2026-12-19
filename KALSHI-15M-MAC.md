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
4. After the window closes, go to **Paper ticket**, leave "How it settled" on **Ask Kalshi** (or pick YES/NO
   yourself), choose your emotion from 1 to 5, write a one-sentence lesson and press **Settle & log**.
5. Two losses in a row, or $20 down on the day, locks the session until tomorrow: **SESSION LOCKED, STEP AWAY**.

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
