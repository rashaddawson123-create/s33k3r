"""Commodity funds, for ideas that name them in MARKETS: gold, energy, industrial metals and farm goods.

Prices are Yahoo's daily 4 PM New York closes, laid onto the lab's weekday bars. On a US market holiday the last close
is carried over, `traded` is False and the lab refuses a change of position. `close` is a total return index: it
starts at the first day's price and reinvests payouts, so a new payout never rewrites older values.
"""
from __future__ import annotations

import time

import httpx
import pandas as pd

from . import data

# cost per dollar traded: half the 30-day median spread on 2026-12-24, never under 0.03%. Fund fees are in the price.
FUNDS = {"GLD": 0.0003, "DBE": 0.0012, "DBB": 0.0003, "DBA": 0.0003}
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}"
FROM = 1_483_228_800          # 2017-01-01, so a one-year look back is ready when the screen starts
YEAR = 252                    # US trading days
BIG_MOVE = 0.25               # a one-day move past this is treated as a bad price
# Payouts Yahoo was late to list or never listed, keyed by the first day without the payout. The three energy, metals and
# farm funds pay once a year, in December. From 2026 on, each year needs an entry here or at Yahoo (0.0 = none was paid).
PAYOUTS = {("DBE", "2026-12-21"): 0.943, ("DBB", "2026-12-21"): 0.7798, ("DBA", "2026-12-21"): 0.8159}
YEARLY_PAYERS = {"DBE", "DBB", "DBA"}
ONE_OFF = {"2018-12-05", "2025-01-09"}   # markets shut for a day of mourning


def _easter(y: int) -> pd.Timestamp:
    a, b, c = y % 19, y // 100, y % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * k) // 451
    n = h + k - 7 * m + 114
    return pd.Timestamp(y, n // 31, n % 31 + 1)


def holidays(y: int) -> set[pd.Timestamp]:
    """Weekdays when US stock markets are shut."""
    nth = lambda m, dow, n: pd.date_range(f"{y}-{m:02}-01", periods=7)[  # noqa: E731
        [x.dayofweek == dow for x in pd.date_range(f"{y}-{m:02}-01", periods=7)]][0] + pd.Timedelta(days=7 * (n - 1))
    memorial = pd.Timestamp(y, 5, 31)
    out = {nth(1, 0, 3), nth(2, 0, 3), _easter(y) - pd.Timedelta(days=2),
           memorial - pd.Timedelta(days=memorial.dayofweek), nth(9, 0, 1), nth(11, 3, 4)}
    for m, d in [(1, 1), (7, 4), (12, 25)] + ([(6, 19)] if y >= 2022 else []):
        x = pd.Timestamp(y, m, d)
        if x.dayofweek == 5 and m != 1:      # a Saturday New Year isn't moved to the Friday
            x -= pd.Timedelta(days=1)
        elif x.dayofweek == 6:
            x += pd.Timedelta(days=1)
        out.add(x)
    return {x for x in out if x.dayofweek < 5} | {pd.Timestamp(x) for x in ONE_OFF if x[:4] == str(y)}


def raw(fund: str) -> pd.DataFrame:
    """Each trading day's unadjusted close and payout."""
    with httpx.Client(timeout=30, headers={"User-Agent": "Mozilla/5.0"}) as http:
        got = data._page(http, {"period1": FROM, "period2": int(time.time()), "interval": "1d", "events": "div,split"},
                         URL.format(fund))
    return parse(fund, got)


def parse(fund: str, got: dict) -> pd.DataFrame:
    try:
        x = got["chart"]["result"][0]
        day = pd.to_datetime(x["timestamp"], unit="s", utc=True).tz_convert("America/New_York").tz_localize(None).normalize()
        d = pd.DataFrame({"raw": x["indicators"]["quote"][0]["close"], "payout": 0.0}, day)
        for e in x.get("events", {}).get("dividends", {}).values():
            when = pd.Timestamp(e["date"], unit="s", tz="UTC").tz_convert("America/New_York").tz_localize(None).normalize()
            d.loc[when, "payout"] = e["amount"]
        for (f, when), amount in PAYOUTS.items():
            if f == fund and pd.Timestamp(when) in d.index:
                d.loc[when[:7], "payout"] = 0.0
                d.loc[when, "payout"] = amount
    except (KeyError, IndexError, TypeError) as err:
        raise data.BadData(f"Yahoo's answer for {fund} can't be read") from err
    if x.get("events", {}).get("splits"):
        raise data.BadData(f"{fund} has had a share split, which the lab can't handle yet")
    d = d[~d.index.duplicated(keep="last")].sort_index()
    if d["raw"].isna().any() or (d["raw"] <= 0).any():
        raise data.BadData(f"{fund} has a missing or zero price")
    if fund in YEARLY_PAYERS:
        known = {x.year for x in d.index[d["payout"] > 0]} | {int(w[:4]) for f, w in PAYOUTS if f == fund}
        for y in range(2026, d.index[-1].year + 1):
            # before the first day it could go ex-payout: a price logged without it couldn't be corrected later
            if d.index[-1] >= pd.Timestamp(y, 12, 15) and y not in known:
                raise data.BadData(f"{fund}'s December {y} payout isn't known yet; add it to PAYOUTS")
    grow = (d["raw"] + d["payout"]) / d["raw"].shift(1)
    if ((grow - 1).abs() > BIG_MOVE).any():
        raise data.BadData(f"{fund} moved over {BIG_MOVE:.0%} in a day, which looks like a bad price")
    d["close"] = d["raw"].iloc[0] * grow.fillna(1).cumprod()
    return d


def bars(fund: str, d: pd.DataFrame, index: pd.DatetimeIndex) -> pd.DataFrame:
    """Lay a fund's days onto the lab's bars. A weekday with no price must be a known holiday."""
    # Yahoo's last row can be the day still trading or a stray; only bars the lab already has are used
    lost = [x for x in index.difference(d.index) if x not in holidays(x.year)]
    if lost:
        raise data.BadData(f"no {fund} price for {lost[0].date()}")
    out = pd.DataFrame({"close": d["close"], "raw": d["raw"], "payout": d["payout"],
                        "year_return": d["close"] / d["close"].shift(YEAR) - 1})
    out = out.reindex(d.index.union(index)).ffill().reindex(index)
    out["traded"] = index.isin(d.index)
    out.loc[~out["traded"], "payout"] = 0.0
    if out["close"].isna().any():
        raise data.BadData(f"{fund} prices start too late")
    return out


def add(d: dict[str, pd.DataFrame], names) -> dict[str, pd.DataFrame]:
    unknown = set(names) - set(FUNDS)
    if unknown:
        raise data.BadData(f"the lab has no prices for {', '.join(sorted(unknown))}")
    return {**d, **{f: bars(f, raw(f), d["BTC"].index) for f in FUNDS if f in set(names)}}


def bonds_year_return(index: pd.DatetimeIndex) -> pd.Series:
    """7 to 10 year US Treasury bonds (IEF), payouts included, over the last 252 trading days. A signal, never traded."""
    return bars("IEF", raw("IEF"), index)["year_return"]


def monthly_gap(fund: pd.DataFrame, other: pd.DataFrame) -> pd.Series:
    """How far each month's total return here is from a second source's (columns: close, adjusted close)."""
    mine = fund["close"].groupby(fund.index.to_period("M")).last().pct_change()
    theirs = other["adjusted close"].sort_index()
    theirs.index = theirs.index.to_period("M")
    return (mine - theirs.pct_change()).dropna()


