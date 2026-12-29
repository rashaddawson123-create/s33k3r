"""Year momentum. At each month's first bar, hold Bitcoin and Ethereum (half the account each) if it is up over the
past 12 months, sized to a 40% yearly swing. Follows the volatility-scaled momentum of Kumar and Jenefer (2026)
and Moskowitz, Ooi and Pedersen (2012), without shorting."""
import pandas as pd


def weights(d):
    c = pd.DataFrame({a: d[a]["close"] for a in ("BTC", "ETH")})
    size = (0.4 / (c.pct_change().rolling(63).std() * 252 ** 0.5)).clip(upper=1) / 2
    w = size.where(c > c.shift(252), 0.0)
    month = c.index.to_period("M")
    first = pd.Series(month != pd.Series(month).shift(1).to_numpy(), c.index)
    first.iloc[0] = False
    return w.where(first, axis=0).ffill().fillna(0.0)
