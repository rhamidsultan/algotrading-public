"""Live, settings sl_orders (default on): each sold leg's SL is its stop order at Zerodha, moved when the SL moves,
and that order's fill is the leg's stop exit (not a halt). Each placement, move and fill is notified."""
from datetime import date, datetime

import pytest

from algolab.models import Contract, Quote
from test_platform import NOW, FakeOrders, _live_broker


def _setup(**kw):
    k = FakeOrders(date(2026, 10, 13))
    k.modify_order = lambda variety, order_id, price=None, trigger_price=None, **x: k.orders[order_id].update(
        price=price, trigger=trigger_price, modified=k.orders[order_id].get("modified", 0) + 1)
    b, e = _live_broker(k, **kw)
    b.FOLLOW_EVERY = 0
    alerts, logs = [], []
    b.notify, b.log = (lambda subj, body: alerts.append((subj, body))), logs.append
    b._fresh_price = lambda sym, side: 25.0          # the leg's price now
    c = Contract("NIFTY", e, 24300, "CE")
    b.execute(NOW, c, "SELL", 65, Quote(20.0, bid=20.0, ask=20.1, source="market"), "Entry", "g1")
    return k, b, c, alerts, logs


def test_the_stop_order_holds_the_legs_sl_and_moves_with_it():
    k, b, c, alerts, logs = _setup()
    sl = k.sent("SL")[0]
    assert sl["trigger"] == pytest.approx(60.0)                  # placed at 3x first (protective)
    b.set_leg_sl(c, 34.0, NOW)                                   # the strategy's SL (70% above 20)
    assert sl["trigger"] == pytest.approx(34.0) and sl["price"] == pytest.approx(37.4)
    assert b.sl_level[c.label] == pytest.approx(34.0) and b.protect_level[c.label] == pytest.approx(34.0)
    assert alerts[-1][0] == "Algo Lab: SL placed at Zerodha" and "trigger 34.00" in alerts[-1][1]
    b.set_leg_sl(c, 34.0, NOW)                                   # unchanged: not sent again
    assert sl["modified"] == 1
    b.set_leg_sl(c, 30.0, NOW)                                   # moved down (a trail)
    assert sl["trigger"] == pytest.approx(30.0) and alerts[-1][0] == "Algo Lab: SL moved at Zerodha"
    assert "34.00 -> 30.00" in alerts[-1][1]
    b.set_leg_sl(c, 40.0, NOW)                                   # and up, if the strategy moves it up
    assert sl["trigger"] == pytest.approx(40.0)
    b.set_leg_sl(c, 24.0, NOW)                                   # at or below the price now (25): not moved
    assert sl["trigger"] == pytest.approx(40.0) and any("at or below the price now" in m for m in logs)
    # the state keeps which leg's order holds its SL
    from test_platform import _live_broker as mk
    b2, _ = mk(k)
    b2.load_dict(b.to_dict())
    assert b2.sl_level == {c.label: 40.0}


def test_the_sl_filling_at_zerodha_is_the_legs_stop_exit_not_a_halt():
    k, b, c, alerts, logs = _setup()
    b.set_leg_sl(c, 34.0, NOW)
    k.sent("SL")[0].update(status="COMPLETE", filled_quantity=65, average_price=34.6)
    b.check_protective_stops(NOW)                                # no Halt
    assert not b.positions and b.trades[-1].exit_price == 34.6
    assert b.fills[-1].reason == "Leg SL at Zerodha 34.00"
    assert b.stop_exits == [(c, 65, 34.6)] and not b.sl_level and c.label not in b.protect
    assert alerts[-1][0] == "Algo Lab: SL hit at Zerodha" and "bought at 34.60" in alerts[-1][1]


def test_a_protective_stop_that_never_held_an_sl_still_halts():
    from algolab.live import Halt
    k, b, c, alerts, logs = _setup()
    k.sent("SL")[0].update(status="COMPLETE", filled_quantity=65, average_price=61.0)
    with pytest.raises(Halt, match="Protective stop filled"):
        b.check_protective_stops(NOW)
    assert b.fills[-1].reason == "Protective stop at Zerodha" and not b.stop_exits


def test_the_engine_closing_a_leg_whose_sl_already_filled_books_the_sl_once():
    k, b, c, alerts, logs = _setup()
    b.set_leg_sl(c, 34.0, NOW)
    k.sent("SL")[0].update(status="COMPLETE", filled_quantity=65, average_price=34.5)
    f = b.execute(NOW, c, "BUY", 65, Quote(35.0, bid=34.9, ask=35.1, source="market"), "Leg stop CE", "g1")
    assert f.reason == "Leg SL at Zerodha 34.00" and not b.positions
    assert [o for o in k.sent() if o["side"] == "BUY"] == []      # no second buy sent


def test_sl_orders_off_keeps_the_protective_stop():
    k, b, c, alerts, logs = _setup(sl_orders=False)
    b.set_leg_sl(c, 34.0, NOW)
    assert k.sent("SL")[0]["trigger"] == pytest.approx(60.0) and not b.sl_level


def test_shadow_moves_the_sl_without_sending():
    k = FakeOrders(date(2026, 10, 13))
    b, e = _live_broker(k, mode="shadow")
    b.FOLLOW_EVERY = 0
    c = Contract("NIFTY", e, 24300, "CE")
    b.execute(NOW, c, "SELL", 65, Quote(20.0, bid=20.0, ask=20.1, source="market"), "Entry", "g1")
    b.protect[c.label], b.protect_level[c.label] = "shadow", 60.0
    b.set_leg_sl(c, 34.0, NOW)
    assert b.protect_level[c.label] == 34.0 and not k.orders


def test_the_strangle_treats_its_sl_filling_at_zerodha_as_its_own_stop():
    from algolab.strategies.intraday_strangle import IntradayStrangle
    s = IntradayStrangle(trail_to_cost=True)
    c = Contract("NIFTY", date(2026, 10, 13), 24300, "CE")
    s.day = {"date": "2026-10-07", "expiry": "2026-10-13", "legs": {
        "CE": {"strike": 24300, "open": True, "sold": 20.0, "stop": 34.0, "first": 20.0, "reentries": 0},
        "PE": {"strike": 24300, "open": True, "sold": 22.0, "stop": 37.4, "first": 22.0, "reentries": 0}}}
    logs = []
    ctx = type("C", (), {"positions": {}, "log": lambda self, m: logs.append(m)})()
    s.on_stop_filled(ctx, c, 65, 34.6)
    assert s.day["legs"]["CE"]["open"] is False and s.day["legs"]["CE"]["reentries"] == 0      # may re-enter
    assert s.day["legs"]["PE"]["stop"] == 22.0                                                # moved to cost
    s.on_stop_filled(ctx, c, 65, 34.6)                                                       # once only
    assert len([m for m in logs if m.startswith("Leg stop CE")]) == 1


def test_the_session_sends_each_legs_sl():
    from algolab.paper import Session
    sent = []
    broker = type("B", (), {"positions": {Contract("NIFTY", date(2026, 10, 13), 24300, "CE"): type("P", (), {"qty": -65})(),
                                          Contract("NIFTY", date(2026, 10, 13), 24300, "PE"): type("P", (), {"qty": 65})()},
                            "set_leg_sl": lambda self, c, lv, now: sent.append((c.label, lv))})()
    strat = type("St", (), {"zerodha_sls": lambda self, ctx: {}})()
    fake = type("S", (), {"broker": broker, "strategy": strat, "_log": lambda self, m: None})()
    levels = {c.label: {"sl": 34.0} for c in broker.positions}
    Session._send_sls(fake, type("X", (), {"now": datetime(2026, 10, 7, 10, 0)})(), levels)
    assert sorted(sent) == sorted((c.label, 34.0) for c in broker.positions)               # sold and bought legs


def test_a_live_strangle_session_end_to_end(tmp_path, monkeypatch):
    """Simulated Zerodha: the strangle sells both legs, each SL order is moved to the strategy's SL (70% above the
    sold price) and notified; the call's SL fills at Zerodha: booked as its stop exit, the session keeps running
    with the put, and the put's stop moves to its sold price (trail_to_cost)."""
    from algolab import kite, paper
    from algolab.feeds import OptionStore
    from test_platform import _paper_tmp
    cfg = _paper_tmp(tmp_path, monkeypatch)
    cfg["paper"]["live_poll_seconds"] = 0.01
    monkeypatch.setattr(kite, "DATA", tmp_path)
    monkeypatch.setattr(OptionStore.__init__, "__defaults__", (tmp_path / "options", 20))
    clock = [datetime(2026, 10, 7, 10, 0)]
    monkeypatch.setattr(kite, "ist_now", lambda: clock[0])
    monkeypatch.setattr(paper, "ist_now", lambda: clock[0])
    import algolab.live as live_mod
    monkeypatch.setattr(live_mod._time, "sleep", lambda s: None)
    monkeypatch.setattr(live_mod.LiveBroker, "FOLLOW_EVERY", 0)
    fake = FakeOrders(date(2026, 10, 13))
    fake.modify_order = lambda variety, order_id, price=None, trigger_price=None, **x: fake.orders[order_id].update(
        price=price, trigger=trigger_price)
    monkeypatch.setattr(paper, "_kite_feed", lambda c, g: kite.KiteFeed(fake, c, g, log=g.log))
    alerts = []
    monkeypatch.setattr(paper.Session, "notify", lambda self, subj, body: alerts.append(subj), raising=False)
    params = {"leg_stop_pct": 70, "events": "ignore", "gap_pct": 0, "vix_min": 0, "vix_max": 100, "vix_spike_pct": 0, "rv_days": 0, "min_dte": 0,
              "entry_time": "09:50", "last_entry_time": "14:00", "trail_to_cost": True}
    sid = paper.set_desired("intraday_strangle", params, "kite", "live", {"max_lots": 1, "daily_loss_limit": 20000})
    want = lambda: {sid: paper.read_desired(sid)} if paper.read_desired(sid) else {}  # noqa: E731
    paper.run_group(cfg, want, "kite", max_bars=3)
    s = paper.read_state(sid)
    assert len(s["positions"]) == 2, s["logs"][-15:]
    sells = {o["sym"][-2:]: o for o in fake.sent() if o["side"] == "SELL"}
    sls = {o["sym"][-2:]: o for o in fake.sent("SL")}
    for r in ("CE", "PE"):
        assert sls[r]["trigger"] == pytest.approx(round(sells[r]["average_price"] * 1.7 + 0.025, 1), abs=0.06), (r, sls[r], sells[r])
    assert any("SL order" in line and "at Zerodha, trigger" in line for line in s["logs"])
    # the call's SL fills at Zerodha
    ce = sls["CE"]
    ce.update(status="COMPLETE", filled_quantity=ce["qty"], average_price=ce["trigger"] + 0.5)
    paper.run_group(cfg, want, "kite", max_bars=3)
    s = paper.read_state(sid)
    assert not s["halted"], s["halted"]
    logs = "\n".join(s["logs"])
    assert "SL hit at Zerodha: NIFTY 13 Oct 26 24000 CE" in logs and "Leg stop CE: bought at" in logs
    assert "PE stop moved to its sold price" in logs
    # the simulated price (about 101) is above the put's new stop (its sold price): the strategy closes it itself
    assert not s["positions"] and "(Leg stop PE at" in logs
    assert s["strategy_state"]["day"]["legs"]["CE"]["open"] is False
    assert not any(o["status"] == "TRIGGER PENDING" for o in fake.sent("SL"))       # no stop left at Zerodha
