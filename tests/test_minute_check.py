"""algolab/minute_check.py: grades each day as a 1-minute backtest would see it."""
from datetime import date

import pandas as pd

from algolab import minute_check as mc
from algolab import option_candles as oc
from algolab.config import load_config
from algolab.feeds import OptionStore

EXP = date(2026, 11, 3)


def _spot(days):
    parts = []
    for d in days:
        t = pd.date_range(f"{d} 09:16", periods=375, freq="1min")
        parts.append(pd.DataFrame({"close": 23010.0, "vix": 12.0}, index=t))
    return pd.concat(parts)


def _minutes(d):
    return pd.date_range(f"{d} 09:15", periods=375, freq="1min")


def test_days_are_graded_like_the_1_minute_engine_sees_them(tmp_path):
    store = OptionStore("NIFTY", root=tmp_path / "options")
    store.minute_root = tmp_path / "z" / "NIFTY"
    store.sec1_minute_root = tmp_path / "s" / "NIFTY"
    store.raw_root = None
    full, closes, wrong = "2026-10-28", "2026-10-29", "2026-10-30"
    for k in range(-5, 6):
        for right in ("CE", "PE"):
            strike = 23000 + 50 * k
            # 27 Oct: candles (open/high/low/close) for every strike
            c = pd.DataFrame({"time": _minutes(full), "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                              "volume": 1, "oi": 1})
            # 29 Oct: candles too, but not the at-the-money strike: it is not listed
            if k != 0:
                c = pd.concat([c, c.assign(time=_minutes(wrong))])
            oc.save(oc.path("NIFTY", EXP, strike, right, tmp_path / "s"), c)
            # 28 Oct: closes only (recorded prices, no candles)
            p = store.path(__import__("algolab.models", fromlist=["Contract"]).Contract("NIFTY", EXP, strike, right))
            p.parent.mkdir(parents=True, exist_ok=True)
            pd.DataFrame({"time": _minutes(closes) + pd.Timedelta(minutes=1), "last": 100.0, "bid": 99.5,
                          "ask": 100.5}).to_csv(p, index=False)
    days, rows = mc.check(load_config(), spot=_spot([full, closes, wrong, "2026-11-02"]), store=store, exchange=set())
    g = {d["day"]: d for d in days}
    assert g[full]["grade"] == "full" and g[full]["core_full"] == 10
    assert g[closes]["grade"] == "closes only" and g[closes]["core_closes_only"] == 10
    assert g[wrong]["grade"] == "ATM not listed"
    assert g["2026-11-02"]["grade"] == "no options"
    assert g[full]["prev_day_in_set"] is False and g[closes]["prev_day_in_set"] is True
    assert len(rows) == 4 * 22
    text = mc.report(days, tmp_path / "report.md")
    assert "**closes only**: 1 days" in text and "| 2026-10-30 | ATM not listed |" in text


def test_the_previous_day_comes_from_the_exchange_calendar():
    """A holiday is not a missing day (31 Mar 2025, Id-ul-Fitr); after the stored bhavcopies, weekdays count
    unless config.yaml lists the day as a holiday."""
    ex = {date(2025, 3, 27), date(2025, 3, 28), date(2025, 4, 1)}
    assert mc._prev_trading_day(date(2025, 4, 1), set(), ex) == date(2025, 3, 28)
    assert mc._prev_trading_day(date(2026, 11, 11), set(), ex) == date(2026, 11, 10)
    assert mc._prev_trading_day(date(2026, 11, 10), {date(2026, 11, 9)}, ex) == date(2026, 11, 6)
