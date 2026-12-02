"""30 Nov 2026: SL orders at Zerodha for the other live strategies.
- Bought legs (straddle_trend_switch's trend legs): a SL SELL at the trailing stop, moved as it trails; the engine
  never sells such a leg while that order may still sell it too (no accidental short).
- Spreads with a whole-position stop (iron fly, event iron fly, put credit spread, double calendar): each sold leg gets
  an ESTIMATED SL order; when one fills, the rest is closed. Live only: backtests never read these levels."""
from datetime import date, datetime

import pytest

from algolab.live import CancelFailed
from algolab.models import Contract, Quote
from test_platform import NOW, FakeOrders, _live_broker


def _long(**kw):
    k = FakeOrders(date(2026, 10, 13))
    k.modify_order = lambda variety, order_id, price=None, trigger_price=None, **x: k.orders[order_id].update(
        price=price, trigger=trigger_price, modified=k.orders[order_id].get("modified", 0) + 1)
    b, e = _live_broker(k, **kw)
    b.FOLLOW_EVERY = 0
    alerts, logs = [], []
    b.notify, b.log = (lambda subj, body: alerts.append((subj, body))), logs.append
    bid = {"px": 120.0}
    b._touch = lambda sym, side: (bid["px"], 1.0)
    c = Contract("NIFTY", e, 24300, "CE")
    b.execute(NOW, c, "BUY", 65, Quote(100.0, bid=99.9, ask=100.1, source="market"), "Trend entry", "T1")
    return k, b, c, alerts, logs, bid


def test_a_bought_leg_gets_a_sl_sell_at_zerodha_moved_as_it_trails():
    k, b, c, alerts, logs, bid = _long()
    assert not k.sent("SL")                                       # no protective stop for a bought leg
    b.set_leg_sl(c, 96.04, NOW)                                   # trailing stop (peak 120 less 20 %)
    sl = k.sent("SL")[0]
    assert (sl["side"], sl["qty"], sl["trigger"], sl["tag"][:13]) == ("SELL", 65, 96.0, "algolab-stopL")
    assert sl["price"] == pytest.approx(86.4) and alerts[-1][0] == "Algo Lab: SL placed at Zerodha"
    b.set_leg_sl(c, 104.0, NOW)                                   # the peak rose: moved up
    assert sl["trigger"] == 104.0 and alerts[-1][0] == "Algo Lab: SL moved at Zerodha" and len(k.sent("SL")) == 1
    b.set_leg_sl(c, 125.0, NOW)                                   # above the price now: not sent
    assert sl["trigger"] == 104.0 and any("at or above the price now" in m for m in logs)
    from test_platform import _live_broker as mk
    b2, _ = mk(k)
    b2.load_dict(b.to_dict())
    assert b2.long_stop[c.label]["oid"] == sl["order_id"] and b2.long_stop[c.label]["trig"] == 104.0


def test_an_add_places_it_again_for_the_new_size():
    k, b, c, alerts, logs, bid = _long()
    b.set_leg_sl(c, 96.0, NOW)
    b.execute(NOW, c, "BUY", 65, Quote(110.0, bid=109.9, ask=110.1, source="market"), "Trend add", "T1")
    assert k.sent("SL")[0]["status"] == "TRIGGER PENDING"         # the smaller stop is safe meanwhile
    b.set_leg_sl(c, 96.0, NOW)
    old, new = k.sent("SL")
    assert old["status"] == "CANCELLED" and new["qty"] == 130 and new["status"] == "TRIGGER PENDING"


def test_the_engine_selling_the_leg_takes_its_sl_off_first():
    k, b, c, alerts, logs, bid = _long()
    b.set_leg_sl(c, 96.0, NOW)
    b.execute(NOW, c, "SELL", 65, Quote(97.0, bid=96.9, ask=97.1, source="market"), "Trend trailing stop", "T1")
    assert k.sent("SL")[0]["status"] == "CANCELLED" and not b.positions and not b.long_stop
    assert [o["side"] for o in k.sent()] == ["BUY", "SELL"]


def test_if_its_sl_already_sold_it_the_engine_sends_no_second_sell():
    k, b, c, alerts, logs, bid = _long()
    b.set_leg_sl(c, 96.0, NOW)
    k.sent("SL")[0].update(status="COMPLETE", filled_quantity=65, average_price=95.5)
    f = b.execute(NOW, c, "SELL", 65, Quote(95.0, bid=94.9, ask=95.1, source="market"), "Trend trailing stop", "T1")
    assert f.reason == "Leg SL at Zerodha 96.00" and f.price == 95.5 and not b.positions
    assert [o["side"] for o in k.sent()] == ["BUY"]               # never a second sell
    assert b.stop_exits == [(c, 65, 95.5)] and alerts[-1][0] == "Algo Lab: SL hit at Zerodha"


def test_a_sl_that_cannot_be_confirmed_gone_blocks_the_sell():
    k, b, c, alerts, logs, bid = _long()
    b.set_leg_sl(c, 96.0, NOW)
    k.cancel_order = lambda variety, order_id, **x: None          # Zerodha never confirms the cancel
    with pytest.raises(CancelFailed, match="NOT sold"):
        b.execute(NOW, c, "SELL", 65, Quote(97.0, bid=96.9, ask=97.1, source="market"), "Exit", "T1")
    assert [o["side"] for o in k.sent()] == ["BUY"] and b.positions[c].qty == 65


def test_checks_book_a_filled_sl_and_forget_a_cancelled_one():
    k, b, c, alerts, logs, bid = _long()
    b.set_leg_sl(c, 96.0, NOW)
    k.sent("SL")[0]["status"] = "CANCELLED"                       # e.g. the day ended
    b.check_protective_stops(NOW)
    assert not b.long_stop and b.positions[c].qty == 65
    b.set_leg_sl(c, 96.0, NOW)                                    # placed again
    k.sent("SL")[1].update(status="COMPLETE", filled_quantity=65, average_price=95.8)
    b.check_protective_stops(NOW)                                 # no halt
    assert not b.positions and b.fills[-1].reason == "Leg SL at Zerodha 96.00" and b.stop_exits[-1][2] == 95.8


def test_a_sl_left_for_no_leg_is_cancelled():
    k, b, c, alerts, logs, bid = _long()
    b.set_leg_sl(c, 96.0, NOW)
    b.positions.pop(c)                                            # e.g. booked as closed elsewhere
    b.check_protective_stops(NOW)
    assert k.sent("SL")[0]["status"] == "CANCELLED" and not b.long_stop


def test_a_lost_answer_is_looked_up_before_any_sell():
    k, b, c, alerts, logs, bid = _long()
    real = k.place_order

    def lost(**kw):
        real(**kw)
        raise TimeoutError("read timed out")
    k.place_order = lambda **kw: lost(**kw) if kw.get("order_type") == "SL" else real(**kw)
    b._answered_no = lambda e: False
    b.set_leg_sl(c, 96.0, NOW)
    assert c.label in b.long_pending and not b.long_stop
    k.place_order = real
    b.execute(NOW, c, "SELL", 65, Quote(97.0, bid=96.9, ask=97.1, source="market"), "Exit", "T1")
    assert k.sent("SL")[0]["status"] == "CANCELLED" and not b.long_pending and not b.positions


# ---- spreads: estimated SL for each sold leg -----------------------------------------------------------------
class _Ctx:
    def __init__(self, positions, prices):
        self.positions, self._px, self.logs = positions, prices, []

    def price(self, c):
        return self._px[c]

    def log(self, m):
        self.logs.append(m)


def test_the_estimate_is_where_the_position_reaches_its_stop_if_the_rest_stays():
    from algolab.strategies._common import estimated_leg_sls
    P = lambda q: type("P", (), {"qty": q})()  # noqa: E731
    ce, pe = Contract("NIFTY", date(2026, 10, 13), 24300, "CE"), Contract("NIFTY", date(2026, 10, 13), 24300, "PE")
    wing = Contract("NIFTY", date(2026, 10, 13), 24600, "CE")
    ctx = _Ctx({ce: P(-65), pe: P(-65), wing: P(65)}, {ce: 100.0, pe: 90.0, wing: 20.0})
    memo = {}
    out = estimated_leg_sls(ctx, {"pnl": -1000.0, "stop": -6200.0}, memo)
    assert out == {ce.label: 180.0, pe.label: 170.0}             # 5,200 of room / 65 = 80 points each
    ctx._px[ce] = 101.0                                           # a small move: kept (fewer changes at Zerodha)
    assert estimated_leg_sls(ctx, {"pnl": -1065.0, "stop": -6200.0}, memo)[ce.label] == 180.0
    ctx._px[ce] = 140.0                                           # a big one: moved
    assert estimated_leg_sls(ctx, {"pnl": -3600.0, "stop": -6200.0}, memo)[ce.label] == 180.0
    assert estimated_leg_sls(ctx, {"pnl": -1000.0, "stop": -6200.0}, memo)[ce.label] == 220.0
    assert estimated_leg_sls(ctx, {"pnl": -1000.0, "stop": None}, memo) == {} and memo == {}


def test_a_spread_closes_the_rest_when_a_sold_legs_sl_fills_at_zerodha():
    from algolab.strategies.iron_fly import IronFly
    s = IronFly()
    s.cycle = {"group": "C001", "expiry": "2026-10-13", "start_realized": 0.0, "credit": 5000.0}
    closed, finished = [], []
    s._finish = lambda ctx, reason: finished.append(reason)
    import algolab.strategies._common as cm
    real = cm.close_shorts_first
    cm.close_shorts_first = lambda ctx, reason: closed.append(reason)
    try:
        ce = Contract("NIFTY", date(2026, 10, 13), 24300, "CE")
        ctx = _Ctx({}, {})
        s.on_stop_filled(ctx, ce, 65, 181.0)
        assert s._zerodha_stop_due(ctx) and closed == finished and "SL at Zerodha" in closed[0]
        assert not s._zerodha_stop_due(ctx)                       # once
    finally:
        cm.close_shorts_first = real


def test_spreads_give_estimates_only_live_and_only_with_their_stop_on():
    from algolab.strategies.double_calendar import DoubleCalendar
    from algolab.strategies.event_iron_fly import EventIronFly
    from algolab.strategies.iron_fly import IronFly
    from algolab.strategies.put_credit_spread import PutCreditSpread
    for cls in (IronFly, EventIronFly, PutCreditSpread, DoubleCalendar):
        s = cls()
        assert s.leg_levels(None) == {}                           # backtests read leg_levels: nothing changes there
        assert s.zerodha_sls(None) == {}                          # no cycle: nothing
        s.cycle = {"start_realized": 0.0}
        s.status = lambda ctx: {"pnl": -100.0, "stop": -5000.0}
        P = lambda q: type("P", (), {"qty": q})()  # noqa: E731
        ce = Contract("NIFTY", date(2026, 10, 13), 24300, "CE")
        assert s.zerodha_sls(_Ctx({ce: P(-65)}, {ce: 50.0})) == {ce.label: round(50 + 4900 / 65, 2)}
        s.p.stop_pct = 0                                          # stop off (e.g. Orders & stops: framework)
        assert s.zerodha_sls(_Ctx({ce: P(-65)}, {ce: 50.0})) == {}


def test_the_trend_legs_trailing_stop_goes_to_zerodha():
    from algolab.strategies.straddle_trend_switch import StraddleTrendSwitch
    s = StraddleTrendSwitch(trend_trail_pct=20)
    c = Contract("NIFTY", date(2026, 10, 13), 24300, "PE")
    n = Contract("NIFTY", date(2026, 10, 13), 24300, "CE")
    P = lambda q: type("P", (), {"qty": q})()  # noqa: E731
    s.legs = {"t": {"c": c, "kind": "trend", "peak": 150.0, "ref": 140.0, "pair": "T1"},
              "n": {"c": n, "kind": "neutral", "peak": 0, "ref": 90.0, "pair": "N1"}}
    s.trend_on, s.want = True, False
    ctx = _Ctx({c: P(65), n: P(65)}, {})
    assert s.zerodha_sls(ctx) == {c.label: 120.0}                 # trend legs only
    ctx.positions.pop(c)                                          # its SL sold it at Zerodha
    s.on_stop_filled(ctx, c, 65, 119.5)
    assert "t" not in s.legs and s.trend_on is False and s.want is True
    assert s.leg_levels(ctx) == {}                                # backtests unchanged


def _long_nextday():
    from datetime import timedelta
    from test_live_next_day import NextDay
    k = NextDay(NOW.date() + timedelta(days=7))
    b, e = _live_broker(k)
    b.FOLLOW_EVERY = 0
    told = []
    b.notify = lambda subj, body: told.append(subj)
    b._touch = lambda sym, side: (120.0, 1.0)
    c = Contract("NIFTY", e, 24300, "CE")
    b.execute(NOW, c, "BUY", 65, Quote(100.0, bid=99.9, ask=100.1, source="market"), "Trend entry", "T1")
    b.set_leg_sl(c, 96.0, NOW)
    return k, b, c, told


def test_a_bought_leg_sold_by_hand_in_kite_has_its_sl_taken_off():
    k, b, c, told = _long_nextday()
    stop = k.sent("SL")[0]
    k.place_order(variety="regular", exchange="NFO", tradingsymbol="NIFTY26O1324300CE", transaction_type="SELL",
                  quantity=65, product="NRML", order_type="LIMIT", price=111.0)
    b.check_positions(NOW)
    assert not b.positions and b.trades[-1].reason == "Closed in Kite" and b.trades[-1].exit_price == 111.0
    assert stop["status"] == "CANCELLED" and not b.long_stop and not b.stop_exits


def test_a_bought_leg_sold_by_its_sl_between_checks_is_its_stop_exit():
    k, b, c, told = _long_nextday()
    k.sent("SL")[0].update(status="COMPLETE", filled_quantity=65, average_price=95.7)
    b.check_positions(NOW)                                        # Zerodha holds none: its SL sold it
    assert not b.positions and b.trades[-1].reason == "Leg SL at Zerodha 96.00" and b.trades[-1].exit_price == 95.7
    assert b.stop_exits == [(c, 65, 95.7)] and b.outside == [] and "Algo Lab: SL hit at Zerodha" in told
