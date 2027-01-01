"""1 Jan 2027 (Hamid): with NIFTY about halfway between two strikes, intraday_strangle (as a straddle) sells the strike
whose call and put premiums are closest, not the one that is nearer by a few paise (`strike_tie_points`, 0 = off)."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from algolab.models import Contract, Quote
from algolab.strategies.intraday_strangle import IntradayStrangle

EXP = date(2027, 1, 5)
# Zerodha's quotes of 1 Jan 2027, 09:50: (last, bid, ask)
REAL = {(25200, "CE"): (145.30, 145.00, 145.30), (25200, "PE"): (102.85, 102.85, 103.10),
        (25250, "CE"): (119.35, 119.00, 119.20), (25250, "PE"): (125.80, 125.90, 126.20)}


class Ctx:
    strike_step, vix, net_realized, unrealized = 50, 15.0, 0.0, 0.0
    now = datetime(2027, 1, 1, 9, 50)

    def __init__(self, spot, quotes=REAL, model=(), listed=None):
        self.spot, self.model, self.listed, self.logs, self.sold, self.asked = spot, model, listed, [], [], 0
        self.q = {Contract("NIFTY", EXP, k, r): Quote(last, bid, ask) for (k, r), (last, bid, ask) in quotes.items()}

    def atm_strike(self):
        return int(round(self.spot / 50) * 50)

    def pick_expiry(self, min_dte=0):
        return EXP

    def option(self, expiry, strike, right):
        return Contract("NIFTY", expiry, int(strike), right)

    def listed_strikes(self, expiry, right):
        return self.listed

    def quotes(self, contracts):
        self.asked += 1
        return {c: self.q[c] for c in contracts if c in self.q}

    def real_price(self, c):
        return (c.strike, c.right) not in self.model

    def log(self, m):
        self.logs.append(m)

    def open_legs(self, legs):
        self.sold = [(c.strike, c.right) for c, *_ in legs]
        return [SimpleNamespace(price=100.0) for _ in legs]


def _sold(ctx, **params):
    s = IntradayStrangle(**{"strike_tie_points": 2.5, **params})
    s.regime.check = lambda *a, **k: None
    s._start_day(ctx, "2027-01-01")
    assert s.day["legs"]["CE"]["strike"] == ctx.sold[0][0] and s.day["legs"]["PE"]["strike"] == ctx.sold[1][0]
    return [k for k, _ in ctx.sold]


@pytest.mark.parametrize("spot", [25224.95, 25225.0, 25225.05, 25222.5, 25227.5])
def test_about_halfway_the_closest_premiums_decide(spot):
    ctx = Ctx(spot)
    assert _sold(ctx) == [25250, 25250]                     # 7 apart, against 42 apart at 25200
    assert ctx.asked == 1 and "25250 sold, its premiums are closest" in ctx.logs[0]


def test_the_lower_strike_wins_when_its_premiums_are_closer():
    q = {(25200, "CE"): (120, 120, 120), (25200, "PE"): (121, 121, 121), (25250, "CE"): (95, 95, 95), (25250, "PE"): (150, 150, 150)}
    assert _sold(Ctx(25226.0, q)) == [25200, 25200]


@pytest.mark.parametrize("spot,strike", [(25222.4, 25200), (25227.6, 25250), (25201.0, 25200), (25249.0, 25250)])
def test_outside_the_zone_the_nearest_strike_as_before(spot, strike):
    ctx = Ctx(spot)
    assert _sold(ctx) == [strike, strike] and ctx.asked == 0


def test_off_by_default():
    assert IntradayStrangle().p.strike_tie_points == 0
    ctx = Ctx(25224.9)
    assert _sold(ctx, strike_tie_points=0) == [25200, 25200] and ctx.asked == 0


def test_a_strangle_is_not_changed():
    ctx = Ctx(25224.9)
    assert _sold(ctx, offset=100) == [25300, 25100] and ctx.asked == 0


@pytest.mark.parametrize("bad", [None, 0.0, float("nan")])
def test_a_missing_price_keeps_the_nearest_strike(bad):
    ctx = Ctx(25224.9, {**REAL, (25250, "PE"): (bad, None, None)})
    assert _sold(ctx) == [25200, 25200] and "25250 PE has no price" in ctx.logs[0]


def test_a_model_price_or_a_strike_not_listed_keeps_the_nearest():
    assert _sold(Ctx(25224.9, model={(25250, "CE")})) == [25200, 25200]
    assert _sold(Ctx(25224.9, listed={25100, 25200, 25300})) == [25200, 25200]


def test_equal_gaps_keep_the_nearest():
    q = {(k, r): (v, v, v) for k, r, v in ((25200, "CE", 130), (25200, "PE", 110), (25250, "CE", 110), (25250, "PE", 130))}
    assert _sold(Ctx(25224.0, q)) == [25200, 25200] and _sold(Ctx(25226.0, q)) == [25250, 25250]
