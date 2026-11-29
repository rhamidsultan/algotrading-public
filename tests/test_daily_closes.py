"""The day filters use yesterday's close from the backtest's own data set; a missing yesterday skips the checks;
10 warm-up days before the start (plan step 5)."""
from datetime import date, datetime
from types import SimpleNamespace

import pandas as pd

from algolab.config import load_config
from algolab.daily_closes import DailyCloses, from_minute_frame, warm_up
from algolab.feeds import Feed
from algolab.strategies._common import RegimeFilter


def _frame(days):
    rows = []
    for d, close, vix in days:
        for t, px in (("09:16", close - 50), ("15:30", close), ("15:31", close + 999)):   # 15:31: after the close
            rows.append((pd.Timestamp(f"{d} {t}"), px, vix))
    return pd.DataFrame({"close": [r[1] for r in rows], "vix": [r[2] for r in rows]}, index=[r[0] for r in rows])


def test_closes_from_a_minute_frame_and_the_previous_trading_day():
    closes = from_minute_frame(_frame([("2026-11-13", 25900.0, 12.5), ("2026-11-16", 26000.0, 13.0)]))
    assert closes[date(2026, 11, 13)] == (25900.0, 12.5)
    cal = Feed(load_config())
    d = DailyCloses(closes, cal.is_trading_day)
    assert d.prev(datetime(2026, 11, 16, 9, 20)) == (25900.0, 12.5, False)     # Friday before the Monday
    assert d.prev(datetime(2026, 11, 18, 9, 20))[2] is True                    # 17 Nov not in the set: missing


class _Ctx(SimpleNamespace):
    def log(self, m):
        self.logs.append(m)


def _p(**kw):
    base = dict(vix_min=10.0, vix_max=25.0, vix_spike_pct=10.0, gap_pct=0.6, iv_rv_min=0.0, rv_days=10, events="ignore")
    return SimpleNamespace(**{**base, **kw})


def test_gap_filter_uses_the_data_sets_close_and_skips_when_yesterday_is_missing():
    feed = SimpleNamespace(daily=object())
    r = RegimeFilter()
    ctx = _Ctx(now=datetime(2026, 11, 16, 9, 20), spot=26200.0, vix=13.0, prev_close=26000.0, prev_vix_close=12.5,
               prev_close_missing=False, feed=feed, logs=[])
    why = r.check(ctx, _p())
    assert why and "+0.77%" in why and "this data set" in why
    ctx2 = _Ctx(now=datetime(2026, 11, 18, 9, 20), spot=26200.0, vix=20.0, prev_close=None, prev_vix_close=None,
                prev_close_missing=True, feed=feed, logs=[])
    r.days = [["2026-11-13", 25000.0, 10.0]]                     # an older close: not used for the gap
    assert r.check(ctx2, _p()) is None
    assert any("previous trading day is not in this data set" in m for m in ctx2.logs)


def test_warm_up_seeds_the_filters_history():
    closes = {date(2026, 11, d): (25000.0 + d, 12.0) for d in (3, 4, 5, 6, 9, 10, 11, 12, 13, 16, 17, 18)}
    dc = DailyCloses(closes, Feed(load_config()).is_trading_day)

    class S:
        def __init__(self):
            self.regime = RegimeFilter()
    s = S()
    assert warm_up(s, dc, date(2026, 11, 17)) == 1
    assert len(s.regime.days) == 10 and s.regime.days[-1][0] == "2026-11-16" and s.regime.days[0][0] == "2026-11-03"
    assert s.regime.realised_vol(5) is not None                   # works on day one
