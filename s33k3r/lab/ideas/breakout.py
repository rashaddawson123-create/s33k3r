"""Breakout ensemble on Bitcoin. For each of nine windows (5 to 360 days), buy at a new closing high and sell at a
trailing stop halfway between the window's high and low. Sized to a 25% yearly swing, never borrowing.
From "Catching Crypto Trends" (Zarattini, Pagani, Barbon, 2025)."""
import numpy as np
import pandas as pd

DAYS = (5, 10, 20, 30, 60, 90, 150, 250, 360)


def weights(d):
    c = d["BTC"]["close"]
    x = c.to_numpy()
    total = np.zeros(len(x))
    for days in DAYS:
        n = max(2, round(days * 5 / 7))
        hi, lo = c.rolling(n).max().to_numpy(), c.rolling(n).min().to_numpy()
        held, stop = False, 0.0
        for t in range(n - 1, len(x)):
            mid = (hi[t] + lo[t]) / 2
            if held:
                stop = max(stop, mid)
                held = x[t] > stop
            elif x[t] >= hi[t]:
                held, stop = True, mid
            total[t] += held
    swing = c.pct_change().rolling(64).std() * 252 ** 0.5
    w = (pd.Series(total / len(DAYS), c.index) * (0.25 / swing).clip(upper=1)).fillna(0)
    out, cur = [], 0.0
    for v in w:
        if abs(v - cur) > 0.05 or (v == 0 and cur != 0):
            cur = v
        out.append(cur)
    return pd.DataFrame({"BTC": out}, index=c.index)
