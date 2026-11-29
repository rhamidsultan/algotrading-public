"""Each day's closing NIFTY and India VIX from the data set a backtest runs on (plan step 5).

The day filters (strategies/_common.RegimeFilter) compare NIFTY with yesterday's close and VIX with yesterday's
VIX. Live, Zerodha gives the exchange's previous close. A backtest gives the previous trading day's close **from
its own data set** (1-minute: NIFTY_minute; 1-second: data/sec1/<day>/NIFTY.csv). When that day is not in the data
set (a recording missed, a day left out), the gap and VIX-spike checks are skipped that day and the log says so;
an older close would change what the filter means. `warm_up` seeds the filters' history with the trading days
before the backtest starts, so they work from the first day.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pandas as pd

CLOSE_BY = time(15, 30)
WARM_UP_DAYS = 10


class DailyCloses:
    def __init__(self, closes: dict, is_trading_day):
        self.closes = closes                   # {date: (close, vix or None)}
        self.is_trading_day = is_trading_day   # the market calendar (holidays), not the days the data set kept

    def prev_day(self, d: date) -> date:
        p = d - timedelta(days=1)
        for _ in range(15):
            if self.is_trading_day(p):
                return p
            p -= timedelta(days=1)
        return p

    def prev(self, now: datetime):
        """(close, vix close, missing) of the trading day before `now`'s day."""
        p = self.prev_day(now.date())
        c = self.closes.get(p)
        if c is None:
            return None, None, True
        return c[0], c[1], False

    def before(self, start: date, n: int = WARM_UP_DAYS) -> list:
        """[[iso date, close, vix]] of up to n trading days with closes before `start`, oldest first."""
        days = sorted(d for d in self.closes if d < start)[-n:]
        return [[d.isoformat(), float(self.closes[d][0]), self.closes[d][1]] for d in days]


def from_minute_frame(df: pd.DataFrame) -> dict:
    """{date: (last close by 15:30, last VIX)} of an index 1-minute frame (index = bar time)."""
    if df is None or df.empty:
        return {}
    d = df[df.index.time <= CLOSE_BY]
    out = {}
    for day, g in d.groupby(d.index.date):
        v = g["vix"].dropna() if "vix" in g else pd.Series(dtype=float)
        out[day] = (float(g["close"].iloc[-1]), float(v.iloc[-1]) if len(v) else None)
    return out


def warm_up(strategy, closes: DailyCloses, start: date, n: int = WARM_UP_DAYS) -> int:
    """Seed every RegimeFilter the strategy holds (an empty history) with the n trading days before `start`."""
    from .strategies._common import RegimeFilter
    hist = closes.before(start, n)
    seeded = 0
    for v in list(vars(strategy).values()):
        if isinstance(v, RegimeFilter) and not v.days and hist:
            v.days = [list(x) for x in hist]
            seeded += 1
    return seeded
