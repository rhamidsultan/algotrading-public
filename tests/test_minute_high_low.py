"""1-minute backtests see an option's high / low inside the minute from every candle source, and a stop hit inside
a minute fills at its level (or the open on a jump), not at the minute's extreme (17 Nov 2026, intraday_strangle)."""
from datetime import date, datetime

import pandas as pd

from algolab import engine, option_candles as oc
from algolab.config import load_config
from algolab.feeds import HistoricalFeed, OptionStore
from algolab.models import Contract
from algolab.strategy import Strategy

DAY = date(2026, 11, 17)


def _store(tmp_path, candles: dict, root="options_1min"):
    """candles {"HH:MM": (open, high, low, close)} for the 25350 CE, saved as Zerodha 1-minute candles."""
    rows = [{"time": pd.Timestamp(f"{DAY} {t}"), "open": o, "high": h, "low": lo, "close": c, "volume": 650, "oi": 1}
            for t, (o, h, lo, c) in candles.items()]
    oc.save(oc.path("NIFTY", DAY, 25350, "CE", tmp_path / root), pd.DataFrame(rows))
    store = OptionStore("NIFTY", root=tmp_path / "options")
    store.minute_root = tmp_path / "options_1min" / "NIFTY"
    store.sec1_minute_root = tmp_path / "options_1min_sec1" / "NIFTY"
    return store


def test_bars_come_from_zerodha_and_built_candles(tmp_path):
    store = _store(tmp_path, {"10:22": (99.9, 103.9, 98.05, 99.65)})
    c = Contract("NIFTY", DAY, 25350, "CE")
    b = store.bars(c)
    assert b is not None and b["high"].iloc[0] == 103.9 and str(b.index[0]) == f"{DAY} 10:23:00"   # indexed by bar end
    store2 = _store(tmp_path / "x", {"10:22": (99.9, 103.0, 98.0, 99.0)}, root="options_1min_sec1")
    assert store2.bars(c)["high"].iloc[0] == 103.0


class ShortCall(Strategy):
    """Sells the 25350 CE at 10:00 with a stop at 102.96 (its leg_levels), buys back when the price is at or above."""
    name = "t_short_call"

    def __init__(self, **kw):
        super().__init__(**kw)
        self.open = False

    def on_bar(self, ctx):
        c = ctx.option(DAY, 25350, "CE")
        if ctx.now.strftime("%H:%M") == "10:00" and not ctx.positions and not self.open:
            ctx.sell(c, 1, "Entry")
            self.open = True
        elif c in ctx.positions and ctx.price(c) >= 102.96:
            ctx.close(c, "Leg stop")

    def leg_levels(self, ctx):
        return {c.label: {"sl": 102.96} for c in ctx.positions}


def _df(start="09:16", end="15:30", hi=None):
    idx = pd.date_range(f"{DAY} {start}", f"{DAY} {end}", freq="1min")
    df = pd.DataFrame({"open": 25400.0, "high": 25400.0, "low": 25400.0, "close": 25400.0, "vix": 15.0}, index=idx)
    if hi:
        for t, h in hi.items():                                       # NIFTY's high in that minute (calls follow it)
            df.loc[pd.Timestamp(f"{DAY} {t}"), "high"] = h
    return df


def _run(store, candles_df, cfg=None):
    cfg = cfg or load_config()
    feed = HistoricalFeed(candles_df, cfg, store, real_only=True)
    broker = engine.make_broker(cfg)
    logs: list = []
    stats: dict = {}
    engine.run(feed, ShortCall(), broker, logs, resting_out=stats)
    return broker, feed, stats


def test_a_spike_inside_the_minute_stops_the_leg_at_its_level(tmp_path):
    mins = {f"{h:02d}:{m:02d}": (61.0, 61.5, 60.5, 61.0) for h in (9, 10, 11) for m in range(60) if (h, m) >= (9, 16)}
    mins["10:22"] = (99.9, 103.9, 98.05, 99.65)                       # 17 Nov: 103.90 inside, closes 99.65
    store = _store(tmp_path, mins)
    broker, feed, stats = _run(store, _df(end="11:59", hi={"10:23": 25440.0}))
    buys = [f for f in broker.fills if f.side == "BUY"]
    assert len(buys) == 1 and buys[0].time.strftime("%H:%M") < "10:24"            # caught in that minute
    assert 102.96 <= buys[0].price <= 103.6                    # at the stop (+ the spread rule), not 103.90
    assert stats.get("stops_at_level") == 1 and not feed.closes_only_days


def test_without_candles_the_day_is_counted_as_closes_only(tmp_path):
    d = tmp_path / "options" / "NIFTY" / DAY.isoformat()
    d.mkdir(parents=True)
    times = pd.date_range(f"{DAY} 09:16", f"{DAY} 11:59", freq="1min")
    (d / "25350CE.csv").write_text("time,last,bid,ask\n" + "\n".join(f"{t},61,," for t in times) + "\n")
    store = OptionStore("NIFTY", root=tmp_path / "options")
    store.minute_root = store.sec1_minute_root = tmp_path / "none"
    broker, feed, _ = _run(store, _df(end="11:59"))
    assert feed.closes_only_days == {DAY}
