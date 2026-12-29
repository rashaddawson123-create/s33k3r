"""Stronger coin. Once a week, hold whichever of Bitcoin or Ethereum rose more over the last three months, sized to
a 40% yearly swing. Hold cash if neither rose."""
import pandas as pd


def weights(d):
    c = pd.DataFrame({a: d[a]["close"] for a in ("BTC", "ETH")})
    gain = c / c.shift(63) - 1
    size = (0.4 / (c.pct_change().rolling(21).std() * 252 ** 0.5)).clip(upper=1)
    best = gain.eq(gain.max(axis=1), axis=0) & (gain > 0)
    w = size.where(best, 0.0)
    friday = pd.Series(c.index.dayofweek == 4, c.index)
    return w.where(friday, axis=0).ffill().fillna(0.0)
