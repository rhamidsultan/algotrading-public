"""28 Dec 2026 (Hamid): intraday_strangle's leg SL counted from the lowest price since the entry or re-entry
(trail_from_low): it moves down with each new low, never up. Its order at Zerodha follows in Rs 5 steps."""
import json

import pytest

from algolab.strategies.intraday_strangle import IntradayStrangle
from test_reentry_from_high import CE, PE, _prices, _start


def _on(**kw):
    return _start(**{"trail_from_low": True, **kw})


def test_the_stop_follows_the_low_down_and_never_up():
    s, ctx = _on()
    leg = s.day["legs"]["CE"]
    _prices(s, ctx, 120)
    assert leg["stop"] == pytest.approx(170)                                  # no lower price yet: from the entry
    _prices(s, ctx, 80)
    assert leg["stop"] == pytest.approx(136)
    _prices(s, ctx, 110, 90)
    assert leg["stop"] == pytest.approx(136) and not ctx.orders
    _prices(s, ctx, 50, 84.9)
    assert leg["stop"] == pytest.approx(85) and not ctx.orders
    assert "stop 85.00 (low 50.00)" in s.status(ctx)["note"]
    _prices(s, ctx, 85)
    assert ctx.orders == [("BUY", "CE", 85)]
    _prices(s, ctx, 90, 73)
    assert len(ctx.orders) == 1
    _prices(s, ctx, 72)                                                       # re-entry 20% below the high of 90
    assert ctx.orders[-1] == ("SELL", "CE", 72)


def test_after_a_re_entry_it_counts_from_the_re_entry():
    s, ctx = _on()
    _prices(s, ctx, 60, 102, 200, 160)                                        # low 60: SL 102; high 200: re-entry 160
    leg = s.day["legs"]["CE"]
    assert leg["open"] and leg["stop"] == pytest.approx(272) and leg["low"] == 160       # the old low is forgotten
    assert s.leg_levels(ctx)[CE.label] == {"sl": 272.0, "sl_order": 272.0}
    _prices(s, ctx, 150)
    assert leg["stop"] == pytest.approx(255)


def test_a_missing_or_zero_price_never_moves_the_stop():
    s, ctx = _on()
    _prices(s, ctx, float("nan"), 0.0, 100)
    assert s.day["legs"]["CE"]["stop"] == pytest.approx(170) and not ctx.orders


def test_with_trail_to_cost_the_nearer_stop_holds():
    s, ctx = _on(trail_to_cost=True)
    pe = s.day["legs"]["PE"]
    _prices(s, ctx, 90, c=PE)                                                 # PE SL 153
    _prices(s, ctx, 170)                                                      # CE out: PE to its sold price
    assert pe["stop"] == 100 and pe["order"] == 100
    _prices(s, ctx, 50, c=PE)
    assert pe["stop"] == pytest.approx(85)
    s, ctx = _on(trail_to_cost=True)
    _prices(s, ctx, 50, c=PE)                                                 # PE SL 85, already below its cost
    _prices(s, ctx, 170)
    assert s.day["legs"]["PE"]["stop"] == pytest.approx(85)


def test_the_order_at_zerodha_moves_every_5_rupees_only():
    from algolab.live import LiveBroker
    s, ctx = _on()
    sent = [s.leg_levels(ctx)[CE.label]["sl_order"]]
    px = 100.0
    while px > 40:
        px = round(px - 0.05, 2)
        _prices(s, ctx, px)
        lv = s.leg_levels(ctx)[CE.label]
        assert lv["sl"] == pytest.approx(px * 1.7, abs=0.01) and lv["sl"] <= lv["sl_order"] < lv["sl"] + 5.02
        if lv["sl_order"] != sent[-1]:
            assert sent[-1] - lv["sl_order"] >= 4.98
            sent.append(lv["sl_order"])
    assert 10 < len(sent) - 1 <= LiveBroker.FOLLOW_MAX                         # 100 -> 40 fits in one order's changes


def test_the_session_sends_the_step_and_logs_once_per_step():
    from algolab.paper import Session
    sent, logs = [], []
    broker = type("B", (), {"positions": {CE: type("P", (), {"qty": -65})()},
                            "set_leg_sl": lambda self, c, lv, now: sent.append(lv)})()
    strat = type("St", (), {"zerodha_sls": lambda self, ctx: {}})()
    fake = type("S", (), {"broker": broker, "strategy": strat, "_log": lambda self, m: logs.append(m)})()
    ctx = type("X", (), {"now": None})()
    for sl, order in ((170, 170), (169, 170), (165, 170), (161, 161), (160, 161)):
        lv = {CE.label: {"sl": float(sl), "sl_order": float(order)}}
        Session._send_sls(fake, ctx, lv)
        Session._log_levels(fake, lv)
        assert lv[CE.label]["sl"] == sl                                       # the card still shows the exact SL
    assert sent == [170, 170, 170, 161, 161]
    assert len(logs) == 2 and "SL moved 170.00 -> 161.00" in logs[1]


def test_kept_over_a_restart_and_switched_on_during_the_day():
    s, ctx = _on(trail_from_low=False)
    _prices(s, ctx, 80, 95)
    assert s.day["legs"]["CE"]["stop"] == 170 and "sl_order" not in s.leg_levels(ctx)[CE.label]     # off: as before
    again, _ = _on()
    again.set_state(json.loads(json.dumps(s.get_state())))
    _prices(again, ctx, 95)
    assert again.day["legs"]["CE"]["stop"] == pytest.approx(136)               # the low was kept all along


def test_no_instant_re_entry_when_stopped_below_the_first_price():
    s, ctx = _on(reentry_drop_pct=0)
    _prices(s, ctx, 50, 85, 84, 70)                                           # out at 85: not sold again at once
    assert ctx.orders == [("BUY", "CE", 85)]
    _prices(s, ctx, 110, 100)                                                 # above its first price, then back at it
    assert ctx.orders[-1] == ("SELL", "CE", 100)


@pytest.mark.parametrize("step, changes", [(5, [170, 164.9, 159.8]), (10, [170, 159.8])])
def test_the_rupee_step_is_a_setting(step, changes):
    s, ctx = _on(sl_order_step=step)
    seen = [170]
    for px in (99, 98, 97, 96, 95, 94):                                       # SL 168.3 ... 159.8, 1.70 at a time
        _prices(s, ctx, px)
        o = s.leg_levels(ctx)[CE.label]["sl_order"]
        if o != seen[-1]:
            seen.append(o)
    assert seen == pytest.approx(changes)


def test_off_by_default():
    assert IntradayStrangle().p.trail_from_low is False
