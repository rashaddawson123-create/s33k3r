"""Automatic news and volatility filter for pillar 4. It applies to your own checks, the auto paper trader and the
backtest alike; there is nothing to tick.

A 15-minute window is skipped when it touches a scheduled US release, or when Bitcoin just jumped:

- 8:30 a.m. New York time, every weekday: CPI, jobs report (NFP), PPI, retail sales, jobless claims and
  GDP all land at 8:30. Windows overlapping 8:20–8:45 ET are skipped (two windows a day).
- FOMC decision days: the 2:00 p.m. statement and 2:30 press conference. Windows overlapping 1:55–3:00 ET
  are skipped. The 2025–2027 dates are built in (from the Federal Reserve's published calendar, with the 2027
  schedule as revised on 2026-11-12: check federalreserve.gov/monetarypolicy/fomccalendars.htm). Add later ones, or any other event, to
  data/spot/news_days.csv, one per line:  2027-01-27 14:00 FOMC   (date, New York time, label)
  An added event blocks windows from 10 minutes before to 45 minutes after its time.
- Volatility jump: the last 15 one-minute candles' ATR is more than 2.5× the typical one-minute range of
  the two hours before. Something just happened; the engine's odds assume calm conditions.

The backtest applies the same filter, so its results include these skips.
"""
from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ..spot import journal

ET = ZoneInfo("America/New_York")
MORNING = ((8, 20), (8, 45))
FOMC_SPAN = ((13, 55), (15, 0))
EVENT_BEFORE, EVENT_AFTER = timedelta(minutes=10), timedelta(minutes=45)
JUMP_RATIO = 2.5
FOMC_DAYS = {  # decision (second) day of each scheduled meeting
    "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10",
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09",
    # no 2027-10-27: that meeting is about long-run strategy and announces no rate decision
    "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-11-17",
}


def extra_events(path: Path | None = None) -> list[tuple[datetime, str]]:
    """Events you added in news_days.csv, as New York times."""
    p = (path or journal.folder()) / "news_days.csv"
    out = []
    if not p.exists():
        return out
    for line in p.read_text().splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2 or line.lstrip().startswith("#"):
            continue
        try:
            t = datetime.strptime(f"{parts[0]} {parts[1]}", "%Y-%m-%d %H:%M").replace(tzinfo=ET)
        except ValueError:
            continue
        out.append((t, parts[2] if len(parts) > 2 else "event"))
    return out


def _overlaps(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> bool:
    return a0 < b1 and b0 < a1


def scheduled(open_ts: float, close_ts: float, events: list[tuple[datetime, str]] | None = None) -> str | None:
    """Why this window touches scheduled news, or None."""
    o, c = datetime.fromtimestamp(open_ts, ET), datetime.fromtimestamp(close_ts, ET)
    day = o.replace(hour=0, minute=0, second=0, microsecond=0)

    def at(hm):
        return day.replace(hour=hm[0], minute=hm[1])
    if o.weekday() < 5 and _overlaps(o, c, at(MORNING[0]), at(MORNING[1])):
        return "8:30 a.m. ET US data release window (CPI / jobs / PPI / claims)"
    if o.strftime("%Y-%m-%d") in FOMC_DAYS and _overlaps(o, c, at(FOMC_SPAN[0]), at(FOMC_SPAN[1])):
        return "FOMC decision / press conference window"
    for t, label in events or []:
        if _overlaps(o, c, t - EVENT_BEFORE, t + EVENT_AFTER):
            return f"{label} at {t:%H:%M} ET"
    return None


def jump(m1: list[dict]) -> str | None:
    """Why the last 15 minutes look like a shock, or None."""
    if len(m1) < 60:
        return None
    tr = [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(m1, m1[1:])]
    recent, before = tr[-15:], tr[-120:-15]
    base = statistics.median(before) if before else 0
    if base <= 0:
        return None
    ratio = (sum(recent) / len(recent)) / base
    return f"volatility jump: last 15 min moving {ratio:.1f}× the usual 1-minute range" if ratio > JUMP_RATIO else None


def blocked(open_ts: float, close_ts: float, m1: list[dict], events: list[tuple[datetime, str]] | None = None) -> str | None:
    return scheduled(open_ts, close_ts, events) or jump(m1)
