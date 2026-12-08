"""expiry_cheap_strangle: on expiry day at 14:45 sell the call and put priced just under Rs 20, 3x stop per leg."""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from algolab.models import Contract  # noqa: E402
from algolab.strategy import load_strategies  # noqa: E402

EXP = date(2026, 12, 8)          # a Tuesday expiry


class FakeCtx:
    def __init__(self, chain, spot=25000.0, now=datetime(2026, 12, 8, 14, 45)):
        self.chain, self.spot, self.now = chain, spot, now
        self.px, self.positions, self.fills, self.logs = {}, {}, [], []
        self.strike_step, self.net_realized, self.unrealized = 50, 0.0, 0.0
        self.model, self.refuse = set(), set()
        self.is_live_feed = True

    def expiries(self):
        return [EXP, EXP + timedelta(days=7)]

    def option(self, e, k, r):
        return Contract("NIFTY", e, int(k), r)

    def listed_strikes(self, e, r):
        return None

    def _last(self, c):
        return self.px.get(c, self.chain.get((c.strike, c.right), 0.0))

    def quotes(self, cs):
        return {c: SimpleNamespace(last=self._last(c), source="model" if (c.strike, c.right) in self.model else "market")
                for c in cs}

    def price(self, c):
        return self._last(c)

    def open_legs(self, legs):
        out = []
        for c, side, lots, reason, group in legs:
            if (c.strike, c.right) in self.refuse:
                out.append(None)
                continue
            self.positions[c] = SimpleNamespace(qty=-65 * lots, group=group)
            self.fills.append((side, c.strike, c.right, self._last(c), reason, self.now.time()))
            out.append(SimpleNamespace(price=self._last(c)))
        return out

    def close(self, c, reason=""):
        if self.positions.pop(c, None) is not None:
            self.fills.append(("BUY", c.strike, c.right, self._last(c), reason, self.now.time()))

    def log(self, m):
        self.logs.append(m)


CHAIN = {(25200, "CE"): 31.0, (25250, "CE"): 19.5, (25300, "CE"): 11.0, (25350, "CE"): 0.5,
         (24800, "PE"): 24.0, (24750, "PE"): 17.0, (24700, "PE"): 9.0}


def _strategy(**kw):
    return load_strategies()["expiry_cheap_strangle"](**kw)


def test_listed_with_its_settings():
    cls = load_strategies()["expiry_cheap_strangle"]
    assert {"lots", "entry_time", "max_premium", "stop_mult", "exit_time", "sides"} <= set(cls.PARAMS)
    assert cls.PARAMS["entry_time"].default == "14:45" and cls.PARAMS["max_premium"].default == 20.0
    assert cls.PARAMS["stop_mult"].default == 3.0 and not cls.live_ready


def test_does_nothing_before_entry_time_or_on_a_non_expiry_day():
    s = _strategy()
    ctx = FakeCtx(CHAIN, now=datetime(2026, 12, 8, 14, 44))
    s.on_bar(ctx)
    assert not ctx.fills
    ctx = FakeCtx(CHAIN, now=datetime(2026, 12, 7, 14, 45))       # Monday: not expiry
    s.on_bar(ctx)
    assert not ctx.fills


def test_sells_the_dearest_call_and_put_under_20():
    s, ctx = _strategy(), FakeCtx(CHAIN)
    s.on_bar(ctx)
    assert sorted((f[1], f[2], f[3]) for f in ctx.fills) == [(24750, "PE", 17.0), (25250, "CE", 19.5)]
    assert s.day["legs"]["CE"]["stop"] == 58.5 and s.day["legs"]["PE"]["stop"] == 51.0
    assert s.leg_levels(ctx)[ctx.option(EXP, 25250, "CE").label] == {"sl": 58.5}


def test_each_leg_stops_at_3x_and_the_other_is_kept_to_square_off():
    s, ctx = _strategy(), FakeCtx(CHAIN)
    s.on_bar(ctx)
    ce = ctx.option(EXP, 25250, "CE")
    ctx.now, ctx.px[ce] = datetime(2026, 12, 8, 14, 50), 58.0
    s.on_bar(ctx)
    assert ce in ctx.positions                                      # under 3x: still open
    ctx.now, ctx.px[ce] = datetime(2026, 12, 8, 14, 51), 58.5
    s.on_bar(ctx)
    assert ce not in ctx.positions and len(ctx.positions) == 1
    assert ctx.fills[-1][4].startswith("Leg stop CE")
    ctx.now = datetime(2026, 12, 8, 15, 25)
    s.on_bar(ctx)
    assert not ctx.positions and s.day["closed"] and ctx.fills[-1][4] == "Square-off"
    ctx.now = datetime(2026, 12, 8, 15, 26)
    n = len(ctx.fills)
    s.on_bar(ctx)
    assert len(ctx.fills) == n                                      # one cycle a day


def test_settings_change_premium_stop_and_sides():
    s, ctx = _strategy(max_premium=12, stop_mult=2, sides="PE"), FakeCtx(CHAIN)
    s.on_bar(ctx)
    assert [(f[1], f[2]) for f in ctx.fills] == [(24700, "PE")]
    assert s.day["legs"]["PE"]["stop"] == 18.0


def test_state_survives_a_restart_and_late_start_enters_until_last_entry_time():
    s, ctx = _strategy(), FakeCtx(CHAIN, now=datetime(2026, 12, 8, 14, 58))
    s.on_bar(ctx)
    assert len(ctx.fills) == 2
    t = _strategy()
    t.set_state(s.get_state())
    t.on_bar(ctx)
    assert len(ctx.fills) == 2
    late = FakeCtx(CHAIN, now=datetime(2026, 12, 8, 15, 1))
    _strategy().on_bar(late)
    assert not late.fills


def test_no_option_in_range_means_no_trade_and_it_keeps_trying_until_last_entry():
    s, ctx = _strategy(max_premium=0.6, min_premium=0.55), FakeCtx(CHAIN)
    s.on_bar(ctx)
    assert not ctx.fills and s.day is None and len(ctx.logs) == 2
    ctx.now = datetime(2026, 12, 8, 14, 46)
    s.on_bar(ctx)
    assert len(ctx.logs) == 2                                       # said once a side


def test_model_prices_are_never_picked_and_a_missing_side_is_sold_later():
    s, ctx = _strategy(), FakeCtx(CHAIN)
    ctx.model = {(24800, "PE"), (24750, "PE"), (24700, "PE")}       # the PE request failed: model prices
    s.on_bar(ctx)
    assert [(f[1], f[2]) for f in ctx.fills] == [(25250, "CE")]
    ctx.model, ctx.now = set(), datetime(2026, 12, 8, 14, 46)
    s.on_bar(ctx)
    assert [(f[1], f[2]) for f in ctx.fills] == [(25250, "CE"), (24750, "PE")]
    assert s.day["group"].startswith("001") and set(s.day["legs"]) == {"CE", "PE"}


def test_a_leg_not_filled_is_not_recorded_as_sold():
    s, ctx = _strategy(), FakeCtx(CHAIN)
    ctx.refuse = {(24750, "PE")}
    s.on_bar(ctx)
    assert set(s.day["legs"]) == {"CE"} and any("not filled" in m for m in ctx.logs)


def test_a_leg_closed_by_the_session_is_marked_out_and_framework_stops_send_no_sl():
    s, ctx = _strategy(), FakeCtx(CHAIN)
    s.on_bar(ctx)
    ctx.positions.pop(ctx.option(EXP, 24750, "PE"))
    ctx.now = datetime(2026, 12, 8, 14, 50)
    s.on_bar(ctx)
    assert not s.day["legs"]["PE"]["open"] and s.day["legs"]["CE"]["open"]
    off = _strategy(stop_mult=1e6)
    off.set_state(s.get_state())
    assert off.leg_levels(ctx) == {}


def test_fresh_cycle_after_stop_allows_a_new_entry():
    s, ctx = _strategy(), FakeCtx(CHAIN)
    s.on_bar(ctx)
    ctx.positions.clear()
    assert s.fresh_cycle("2026-12-08")
    ctx.now = datetime(2026, 12, 8, 14, 55)
    s.on_bar(ctx)
    assert len(ctx.positions) == 2 and s.day["group"].startswith("002")
