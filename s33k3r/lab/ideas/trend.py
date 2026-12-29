"""Slow Bitcoin trend. A quarter of the account for each average (about 20, 50, 100 and 200 days) the price is
above, cut back when Bitcoin is swinging more than 40% a year, traded only when the change is over 10 points.
Same rule as the "ETF-like" test in the 2026-12-29 research. `speed` stretches or shrinks all four averages."""
import pandas as pd

SETTINGS = [{"speed": 1.0}, {"speed": 0.5}, {"speed": 0.75}, {"speed": 1.5}, {"speed": 2.0}]  # first one is examined


def weights(d, speed=1.0):
    c = d["BTC"]["close"]
    mix = sum((c > c.rolling(round(n * speed)).mean()).astype(float) for n in (14, 36, 71, 143)) / 4
    swing = c.pct_change().fillna(0).rolling(21).std() * 252 ** 0.5
    want = (mix * (0.4 / swing).clip(upper=1)).fillna(0)
    out, cur = [], 0.0
    for x in want:
        if abs(x - cur) > 0.1 or (x == 0 and cur != 0):
            cur = x
        out.append(cur)
    return pd.DataFrame({"BTC": out}, index=c.index)
