"""1 Jan 2027: the live straddle closed on a Rs 1,500 target it never had. One odd put trade at 72.10 (bid / ask 73.80 /
73.95) lifted the P&L at last prices over the target for a second; the day booked Rs 1,236. Targets now count what closing
would leave (ask to buy back, exit charges), held for 2 seconds, and live both legs are bought back at the same time."""
from datetime import date, datetime, timedelta

import pytest

from algolab.engine import Context
from algolab.models import Contract, Quote
from algolab.risk import RiskManager
from algolab.strategies._common import close_shorts_first
from algolab.strategies.intraday_strangle import IntradayStrangle
from test_platform import NOW, FakeOrders, _live_broker, _two_legs, CFG

EXP = date(2027, 1, 5)
CE, PE = Contract("NIFTY", EXP, 25200, "CE"), Contract("NIFTY", EXP, 25200, "PE")
T0 = datetime(2027, 1, 1, 14, 11, 31)


class Feed:
    spot, vix, strike_step, underlying, live_prices, second_steps = 25263.0, 13.4, 50, "NIFTY", True, True

    def __init__(self):
        self.now, self.q = T0, {}

    def set(self, ce, pe, source="market"):
        self.q = {CE: Quote(*ce, source=source), PE: Quote(*pe, source=source)}

    def quote(self, c):
        return self.q[c]

    def lot_size_for(self, e):
        return 65


@pytest.fixture
def day():
    from algolab.engine import make_broker
    f, b = Feed(), make_broker(CFG)
    f.set((143.95, 143.95, 144.0), (102.85, 102.85, 102.9))
    s = IntradayStrangle(leg_stop_pct=70, day_target=1500, trail_to_cost=False)
    s.regime.observe = lambda ctx: None
    ctx = Context(f, b, [], s)
    for c in (CE, PE):
        b.execute(f.now, c, "SELL", 65, f.quote(c), "Entry", "g")
    leg = lambda px: {"strike": 25200, "first": px, "sold": px, "low": px, "stop": px * 1.7, "open": True, "reentries": 0}  # noqa: E731
    s.day = {"date": "2027-01-01", "expiry": EXP.isoformat(), "group": "g", "start_realized": 0.0,
             "legs": {"CE": leg(143.95), "PE": leg(102.85)}}

    def step(ce, pe, seconds=1, **k):
        f.now += timedelta(seconds=seconds)
        f.set(ce, pe, **k)
        s.on_bar(ctx)
        return bool(b.positions)
    return step, ctx, s


GOOD = ((140.0, 140.0, 140.1), (79.0, 79.0, 79.1))       # (246.80 - 219.20) x 65, less charges: about 1,660


def test_the_odd_trade_of_1_jan_no_longer_closes(day):
    step, ctx, s = day
    assert step((150.0, 149.8, 150.15), (74.05, 73.8, 73.95))
    assert step((150.0, 149.8, 150.15), (72.10, 73.8, 73.95))                # the odd trade: 1,527 at last prices
    assert ctx.net_realized + ctx.unrealized > 1500
    assert s._at_exit(ctx) == pytest.approx(1343.7, abs=1)                   # what closing would have left
    assert step((152.2, 152.3, 152.55), (72.3, 72.05, 72.2))
    assert "if closed now Rs" in s.status(ctx)["note"]


def test_a_real_target_closes_after_2_seconds_and_books_it(day):
    step, ctx, s = day
    assert step(*GOOD) and step(*GOOD) and not step(*GOOD)
    assert s.day["closed"] and ctx.net_realized >= 1500


def test_a_target_lost_in_between_starts_again(day):
    step, ctx, s = day
    step(*GOOD), step(*GOOD)
    assert step((150.0, 150.0, 150.1), (80.0, 80.0, 80.1))
    assert step(*GOOD) and step(*GOOD) and not step(*GOOD)


def test_a_model_price_never_counts(day):
    step, ctx, s = day
    for _ in range(4):
        assert step(*GOOD, source="model")


def test_minute_bars_close_at_once(day):
    step, ctx, s = day
    ctx.feed.second_steps = False
    assert not step(*GOOD)


@pytest.mark.parametrize("key", ["day_profit", "cycle_target"])
def test_targets_of_orders_and_stops_work_the_same(day, key):
    step, ctx, s = day
    s.p.day_target = 0
    m = RiskManager({"stops": "both", key: 1500})
    m.day, m.day_start = "2027-01-01", ctx.broker.capital
    held = []
    for ce, pe in [((150.0, 149.8, 150.15), (72.10, 73.8, 73.95))] * 4 + [GOOD] * 3:
        ctx.feed.now += timedelta(seconds=1)
        ctx.feed.set(ce, pe)
        m.check(ctx)
        held.append(bool(ctx.broker.positions))
    assert held == [True] * 6 + [False] and ctx.net_realized >= 1500


def test_the_day_loss_is_still_at_last_prices_and_at_once(day):
    step, ctx, s = day
    s.p.day_stop = 1000
    assert not step((170.0, 169.0, 170.5), (100.0, 99.0, 100.5))


class _Both(FakeOrders):
    """A buy-back fills only once the other leg's order is there too."""
    together = False

    def order_history(self, oid):
        o = self.orders[oid]
        if self.together and o["type"] == "LIMIT" and o["side"] == "BUY" and o["status"] == "OPEN" \
                and sum(x["type"] == "LIMIT" and x["side"] == "BUY" for x in self.orders.values()) >= 2:
            o.update(status="COMPLETE", filled_quantity=o["qty"], average_price=o["price"])
        return super().order_history(oid)


def _live(k):
    b, e = _live_broker(k)
    b.execute_many(NOW, _two_legs(e))
    f = Feed()
    f.now = NOW
    f.quote = lambda c: Quote(20.0, bid=19.9, ask=20.1, source="market")
    return b, Context(f, b, [], None)


def test_live_both_legs_are_bought_back_together_with_their_stops_cancelled():
    import time as _t
    k = _Both(date(2026, 10, 13))
    b, ctx = _live(k)
    k.mode, k.together = "never", True
    b.sleep = lambda s: _t.sleep(0.01)
    close_shorts_first(ctx, "Day target")
    assert not b.positions and [o["side"] for o in k.sent()].count("BUY") == 2
    assert all(o["status"] == "CANCELLED" for o in k.sent("SL"))
    assert sum("Day target" in m for m in ctx.logs) == 2


def test_live_a_leg_that_cannot_be_closed_keeps_its_stop_and_the_other_is_booked():
    from algolab.live import Halt

    class PeRefused(FakeOrders):
        def place_order(self, *a, **kw):
            oid = super().place_order(*a, **kw)
            o = self.orders[oid]
            if o["sym"].endswith("PE") and o["type"] == "LIMIT" and o["side"] == "BUY":
                o.update(status="REJECTED", filled_quantity=0, average_price=0, status_message="test")
            return oid
    k = PeRefused(date(2026, 10, 13))
    b, ctx = _live(k)
    with pytest.raises(Halt):
        close_shorts_first(ctx, "Day target")
    assert [c.right for c in b.positions] == ["PE"]
    assert [o["sym"][-2:] for o in k.sent("SL") if o["status"] == "TRIGGER PENDING"] == ["PE"]
