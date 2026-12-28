"""28 Dec 2026 (Hamid): a stopped leg of intraday_strangle is sold again `reentry_drop_pct` % below the highest price it
touched since its stop was hit, not at the first sold price. The new stop is leg_stop_pct above the new sold price."""
import json
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import pytest

from algolab.models import Contract
from algolab.strategies.intraday_strangle import IntradayStrangle

EXP = date(2026, 12, 29)
CE, PE = Contract("NIFTY", EXP, 25400, "CE"), Contract("NIFTY", EXP, 25400, "PE")
T0 = datetime(2026, 12, 28, 10, 0)


class Ctx:
    spot, vix, net_realized, unrealized = 25400.0, 15.0, 0.0, 0.0

    def __init__(self):
        self.now, self.positions, self.logs, self.orders = T0, {CE: 1, PE: 1}, [], []
        self.px = {CE: 100.0, PE: 100.0}

    def option(self, expiry, strike, right):
        return Contract("NIFTY", expiry, strike, right)

    def price(self, c):
        return self.px[c]

    def log(self, m):
        self.logs.append(m)

    def close(self, c, reason=""):
        self.positions.pop(c)
        self.orders.append(("BUY", c.right, self.px[c]))

    def sell(self, c, lots, reason="", group=""):
        self.positions[c] = 1
        self.orders.append(("SELL", c.right, self.px[c]))
        return SimpleNamespace(price=self.px[c])


def _start(**params):
    s = IntradayStrangle(**{"leg_stop_pct": 70, "trail_to_cost": False, "reentry_drop_pct": 20, **params})
    s.regime.observe = lambda ctx: None
    leg = lambda: {"strike": 25400, "first": 100.0, "sold": 100.0, "stop": 170.0, "open": True, "reentries": 0}  # noqa: E731
    s.day = {"date": T0.date().isoformat(), "expiry": EXP.isoformat(), "group": "001", "start_realized": 0.0,
             "legs": {"CE": leg(), "PE": leg()}}
    return s, Ctx()


def _prices(s, ctx, *prices, c=CE):
    for x in prices:
        ctx.now += timedelta(seconds=1)
        ctx.px[c] = x
        s.on_bar(ctx)


def test_sold_again_20_pct_below_the_high_with_a_new_stop():
    s, ctx = _start()
    _prices(s, ctx, 170, 185, 200, 161)
    assert ctx.orders == [("BUY", "CE", 170)] and "re-entry at 160.00 (high 200.00)" in s.status(ctx)["note"]
    _prices(s, ctx, 160)
    assert ctx.orders[-1] == ("SELL", "CE", 160)
    leg = s.day["legs"]["CE"]
    assert leg["open"] and leg["reentries"] == 1 and leg["stop"] == pytest.approx(272.0)          # 160 + 70%
    assert s.leg_levels(ctx)[CE.label]["sl"] == 272.0                                       # what goes to Zerodha


def test_a_new_high_moves_the_re_entry_up():
    s, ctx = _start()
    _prices(s, ctx, 170, 200, 165, 220, 177)
    assert len(ctx.orders) == 1
    _prices(s, ctx, 176)
    assert ctx.orders[-1] == ("SELL", "CE", 176) and s.day["legs"]["CE"]["stop"] == pytest.approx(299.2)


def test_no_new_high_counts_from_the_stop():
    s, ctx = _start()
    _prices(s, ctx, 170, 150, 137)
    assert len(ctx.orders) == 1
    _prices(s, ctx, 136)
    assert ctx.orders[-1] == ("SELL", "CE", 136)


def test_each_stop_starts_a_new_high_and_the_count_holds():
    s, ctx = _start(reentries=2)
    _prices(s, ctx, 170, 220, 176, 300, 241)                    # second stop at 299.2, seen at 300: re-entry at 240
    assert [o[0] for o in ctx.orders] == ["BUY", "SELL", "BUY"]
    _prices(s, ctx, 240, 408, 100, 50)                                          # third stop: no re-entry left
    assert [o[0] for o in ctx.orders] == ["BUY", "SELL", "BUY", "SELL", "BUY"]


def test_zerodha_fill_restart_and_a_missing_price():
    s, ctx = _start()
    ctx.positions.pop(CE)
    s.on_stop_filled(ctx, CE, 65, 170.5)                                        # live: the SL order at Zerodha filled
    assert s.day["legs"]["CE"]["high"] == 170.5
    _prices(s, ctx, 200, float("nan"))
    again, _ = _start()
    again.set_state(json.loads(json.dumps(s.get_state())))                      # the engine restarts
    _prices(again, ctx, 161, 160)
    assert ctx.orders == [("SELL", "CE", 160)]


def test_a_leg_stopped_before_the_update_counts_from_its_stop():
    s, ctx = _start()
    ctx.positions.pop(CE)
    s.day["legs"]["CE"]["open"] = False                                         # saved by the old code: no "high"
    _prices(s, ctx, 150, 136)
    assert ctx.orders == [("SELL", "CE", 136)]


def test_not_after_the_last_entry_time_or_when_closed_in_kite():
    s, ctx = _start()
    _prices(s, ctx, 170, 200)
    ctx.now = datetime.combine(T0.date(), time(14, 0))
    _prices(s, ctx, 150)
    assert len(ctx.orders) == 1 and "re-entry" not in s.status(ctx)["note"]
    s, ctx = _start()
    ctx.positions.pop(CE)
    s.on_outside_close(ctx, CE, 65)
    _prices(s, ctx, 200, 100)
    assert not ctx.orders


def test_zero_keeps_the_first_sold_price():
    assert IntradayStrangle().p.reentry_drop_pct == 0                         # sessions without the setting: as before
    s, ctx = _start(reentry_drop_pct=0)
    _prices(s, ctx, 170, 200, 160, 101)
    assert len(ctx.orders) == 1
    _prices(s, ctx, 100)
    assert ctx.orders[-1] == ("SELL", "CE", 100)
