"""Building blocks shared by the defined-risk strategies (not a strategy itself: files starting with
an underscore are not listed in the dashboard).

  RegimeFilter  skips entries in conditions where premium selling has little edge or large risk:
                India VIX outside a band, VIX jumping, a big gap/trend move, implied volatility not
                above realised volatility, or a scheduled event (RBI policy, Budget...) before expiry.
  snap()        the nearest strike that is actually listed (live), in a given direction.
  close_shorts_first() / buy-then-sell entry order, which keeps live margin low.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

from ..events import events_between
from ..strategy import Param


def filter_params(vix_min=11.0, vix_max=24.0, vix_spike=12.0, gap=0.8, ivrv=1.0, rv_days=10, events="skip"):
    """Parameters every filtered strategy offers (0 switches a check off)."""
    return {
        "vix_min": Param(vix_min, "Filter: enter only if India VIX is at least (0 = off)", min=0.0),
        "vix_max": Param(vix_max, "Filter: enter only if India VIX is at most (0 = off)", min=0.0),
        "vix_spike_pct": Param(vix_spike, "Filter: skip if VIX is up more than this % on the day (0 = off)", min=0.0),
        "gap_pct": Param(gap, "Filter: skip if NIFTY is more than this % from yesterday's close (0 = off)", min=0.0),
        "iv_rv_min": Param(ivrv, "Filter: VIX must be at least this x realised volatility (0 = off)", min=0.0),
        "rv_days": Param(rv_days, "Days of closes for realised volatility", min=3),
        "events": Param(events, "Scheduled events (RBI policy, Budget...) before expiry",
                        choices=["skip", "ignore"]),
    }


def _last_weekday_before(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


class RegimeFilter:
    """Keeps a short history of daily closes (NIFTY and VIX) and answers 'may we enter now?'.

    The history lives in the strategy's saved state, so it survives paper-trading restarts. A new
    paper session has no history yet: checks that need yesterday's close or realised volatility pass
    until enough days are seen (and say so in the log once)."""

    def __init__(self):
        self.days: list = []        # [[date, close, vix_close]] for completed days, newest last
        self.today: list | None = None
        self._told = False
        self._bad: set = set()

    def get_state(self) -> dict:
        return {"days": self.days[-40:], "today": self.today}

    def set_state(self, s: dict | None) -> None:
        s = s or {}
        self.days, self.today = s.get("days", []), s.get("today")

    def observe(self, ctx) -> None:
        d = ctx.now.date().isoformat()
        vix = ctx.vix if ctx.vix and ctx.vix == ctx.vix else None
        if self.today and self.today[0] != d:
            self.days.append(self.today)
            self.days = self.days[-40:]
            self.today = None
        real = getattr(ctx, "prev_close", None)
        if real and ctx.spot and abs((ctx.spot / real - 1) * 100) > self.MAX_PLAUSIBLE_GAP:
            real = None                              # a bad reading never overwrites the record
        if real and self.days and self.days[-1][0] == _last_weekday_before(ctx.now.date()).isoformat():
            # the last day this session saw may have ended early (stopped, restarted): the exchange's close wins
            self.days[-1][1] = float(real)
            pv = getattr(ctx, "prev_vix_close", None)
            if pv:
                self.days[-1][2] = float(pv)
        if self.today is None:
            self.today = [d, ctx.spot, vix]
        else:
            self.today[1] = ctx.spot
            if vix:
                self.today[2] = vix

    def prev_close(self):
        return self.days[-1][1] if self.days else None

    MAX_PLAUSIBLE_GAP = 8.0   # % - NIFTY halts at a 10% move: a "close" further away than this is a bad reading

    def _usable_close(self, ctx):
        """Yesterday's close for the gap filter and where it came from: the exchange's (live), else this session's
        own record. One that would put NIFTY more than MAX_PLAUSIBLE_GAP % away is a bad reading and not used
        (20 Nov: "+11.94%"); the filter is then skipped for that check and the log says why, once."""
        spot = getattr(ctx, "spot", None)
        exchange = "this data set" if getattr(getattr(ctx, "feed", None), "daily", None) is not None else "Zerodha"
        for val, src in ((getattr(ctx, "prev_close", None), exchange), (self.prev_close(), "this session's record")):
            if not val:
                continue
            if spot and abs((spot / val - 1) * 100) > self.MAX_PLAUSIBLE_GAP:
                if (src, round(val, 2)) not in self._bad:
                    self._bad.add((src, round(val, 2)))
                    ctx.log(f"Gap filter: yesterday's close from {src} ({val:,.2f}) is {(spot / val - 1) * 100:+.1f}% "
                            f"from NIFTY {spot:,.2f}: not believable, not used")
                continue
            return float(val), src
        return None, ""

    def realised_vol(self, n: int) -> float | None:
        closes = [x[1] for x in self.days[-(n + 1):]]
        if len(closes) < n + 1:
            return None
        rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a and b]
        if len(rets) < 2:
            return None
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
        return math.sqrt(var * 252) * 100

    def check(self, ctx, p, until: date | None = None) -> str | None:
        """None if an entry is allowed now, otherwise the reason it is not. In a backtest whose data set lacks the
        previous trading day (prev_close_missing), the checks against yesterday (gap, VIX spike) are skipped that day."""
        vix = ctx.vix if ctx.vix and ctx.vix == ctx.vix else None
        missing = []
        no_yesterday = bool(getattr(ctx, "prev_close_missing", False))
        if no_yesterday:
            day = ctx.now.date().isoformat()
            if getattr(self, "_told_missing", None) != day:
                self._told_missing = day
                ctx.log("Day filters: the previous trading day is not in this data set, so the gap and VIX-spike "
                        "checks are skipped today")
        if vix is not None:
            if p.vix_min > 0 and vix < p.vix_min:
                return f"VIX {vix:.1f} below {p.vix_min:g} (thin premium)"
            if p.vix_max > 0 and vix > p.vix_max:
                return f"VIX {vix:.1f} above {p.vix_max:g}"
            prev_vix = getattr(ctx, "prev_vix_close", None) or (self.days[-1][2] if self.days else None)
            if p.vix_spike_pct > 0 and not no_yesterday:
                if prev_vix:
                    if (vix / prev_vix - 1) * 100 > p.vix_spike_pct:
                        return f"VIX up {(vix / prev_vix - 1) * 100:.0f}% on the day"
                else:
                    missing.append("VIX spike")
        prev, src = self._usable_close(ctx)
        if p.gap_pct > 0 and not no_yesterday:
            if prev:
                move = (ctx.spot / prev - 1) * 100
                if abs(move) > p.gap_pct:
                    return (f"NIFTY {move:+.2f}% from yesterday's close (trend/gap day): {ctx.spot:,.2f} now, "
                            f"close {prev:,.2f} ({src})")
            else:
                missing.append("gap")
        if p.iv_rv_min > 0 and vix is not None:
            rv = self.realised_vol(int(p.rv_days))
            if rv:
                if vix < p.iv_rv_min * rv:
                    return f"VIX {vix:.1f} not above realised volatility {rv:.1f} x {p.iv_rv_min:g}"
            else:
                missing.append("IV vs realised")
        if p.events == "skip":
            ev = events_between(ctx.now.date(), until or ctx.now.date())
            if ev:
                return "scheduled event: " + ", ".join(f"{d:%d %b} {name}" for d, name in ev)
        if missing and not self._told:
            self._told = True
            ctx.log("Filters " + ", ".join(missing) + ": not enough daily history yet, so not applied")
        return None


def snap(ctx, expiry: date, right: str, strike: float, direction: int = 0) -> int:
    """Nearest strike to `strike` on the strike grid; live, only strikes Zerodha lists.
    direction: +1 = at or above, -1 = at or below, 0 = nearest."""
    step = ctx.strike_step
    if direction > 0:
        k = int(math.ceil(strike / step) * step)
    elif direction < 0:
        k = int(math.floor(strike / step) * step)
    else:
        k = int(round(strike / step) * step)
    listed = ctx.listed_strikes(expiry, right)
    if not listed:
        return k
    pool = [x for x in listed if (direction > 0 and x >= k) or (direction < 0 and x <= k) or direction == 0]
    return min(pool or listed, key=lambda x: (abs(x - k), x))


def close_shorts_first(ctx, reason: str, group: str | None = None) -> None:
    """Buy back short legs before selling long ones (a hedge is never removed while its short is open). Live, several
    short legs are bought back at the same time (Context.close_together)."""
    legs = [(c, pos.qty) for c, pos in ctx.positions.items() if group is None or pos.group == group]
    shorts = [c for c, qty in legs if qty < 0]
    if len(shorts) > 1 and hasattr(ctx, "close_together"):
        ctx.close_together(shorts, reason)
    else:
        for c in shorts:
            ctx.close(c, reason)
    for c, qty in legs:
        if qty > 0:
            ctx.close(c, reason)


def cycle_pnl(ctx, start_realized: float) -> float:
    """P&L of the current cycle after charges: booked since it started plus open legs."""
    return ctx.net_realized - start_realized + ctx.unrealized


def trading_day_before(ctx, d: date) -> date:
    from datetime import timedelta
    n = d - timedelta(days=1)
    while not ctx.is_trading_day(n):
        n -= timedelta(days=1)
    return n


def estimated_leg_sls(ctx, status: dict | None, memo: dict, move_pct: float = 5.0) -> dict:
    """Live, for a strategy whose stop is on the whole position (a % of the credit or debit): for each sold leg, the
    price at which the position would reach its stop if every other leg stayed where it is now:
        leg price now + (P&L now - stop) / units of the leg
    It is an estimate: when a sold leg rises its hedge usually rises too, so this can fire before the real stop.
    It is only moved when it changes by move_pct % (at least Rs 1), so the order at Zerodha is not modified at every
    tick (Zerodha allows few changes to one order). {} when the stop is off."""
    if not status or status.get("stop") is None or status.get("pnl") is None:
        memo.clear()
        return {}
    room = max(float(status["pnl"]) - float(status["stop"]), 0.0)
    out = {}
    for c, pos in ctx.positions.items():
        if pos.qty >= 0:
            continue
        px = ctx.price(c)
        if not px or px != px:
            continue
        est = round(px + room / abs(pos.qty), 2)
        was = memo.get(c.label)
        if was is not None and abs(est - was) < max(was * move_pct / 100, 1.0):
            est = was
        memo[c.label] = out[c.label] = est
    for k in list(memo):
        if k not in out:
            memo.pop(k)
    return out


class WholeStopAtZerodha:
    """For the strategies with a stop on the whole position (iron fly, event iron fly, put credit spread, double
    calendar): live, each sold leg gets an estimated SL order at Zerodha (zerodha_sls, never used by backtests).
    When one of those fills, the rest of the position is closed at the next bar, as the position's stop-loss."""

    def zerodha_sls(self, ctx) -> dict:
        if getattr(self, "cycle", None) is None or self.p.stop_pct <= 0:
            return {}
        return estimated_leg_sls(ctx, self.status(ctx), self.__dict__.setdefault("_sl_est", {}))

    def on_stop_filled(self, ctx, contract, qty, price) -> None:
        if getattr(self, "cycle", None) is not None:
            self._zerodha_stop = f"Stop-loss (SL at Zerodha: {contract.label} at {price:.2f})"
            ctx.log(f"{contract.label}: bought at {price:.2f} by its SL order at Zerodha; the rest is closed now")

    def _zerodha_stop_due(self, ctx) -> bool:
        reason = getattr(self, "_zerodha_stop", None)
        if not reason or self.cycle is None:
            return False
        self._zerodha_stop = None
        close_shorts_first(ctx, reason)
        self._finish(ctx, reason)
        return True
