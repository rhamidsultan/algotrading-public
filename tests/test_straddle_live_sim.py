"""28 Dec 2026: the straddle's SL from the low and re-entry from the high against a simulated Zerodha, end to end (from
the review of the change): a failed quote, many moves, refused changes, restarts, random paths."""
import json
import random
from datetime import date, datetime, timedelta
import pytest
from algolab import kite, paper
from algolab.feeds import OptionStore
import algolab.live as live_mod
from test_platform import _paper_tmp, FakeOrders

EXP = date(2026, 10, 13)
RISK = {"stops": "both", "leg_unit": "pct", "leg_stop": 0, "leg_trail_after": 1000, "leg_trail_by": 50, "leg_trail_every": 100,
        "leg_trail_gap": 500, "day_profit": 2000}

class Z(FakeOrders):
    """prices set by the script; SL orders trigger by themselves when auto is on; counts changes"""
    def __init__(s, fire=True, cap=25):
        super().__init__(EXP); s.px = {}; s.fire = fire; s.cap = cap; s.mods = []; s.bad = []
    def p(s, sym): return s.px.get(sym[-2:], 100.0)
    def quote(s, symbols):
        out = super().quote(symbols)
        for k in out:
            if not k.startswith("NSE:"):
                p = s.p(k); out[k] = {"last_price": p, "depth": {"buy": [{"price": p}], "sell": [{"price": p}]}}
        return out
    def place_order(s, **k):
        oid = super().place_order(**k); o = s.orders[oid]
        if o["status"] == "COMPLETE": o["average_price"] = s.p(o["sym"])
        s.check(); return oid
    def modify_order(s, variety, order_id, price=None, trigger_price=None, **x):
        o = s.orders[order_id]; o["n"] = o.get("n", 0) + 1
        if o["n"] > s.cap: raise Exception("Maximum allowed order modifications exceeded")
        s.mods.append((o["sym"][-2:], o.get("trigger"), trigger_price)); o.update(price=price, trigger=trigger_price)
    def move(s, **px):
        s.px.update(px)
        if s.fire:
            for o in s.orders.values():
                if o["type"] == "SL" and o["status"] == "TRIGGER PENDING" and s.p(o["sym"]) >= o["trigger"]:
                    o.update(status="COMPLETE", filled_quantity=o["qty"], average_price=s.p(o["sym"]), trigger_price=o["trigger"])
    def check(s):
        net = {p["tradingsymbol"]: p["quantity"] for p in s.positions()["net"]}
        for k, q in net.items():
            if q > 0: s.bad.append((k, q))
            live = sum(o["qty"] for o in s.orders.values() if o["type"] == "SL" and o["sym"] == k and o["status"] == "TRIGGER PENDING")
            if live > 65: s.bad.append(("two stops", k))

@pytest.fixture
def world(tmp_path, monkeypatch):
    cfg = _paper_tmp(tmp_path, monkeypatch); cfg["paper"]["live_poll_seconds"] = 0.0001
    monkeypatch.setattr(kite, "DATA", tmp_path)
    monkeypatch.setattr(OptionStore.__init__, "__defaults__", (tmp_path / "options", 20))
    clock = [datetime(2026, 10, 7, 10, 0)]
    for m in (kite, paper): monkeypatch.setattr(m, "ist_now", lambda: clock[0])
    monkeypatch.setattr(live_mod._time, "sleep", lambda s: None)
    monkeypatch.setattr(live_mod.LiveBroker, "FOLLOW_EVERY", 0)
    monkeypatch.setattr(paper.Session, "STOPS_EVERY", 0)
    w = type("W", (), {})(); w.clock = clock; w.alerts = []; w.trace = []; w.sid = None; w.dl = 9000
    monkeypatch.setattr(live_mod, "make_notifier", lambda *a, **k: (lambda s, b: w.alerts.append((s, b))))
    script = []; orig = paper.Session._after_bar
    def after(self, ctx, point):
        orig(self, ctx, point)
        d = self.strategy.day or {}
        sl = {o["sym"][-2:]: o["trigger"] for o in w.z.orders.values() if o["type"] == "SL" and o["status"] == "TRIGGER PENDING"}
        w.trace.append((dict(w.z.px), {r: (l["open"], round(l["stop"], 2), l.get("order")) for r, l in d.get("legs", {}).items()}, sl))
        w.z.check()
        clock[0] += timedelta(seconds=6)
        if script:
            w.z.move(**script.pop(0))
    monkeypatch.setattr(paper.Session, "_after_bar", after)
    monkeypatch.setattr(paper, "_kite_feed", lambda c, g: kite.KiteFeed(w.z, c, g, log=g.log))
    base = {"leg_stop_pct": 70, "events": "ignore", "gap_pct": 0, "vix_min": 0, "vix_max": 100, "vix_spike_pct": 0, "rv_days": 0,
            "entry_time": "09:50", "last_entry_time": "14:00", "exit_time": "15:15", "trail_to_cost": True, "reentries": 1}
    def run(path, z=None, risk=RISK, **params):
        if z: w.z = z
        want = {**base, **params}
        if w.sid is None:
            w.sid = paper.set_desired("intraday_strangle", want, "kite", "live", {"max_lots": 1, "daily_loss_limit": w.dl, "max_orders_per_day": 40})
        f = paper.Slot(w.sid).desired
        d = json.loads(f.read_text()); d["params"] = want
        if risk: d["risk"] = risk
        f.write_text(json.dumps(d))
        script[:] = list(path[1:])
        if path: w.z.move(**path[0])
        paper.run_group(cfg, lambda: ({w.sid: paper.read_desired(w.sid)} if paper.read_desired(w.sid) else {}), "kite", max_bars=len(path))
        return paper.read_state(w.sid)
    w.run = run
    return w

NEW = {"trail_from_low": True, "reentry_drop_pct": 20.0}

def orders(z):
    return [(o["side"], o["sym"][-2:], o["average_price"]) for o in z.orders.values() if o["filled_quantity"]]


def ce(*v):
    return [{"CE": float(x)} for x in v]


def test_the_owners_numbers(world):
    s = world.run(ce(100, 170, 200, 161, 220, 177, 176, 180, 170, 160), Z(), trail_to_cost=False, **NEW)
    assert orders(world.z)[-1] == ("SELL", "CE", 176.0) and not world.z.bad and not s["halted"]
    assert 299.2 <= world.z.sent("SL")[-1]["trigger"] <= 299.25 or any(299.2 <= (m[2] or 0) <= 299.25 for m in world.z.mods)


def test_the_engine_stops_below_the_zerodha_order_with_one_buy(world):
    world.run(ce(100, 90, 87.5, 150, 150, 121), Z(), trail_to_cost=False, **NEW)       # SL 148.75, its order at 153
    assert [o for o in orders(world.z) if o[1] == "CE"] == [("SELL", "CE", 100.0), ("BUY", "CE", 150.0)] and not world.z.bad


def test_a_failed_quote_never_moves_a_stop_or_trades(world):
    z = Z()
    q0 = z.quote

    def quote(symbols):
        if z.px.get("drop"):
            if all(not x.startswith("NSE:") for x in symbols):
                raise Exception("Too many requests")
            return {k: v for k, v in q0(symbols).items() if k.startswith("NSE:")}
        return q0(symbols)
    z.quote = quote
    s = world.run([{"CE": 300., "PE": 300.}, {"CE": 301.}, {"drop": 1}, {"drop": 0}, {"CE": 300.}, {"CE": 300.}], z,
                  risk=None, **NEW)
    legs = s["strategy_state"]["day"]["legs"]
    assert all(leg["open"] and leg["low"] == 300 and leg["stop"] == pytest.approx(510) for leg in legs.values())
    assert [o[0] for o in orders(z)] == ["SELL", "SELL"]


def test_a_stop_moved_to_cost_still_reaches_zerodha_after_a_long_trail(world):
    z = Z()
    p, c, path = 200., 200., [{"CE": 200., "PE": 200.}]
    while p > 125:
        p, c = p - 1.5, c + 1.4
        path.append({"CE": c, "PE": p})
    world.run(path + [{"CE": 345., "PE": 126.}] + [{"PE": 126.}] * 3, z, risk=None, **NEW)
    sl = [o for o in z.orders.values() if o["type"] == "SL" and o["sym"].endswith("PE") and o["status"] == "TRIGGER PENDING"]
    assert len(sl) == 1 and sl[0]["trigger"] <= 200.05 * 1.1 and sl[0]["n"] <= live_mod.LiveBroker.FOLLOW_MAX


def test_the_count_of_changes_is_kept_over_restarts(world):
    z = Z()
    world.run([{"CE": 200., "PE": 200.}], z, risk=None, **NEW)
    path = [{"PE": 200. - 3 * i} for i in range(1, 46)]
    for i in range(0, 45, 15):
        world.run(path[i:i + 15], None, risk=None, **NEW)
    assert max(o.get("n", 0) for o in z.orders.values()) <= live_mod.LiveBroker.FOLLOW_MAX
    assert len([a for a in world.alerts if "not moved" in a[0]]) <= 1                    # told once that it reached its limit


def test_refused_changes_do_not_use_up_the_count(world, monkeypatch):
    z = Z()
    m0 = z.modify_order

    def mod(**k):
        if z.px.get("out"):
            raise Exception("Gateway timeout")
        m0(**k)
    z.modify_order = mod
    world.run([{"CE": 100.}] + [{"out": 1, "CE": 96.}] * 25 + [{"out": 0, "CE": 80.}, {"CE": 60.}, {"CE": 50.}], z, risk=None, **NEW)
    assert world.trace[-1][2]["CE"] == pytest.approx(85, abs=0.06)                     # moves again once Zerodha answers
    assert len([a for a in world.alerts if "not moved" in a[0]]) <= 2                    # one for each leg, not one a try


def test_zerodha_saying_too_many_changes_ends_them(world):
    z = Z(cap=3)
    world.run([{"CE": 100. - 3 * i} for i in range(15)], z, risk=None, **NEW)
    assert max(o.get("n", 0) for o in z.orders.values()) == 4                          # refused once, then left alone


@pytest.mark.parametrize("seed", range(25))
def test_random_paths_with_a_restart(world, seed):
    world.dl = 1e7
    r = random.Random(seed if seed < 22 else {22: 72, 23: 116, 24: 138}[seed])
    z = Z(fire=r.random() < .8)
    p = {"CE": 100., "PE": 100.}
    path = [dict(p)]
    for _ in range(120):
        for k in p:
            p[k] = max(5, round(p[k] * (1 + r.gauss(0, .06)) / .05) * .05)
        path.append(dict(p))
    kw = dict(trail_to_cost=r.random() < .5, reentries=r.choice([0, 1, 2]), **NEW)
    cut = r.randrange(1, 120)
    world.run(path[:cut], z, risk=None, **kw)
    s = world.run(path[cut:], None, risk=None, **kw)
    assert not z.bad and not s["halted"]
    most = max(o.get("n", 0) for o in z.orders.values())
    for px, legs, sl in world.trace:
        for k, (is_open, stop, _o) in legs.items():
            assert (k in sl) == is_open                                              # every open leg has its stop, no other
            if is_open and px[k] < stop and most < 20:
                assert -0.01 <= sl[k] - stop < (5.1 if most < 15 else max(5.1, 0.1 * sl[k] + 5.1))


def test_a_trailed_stop_inside_a_minute_fills_at_the_stop(tmp_path):
    import pandas as pd

    from algolab import engine, option_candles as oc
    from algolab.config import load_config
    from algolab.feeds import HistoricalFeed
    from algolab.strategies.intraday_strangle import IntradayStrangle
    from test_minute_high_low import DAY, _store
    mins = {f"{h:02d}:{m:02d}": (100., 100., 100., 100.) for h in (9, 10, 11) for m in range(60) if (h, m) >= (9, 16)}
    flat = dict(mins)
    mins.update({k: (88.,) * 4 for k in mins if k > "10:22"})
    mins["10:22"] = (100., 110., 50., 88.)                               # low 50 (SL 85), then high 110
    store = _store(tmp_path, mins)
    oc.save(oc.path("NIFTY", DAY, 25350, "PE", tmp_path / "options_1min"), pd.DataFrame(
        [{"time": pd.Timestamp(f"{DAY} {t}"), "open": o, "high": h, "low": lo, "close": c, "volume": 650, "oi": 1}
         for t, (o, h, lo, c) in flat.items()]))
    df = pd.DataFrame({"open": 25350., "high": 25350., "low": 25350., "close": 25350., "vix": 15.},
                      index=pd.date_range(f"{DAY} 09:16", f"{DAY} 11:59", freq="1min"))
    df.loc[pd.Timestamp(f"{DAY} 10:23")] = [25350., 25380., 25340., 25350., 15.]
    s = IntradayStrangle(leg_stop_pct=70, entry_time="10:00", trail_from_low=True, reentries=0, vix_min=0, vix_max=100,
                         events="ignore", gap_pct=0, trail_to_cost=False, vix_spike_pct=0)
    cfg = load_config()
    b = engine.make_broker(cfg)
    engine.run(HistoricalFeed(df, cfg, store, real_only=True), s, b, [])
    buys = [f for f in b.fills if f.side == "BUY"]
    assert len(buys) == 1 and 85 <= buys[0].price <= 85.6


def test_the_page_refuses_values_outside_the_limits(tmp_path, monkeypatch):
    from test_edit_sessions import _app0, _sess
    mod, c = _app0(tmp_path, monkeypatch)
    mod.RT.mkdir(parents=True, exist_ok=True)
    (mod.RT / "strategies.json").write_text(json.dumps(paper.catalog()))
    _sess(mod, "l-1", True)

    def edit(step, drop):
        return c.post("/api/paper/start", json={
            "id": "l-1", "edit": True, "strategy": "intraday_strangle", "feed": "kite", "mode": "live", "confirm": "LIVE",
            "live": {"max_lots": 1, "daily_loss_limit": 9000},
            "params": {"trail_from_low": True, "sl_order_step": step, "reentry_drop_pct": drop}})
    assert edit("5", "20").status_code == 200
    saved = json.loads((mod.SESS / "l-1" / "desired.json").read_text())["params"]
    assert saved["trail_from_low"] is True and saved["sl_order_step"] == 5 and saved["reentry_drop_pct"] == 20
    for step, drop in (("0", "20"), ("-3", "20"), ("5", "150"), ("5", "-1")):
        assert edit(step, drop).status_code == 400


def _late(tmp_path, ce_bar, pe_bar):
    """One 1-minute bar with these option candles after a flat morning at 100; NIFTY goes low, then high in it."""
    import pandas as pd

    from algolab import engine, option_candles as oc
    from algolab.config import load_config
    from algolab.feeds import HistoricalFeed
    from algolab.strategies.intraday_strangle import IntradayStrangle
    from test_minute_high_low import DAY, _store

    def day(bar):
        m = {f"{h:02d}:{k:02d}": (100.,) * 4 for h in (9, 10) for k in range(60) if (h, k) >= (9, 16)}
        m.update({t: (bar[3],) * 4 for t in m if t > "10:22"})
        m["10:22"] = bar
        return m
    store = _store(tmp_path, day(ce_bar))
    oc.save(oc.path("NIFTY", DAY, 25350, "PE", tmp_path / "options_1min"), pd.DataFrame(
        [{"time": pd.Timestamp(f"{DAY} {t}"), "open": o, "high": h, "low": lo, "close": c, "volume": 650, "oi": 1}
         for t, (o, h, lo, c) in day(pe_bar).items()]))
    df = pd.DataFrame({"open": 25350., "high": 25350., "low": 25350., "close": 25350., "vix": 15.},
                      index=pd.date_range(f"{DAY} 09:16", f"{DAY} 10:59", freq="1min"))
    df.loc[pd.Timestamp(f"{DAY} 10:23")] = [25350., 25380., 25340., 25350., 15.]
    s = IntradayStrangle(leg_stop_pct=70, entry_time="10:00", trail_from_low=True, reentries=0, vix_min=0, vix_max=100,
                         events="ignore", gap_pct=0, trail_to_cost=True, vix_spike_pct=0)
    cfg = load_config()
    b = engine.make_broker(cfg)
    engine.run(HistoricalFeed(df, cfg, store, real_only=True), s, b, [])
    return {f.contract[-2:]: f.price for f in b.fills if f.side == "BUY"}


def test_a_stop_moved_to_cost_under_the_price_does_not_fill_at_cost(tmp_path):
    out = _late(tmp_path, (120., 124., 115., 122.), (120., 175., 110., 160.))          # PE out at its high: CE to 100, at 115+
    assert out["CE"] >= 115


def test_a_gap_over_the_stop_at_the_open_fills_at_the_open(tmp_path):
    out = _late(tmp_path, (180., 185., 178., 180.), (90., 95., 85., 90.))
    assert out["CE"] >= 180


def test_the_reserve_never_holds_back_a_stop_that_rises():
    from test_sl_orders import NOW, _setup
    k, b, c, alerts, logs = _setup()
    b.set_leg_sl(c, 34.0, NOW)
    b._follow_n[c.label] = 16
    b.set_leg_sl(c, 33.0, NOW)
    assert k.sent("SL")[0]["trigger"] == pytest.approx(34.0)                             # a small move down waits
    b.set_leg_sl(c, 35.0, NOW)
    assert k.sent("SL")[0]["trigger"] == pytest.approx(35.0)


def test_only_zerodhas_own_limit_ends_the_changes():
    from test_sl_orders import NOW, _setup
    k, b, c, alerts, logs = _setup()

    def refuse(**kw):
        raise Exception("Order modification rejected: price exceeds the circuit limit")
    k.modify_order = refuse
    b.set_leg_sl(c, 34.0, NOW)
    assert b._follow_n.get(c.label, 0) < b.FOLLOW_MAX and b._follow_fail[c.label] == 1
