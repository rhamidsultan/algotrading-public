"""28 Dec 2026: a failed Zerodha quote (the feed then gives a model price) never sets off a day limit; real prices do."""
import json
from datetime import date, datetime, timedelta

import pytest

import algolab.live as live_mod
from algolab import kite, paper
from algolab.feeds import OptionStore
from test_platform import FakeOrders, _paper_tmp


def _run(tmp_path, monkeypatch, path, day_profit=0, loss=9000, first=300.0):
    cfg = _paper_tmp(tmp_path, monkeypatch)
    cfg["paper"]["live_poll_seconds"] = 0.0001
    monkeypatch.setattr(kite, "DATA", tmp_path)
    monkeypatch.setattr(OptionStore.__init__, "__defaults__", (tmp_path / "options", 20))
    clock = [datetime(2026, 10, 7, 10, 0)]
    for m in (kite, paper):
        monkeypatch.setattr(m, "ist_now", lambda: clock[0])
    monkeypatch.setattr(live_mod._time, "sleep", lambda s: None)
    z = FakeOrders(date(2026, 10, 13))
    now = {"px": first, "drop": False}
    q0, place0 = z.quote, z.place_order

    def quote(symbols):
        out = {k: v for k, v in q0(symbols).items() if k.startswith("NSE:")}
        opts = [k for k in symbols if not k.startswith("NSE:")]
        if now["drop"] and opts and not out:
            raise Exception("Too many requests")
        if not now["drop"]:
            p = now["px"]
            out.update({k: {"last_price": p, "depth": {"buy": [{"price": p}], "sell": [{"price": p}]}} for k in opts})
        return out

    def place_order(**k):
        oid = place0(**k)
        if z.orders[oid]["status"] == "COMPLETE":
            z.orders[oid]["average_price"] = now["px"]
        return oid
    z.quote, z.place_order = quote, place_order
    z.modify_order = lambda variety, order_id, price=None, trigger_price=None, **x: z.orders[order_id].update(
        price=price, trigger=trigger_price)
    script, orig = list(path), paper.Session._after_bar

    def after(self, ctx, point):
        orig(self, ctx, point)
        clock[0] += timedelta(seconds=6)
        if script:
            now.update(script.pop(0))
    monkeypatch.setattr(paper.Session, "_after_bar", after)
    monkeypatch.setattr(paper, "_kite_feed", lambda c, g: kite.KiteFeed(z, c, g, log=g.log))
    params = {"leg_stop_pct": 70, "events": "ignore", "gap_pct": 0, "vix_min": 0, "vix_max": 100, "vix_spike_pct": 0,
              "rv_days": 0, "entry_time": "09:50"}
    sid = paper.set_desired("intraday_strangle", params, "kite", "live", {"max_lots": 1, "daily_loss_limit": loss})
    if day_profit:
        f = paper.Slot(sid).desired
        d = json.loads(f.read_text())
        d["risk"] = {"stops": "both", "day_profit": day_profit}
        f.write_text(json.dumps(d))
    paper.run_group(cfg, lambda: {sid: paper.read_desired(sid)} if paper.read_desired(sid) else {}, "kite",
                    max_bars=len(path) + 1)
    return paper.read_state(sid)


# the model price of these options is about 155 to 190: against 300 a false profit, against 130 a false loss
FAIL = [{}, {"drop": True}, {"drop": True}, {"drop": False}, {}]


def test_a_failed_quote_is_no_day_profit(tmp_path, monkeypatch):
    s = _run(tmp_path, monkeypatch, FAIL, day_profit=2000)
    assert len(s["positions"]) == 2 and not s["halted"] and "Day profit" not in "\n".join(s["logs"])
    assert "no Zerodha price for" in "\n".join(s["logs"])


def test_a_failed_quote_is_no_daily_loss(tmp_path, monkeypatch):
    s = _run(tmp_path, monkeypatch, FAIL, loss=500, first=130.0)
    assert len(s["positions"]) == 2 and not s["halted"]


@pytest.mark.parametrize("px, kw, said", [(280.0, {"day_profit": 2000}, "Day profit target"),
                                         (340.0, {"loss": 3000}, "Daily loss limit reached")])
def test_real_prices_still_set_off_the_limits(tmp_path, monkeypatch, px, kw, said):
    s = _run(tmp_path, monkeypatch, [{}, {"px": px}, {}, {}], **kw)
    assert not s["positions"] and said in "\n".join(s["logs"])


def test_the_limit_acts_once_the_quote_is_back(tmp_path, monkeypatch):
    s = _run(tmp_path, monkeypatch, [{}, {"drop": True, "px": 340.0}, {}, {"drop": False}, {}, {}], loss=3000)
    assert not s["positions"] and "Daily loss limit reached" in "\n".join(s["logs"])


def test_one_leg_without_a_quote_does_not_hold_back_the_others_stop():
    from types import SimpleNamespace as N

    from algolab.models import Contract
    from algolab.risk import RiskManager
    e = date(2026, 10, 13)
    ce, pe = Contract("NIFTY", e, 24000, "CE"), Contract("NIFTY", e, 24000, "PE")
    pos = {c: N(qty=-65, avg_price=100.0, group="g", entry_costs=0.0) for c in (ce, pe)}
    q = {ce: N(last=165.0, source="market"), pe: N(last=400.0, source="model")}
    closed = []
    ctx = N(feed=N(gives_day_ohlc=True, quote=q.get), broker=N(positions=pos, trades=[]), positions=pos, equity=0.0,
            now=datetime(2026, 10, 7, 10, 0), price=lambda c: q[c].last, log=lambda m: None,
            close=lambda c, why="": closed.append(c.right))
    r = RiskManager({"stops": "both", "leg_unit": "pct", "leg_stop": 50, "day_loss": 100})
    r.check(ctx)
    assert closed == ["CE"]                          # its real price is past its stop; the PE's model price is not used
