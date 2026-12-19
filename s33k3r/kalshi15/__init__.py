"""S33K3R v2 · Kalshi 15-minute mode (paper trading only, never places orders).

For Kalshi's 15-minute up/down markets (BTC now: series KXBTC15M). Each window asks: will BTC settle at or
above the strike when the 15 minutes end? You buy YES or NO; a contract pays $1 if right and $0 if wrong.
There is no stop-loss: the most you can lose is what you paid.

The 4 pillars, rewritten for that game:
1. HTF trend     the 1H/4H trend (same rule as the spot engine) agrees with the side
2. Strike buffer price is clearly away from the strike, not in the no-man's land around it
3. Momentum      the last 1–5 minutes are pushing away from the strike, not back toward it
4. Edge & sanity the engine's chance beats Kalshi's price after fees, with time, data and news checks

Modules: `assets` (pluggable coin/asset list), `market` (Kalshi window + odds), `data` (live and simulated
inputs), `pillars`, `risk` (contracts for the $ budget), `verdict`, `paper` (one open paper ticket, settle
into the shared journal), `card`, `web` (dashboard routes). Run: `python -m s33k3r.kalshi15 --help`.
"""
