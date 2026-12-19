"""S33K3R v2: spot BTC/USD 4-pillar confluence engine and risk manager (paper trading).

Separate from the Kalshi 15-minute bot. It reuses the shared candle and indicator code
(`prices`, `indicators`, `setups`) and adds:

- `data`     5m / 15m / 1H / 4H candles for BTC-USD
- `pillars`  the four confluence checks (HTF trend, key location, momentum, R:R & execution)
- `risk`     position sizing, 2R minimum, daily loss lock, 2-losses-in-a-row lock, no widening stops
- `journal`  paper-trade journal and the session lock state
- `card`     the verdict card text

Run: `python -m s33k3r.spot check` (see `python -m s33k3r.spot --help`).
"""
