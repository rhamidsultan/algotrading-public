"""Intraday short straddle / strangle with a stop on each leg, re-entry and day filters.

No position is held overnight, so there is no gap risk; losses come as losing streaks on trending
days, which the filters try to sit out.

  Entry      at `entry_time`, filters permitting (VIX band, no VIX jump, NIFTY not far from
             yesterday's close, no scheduled event today): sell the call at ATM + `offset` and the
             put at ATM - `offset` (0 = straddle) on the nearest expiry at least `min_dte` days away.
             Straddle only: with NIFTY within `strike_tie_points` of halfway between two strikes, the one of
             the two whose call and put premiums are closest is sold, instead of the nearer one (0 = off).
  Leg stops  each leg is bought back if it rises `leg_stop_pct` % above its sold price. With
             `trail_to_cost`, once one leg has stopped out the other leg's stop moves to its sold
             price (the day can then only lose the first stop). With `trail_from_low` the stop is
             `leg_stop_pct` % above the lowest price since the leg was sold (or sold again), so it moves
             down with each new low and never up: sold 100, stop 170; low 80 -> stop 136. The stop is
             exact here; its order at Zerodha is changed only once the stop is `sl_order_step` Rs below it
             (changes to one order are limited there).
  Re-entry   a stopped leg is sold again, at the same strike, if its price falls back to the first
             sold price before `last_entry_time` (`reentries` times per leg a day). With
             `reentry_drop_pct` above 0 it is sold again when its price has fallen that % below the highest
             price it touched since the stop was hit, instead: sold 100, stopped at 170, high 200, 20% ->
             sold again at 160; a new high of 220 first moves that to 176. The new stop is `leg_stop_pct` %
             above the new sold price.
  Day limits `day_stop` / `day_target` in Rs close everything for the day (0 = off). The target is measured at the
             prices the legs can be closed at now and after the exit charges, and must hold for 2 seconds (live,
             paper and 1-second backtests), so one odd trade cannot set it off.
  Exit       everything at `exit_time`.
"""
from __future__ import annotations

import math
from datetime import date

from ..strategy import Param, Strategy, parse_time
from ._common import RegimeFilter, close_shorts_first, filter_params, snap


class IntradayStrangle(Strategy):
    name = "intraday_strangle"
    title = "Intraday strangle with leg stops, re-entry and day filters"
    description = ("Sells the ATM straddle (or a strangle with an offset) each morning when the day looks calm, "
                   "with a stop on each leg, the other leg's stop moved to cost after the first stop, one "
                   "re-entry per leg, day loss / profit limits, and square-off before the close. Nothing is held "
                   "overnight.")
    live_ready = True
    # Orders & stops set to "framework": the strategy's own stops, switched off (algolab/risk.py)
    STOP_OFF = {"leg_stop_pct": 1e6, "trail_from_low": False, "trail_to_cost": False, "day_stop": 0.0, "day_target": 0.0}
    PARAMS = {
        "lots": Param(1, "Lots per leg", min=1),
        "entry_time": Param("09:20", "Entry time (IST, HH:MM)"),
        "last_entry_time": Param("14:00", "No re-entries after (IST, HH:MM)"),
        "exit_time": Param("15:15", "Square-off time (IST, HH:MM)"),
        "min_dte": Param(0, "Nearest expiry at least this many days away (1 = skip expiry day)", min=0),
        "offset": Param(0, "Call at ATM + this, put at ATM - this (0 = straddle)", min=0),
        "strike_tie_points": Param(0.0, "Straddle: with NIFTY this close (points) to halfway between two strikes, sell the "
                                        "one whose call and put premiums are closest (0 = always the nearest)",
                                   min=0.0, max=25.0, strict=True),
        "leg_stop_pct": Param(30.0, "Stop per leg, % above its sold price", min=1.0),
        "trail_from_low": Param(False, "Count the stop from the lowest price since the leg was sold (trails down)"),
        "sl_order_step": Param(5.0, "Live: with that trail, change the SL order at Zerodha only every this many Rs", min=0.5, strict=True),
        "trail_to_cost": Param(True, "After one leg stops, move the other leg's stop to its sold price"),
        "reentries": Param(1, "Re-entries per leg a day", min=0),
        "reentry_drop_pct": Param(0.0, "Re-enter when the price is this % below its high since the stop was hit "
                                       "(0 = back at the first sold price)", min=0.0, max=95.0, strict=True),
        "day_stop": Param(0.0, "Close for the day at this loss in Rs (0 = off)", min=0.0),
        "day_target": Param(0.0, "Close for the day at this profit in Rs (0 = off)", min=0.0),
        **filter_params(vix_min=10.0, vix_max=25.0, vix_spike=10.0, gap=0.6, ivrv=0.0),
    }

    def __init__(self, **params):
        super().__init__(**params)
        self.day: dict | None = None    # today's plan: legs, stops, start of day account
        self.count = 0
        self.regime = RegimeFilter()
        self._target_since: dict = {}   # since when the day target is reached (not kept over a restart)

    def get_state(self) -> dict:
        return {"day": self.day, "count": self.count, "regime": self.regime.get_state()}

    def set_state(self, s: dict) -> None:
        self.day, self.count = s.get("day"), s.get("count", 0)
        self.regime.set_state(s.get("regime"))

    def status(self, ctx) -> dict | None:
        d = self.day
        if not d or d["date"] != ctx.now.date().isoformat():
            return {"note": f"Flat: next entry {self.p.entry_time} on a trading day"}
        if d.get("skip"):
            return {"note": f"No trade today: {d['skip']}"}
        legs = d["legs"]
        out = {"pnl": ctx.net_realized - d["start_realized"] + ctx.unrealized,
               "levels": {f"{r} sold": leg["strike"] for r, leg in legs.items()},
               "note": "; ".join(f"{r} {leg['strike']} sold {leg['sold']:.2f}, stop {leg['stop']:.2f}"
                                 f"{self._low_note(leg)}"
                                 f"{(' (closed in Kite)' if leg.get('manual') else ' (closed by Stop)' if leg.get('stopped') else ' (out)') if not leg['open'] else ''}"
                                 f"{self._reentry_note(ctx, leg)}" for r, leg in legs.items())}
        if self.p.day_stop > 0:
            out["stop"] = -self.p.day_stop
        if self.p.day_target > 0:
            out["target"] = self.p.day_target
            now = self._at_exit(ctx) if ctx.positions else None
            if now is not None:
                out["note"] += f"; if closed now Rs {now:,.0f} after charges (the target counts this)"
        return out

    def on_outside_close(self, ctx, contract, qty) -> None:
        """A leg squared off in Kite: out for the day, no re-entry; the other leg keeps its own stop."""
        d = self.day
        if not d or d.get("skip") or contract in ctx.positions:
            return
        leg = d.get("legs", {}).get(contract.right)
        if leg is not None and leg.get("strike") == contract.strike:
            leg.update(open=False, reentries=self.p.reentries, manual=True)
            ctx.log(f"{contract.right} squared off in Kite: no re-entry for it today")

    def _contract(self, ctx, leg, right):
        return ctx.option(date.fromisoformat(self.day["expiry"]), leg["strike"], right)

    def _trail(self, leg: dict, px: float) -> None:
        """The leg's lowest price since it was sold (always kept) and, with trail_from_low, its stop above that low."""
        if not px > 0:           # no price (or a zero one) never moves a stop
            return
        leg["low"] = min(leg.get("low") or leg["sold"], px)
        if self.p.trail_from_low:
            leg["order"] = leg.get("order") or leg["stop"]      # where its order at Zerodha starts
            leg["stop"] = min(leg["stop"], leg["low"] * (1 + self.p.leg_stop_pct / 100))
            self._step_order(leg)

    def _step_order(self, leg: dict) -> None:
        order = leg.get("order")
        if not order or leg["stop"] <= order - max(0.5, self.p.sl_order_step) + 1e-6:
            leg["order"] = leg["stop"]

    def _to_cost(self, ctx, legs: dict, stopped: str) -> None:
        """trail_to_cost: one leg stopped out, the other's stop moves to its sold price (if it is not lower already)."""
        for r, other in legs.items():
            if r != stopped and other["open"] and other["stop"] > other["sold"]:
                other["stop"] = other["sold"]
                self._step_order(other)
                ctx.log(f"{r} stop moved to its sold price {other['sold']:.2f}")

    def _reentry_due(self, leg, px: float) -> bool:
        if self.p.trail_from_low and self.p.reentry_drop_pct <= 0 and leg["high"] <= leg["first"]:
            return False         # stopped below its first sold price: it must go above it before it can come back to it
        return px <= self._reentry_level(leg)

    def _reentry_level(self, leg) -> float:
        """The price a stopped leg is sold again at (or below)."""
        if self.p.reentry_drop_pct > 0:
            return leg["high"] * (1 - self.p.reentry_drop_pct / 100)
        return leg["first"]

    def _low_note(self, leg) -> str:
        return f" (low {leg['low']:.2f})" if self.p.trail_from_low and leg["open"] and leg.get("low") else ""

    def _reentry_note(self, ctx, leg) -> str:
        p = self.p
        if (leg["open"] or p.reentry_drop_pct <= 0 or not leg.get("high") or self.day.get("closed")
                or leg["reentries"] >= p.reentries or ctx.now.time() >= parse_time(p.last_entry_time)):
            return ""
        return f", re-entry at {self._reentry_level(leg):.2f} (high {leg['high']:.2f})"

    def _stopped_out(self, ctx, right: str, leg: dict, price: float) -> None:
        """The leg's stop was hit: out, and its high for the re-entry starts here."""
        leg["open"] = False
        leg["high"] = max(leg["stop"], price)
        if self.p.reentry_drop_pct > 0 and leg["reentries"] < self.p.reentries:
            ctx.log(f"{right} re-entry at {self._reentry_level(leg):.2f}: {self.p.reentry_drop_pct:g}% below its high "
                    f"since the stop ({leg['high']:.2f}), moves up with a new high")

    def on_bar(self, ctx) -> None:
        self.regime.observe(ctx)
        p, now = self.p, ctx.now
        today, t = now.date().isoformat(), now.time()
        d = self.day
        if d is None or d["date"] != today:
            if ctx.positions:   # a leg left from an earlier day (e.g. the session was off at the close)
                close_shorts_first(ctx, "Square-off (left from an earlier day)")
            if not (parse_time(p.entry_time) <= t < parse_time(p.last_entry_time)):
                return
            return self._start_day(ctx, today)
        if d.get("skip") or d.get("closed"):
            return
        if t >= parse_time(p.exit_time):
            return self._close_day(ctx, "Square-off")
        pnl = ctx.net_realized - d["start_realized"] + ctx.unrealized
        if p.day_stop > 0 and pnl <= -p.day_stop:
            return self._close_day(ctx, f"Day loss limit Rs {p.day_stop:,.0f}")
        if p.day_target > 0 and self._target_reached(ctx):
            return self._close_day(ctx, f"Day target Rs {p.day_target:,.0f}")
        legs = d["legs"]
        for right, leg in legs.items():
            c = self._contract(ctx, leg, right)
            px = ctx.price(c)
            if (p.trail_from_low or p.reentry_drop_pct > 0) and (
                    px <= 0 or not getattr(ctx, "real_price", lambda c: True)(c)):
                continue         # Zerodha gave no quote: a model price never sets a low / high, a stop or a re-entry
            if not leg["open"]:      # the high since its stop was hit (a leg stopped before this was kept: from its stop)
                leg["high"] = max(leg.get("high") or leg["stop"], px)
            else:
                self._trail(leg, px)
            if leg["open"] and px >= leg["stop"]:
                ctx.close(c, f"Leg stop {right} at {px:.2f}")
                self._stopped_out(ctx, right, leg, px)
                if p.trail_to_cost:
                    self._to_cost(ctx, legs, right)
            elif (not leg["open"] and leg["reentries"] < p.reentries and t < parse_time(p.last_entry_time)
                  and self._reentry_due(leg, px)):
                why = (f"Re-entry {right}: {p.reentry_drop_pct:g}% below its high {leg['high']:.2f}"
                       if p.reentry_drop_pct > 0 else f"Re-entry {right}")
                f = ctx.sell(c, p.lots, why, d["group"])
                leg.update(open=True, sold=f.price, stop=f.price * (1 + p.leg_stop_pct / 100), low=f.price, order=None,
                           reentries=leg["reentries"] + 1)

    def on_stop_filled(self, ctx, contract, qty, price) -> None:
        """Live: the leg's SL order at Zerodha bought it: the same as its stop hitting here (out, may re-enter; the
        other leg's stop moves to its sold price with trail_to_cost). Nothing when this strategy closed it itself."""
        d = self.day
        if not d or d.get("skip") or contract in ctx.positions:
            return
        right = contract.right
        leg = d.get("legs", {}).get(right)
        if leg is None or leg.get("strike") != contract.strike or not leg.get("open"):
            return
        ctx.log(f"Leg stop {right}: bought at {price:.2f} by its SL order at Zerodha")
        self._stopped_out(ctx, right, leg, price)
        if self.p.trail_to_cost:
            self._to_cost(ctx, d["legs"], right)

    def leg_levels(self, ctx) -> dict:
        d = self.day or {}
        out = {}
        for c in ctx.positions:
            leg = (d.get("legs") or {}).get(c.right)
            if leg and leg.get("open") and leg.get("strike") == c.strike and leg.get("stop"):
                out[c.label] = {"sl": round(float(leg["stop"]), 2)}
                if self.p.trail_from_low:      # what its SL order at Zerodha is moved to (in steps)
                    out[c.label]["sl_order"] = round(float(leg.get("order") or leg["stop"]), 2)
        return out

    def on_squared_off(self, ctx, contract, qty, reason) -> None:
        """Stop on the card (or a halt) closed a leg: out, no re-entry; a Resume starts a fresh cycle (fresh_cycle)."""
        d = self.day
        if not d or d.get("skip") or contract in ctx.positions:
            return
        leg = d.get("legs", {}).get(contract.right)
        if leg is not None and leg.get("strike") == contract.strike and leg.get("open"):
            leg.update(open=False, reentries=self.p.reentries, stopped=True)
            ctx.log(f"{contract.right} closed by the session's stop: no re-entry for it in this cycle")

    def fresh_cycle(self, today: str) -> str | None:
        d = self.day
        if d and d.get("date") == today and not d.get("closed"):   # closed: its day loss / target / square-off stands
            was, self.day = d.get("group") or d.get("skip") or "", None
            return f"today's cycle ({was}) set aside: a new one starts at the next bar (before {self.p.last_entry_time})"
        return None

    def recheck_today(self, today: str) -> str | None:
        d = self.day
        if d and d.get("date") == today and d.get("skip"):
            why, self.day = d["skip"], None          # checked again at the next bar, before last_entry_time
            return why
        return None

    def _straddle_strike(self, ctx, expiry) -> int:
        """The ATM strike. For a straddle with NIFTY within strike_tie_points of halfway between two strikes: of these
        two, the one whose call and put premiums are closest. The nearest one as before if a price is missing (or is
        not Zerodha's own) or the two are equally close."""
        atm, p, step = ctx.atm_strike(), self.p, ctx.strike_step
        lower = math.floor(ctx.spot / step) * step
        if p.strike_tie_points <= 0 or p.offset != 0 or abs(ctx.spot - lower - step / 2) > p.strike_tie_points + 1e-9:
            return atm
        pair = [int(lower), int(lower + step)]
        legs = {(k, r): ctx.option(expiry, k, r) for k in pair for r in ("CE", "PE")}
        for r in ("CE", "PE"):
            listed = ctx.listed_strikes(expiry, r)
            if listed and not all(k in listed for k in pair):
                return atm
        quotes = ctx.quotes(list(legs.values()))         # all four in one request on a live feed
        px = {}
        for key, c in legs.items():
            q = quotes.get(c)
            last = q.last if q is not None else None
            v = (q.bid + q.ask) / 2 if q is not None and q.bid and q.ask else last
            if v is None or not v > 0 or not ctx.real_price(c):
                ctx.log(f"NIFTY {ctx.spot:,.2f} is about halfway between {pair[0]} and {pair[1]}, but {key[0]} {key[1]} has "
                        f"no price: the nearest strike {atm} is used")
                return atm
            px[key] = v
        gap = {k: round(abs(px[k, "CE"] - px[k, "PE"]), 2) for k in pair}
        best = min(pair, key=lambda k: (gap[k], k != atm))
        ctx.log(f"NIFTY {ctx.spot:,.2f} is about halfway between {pair[0]} and {pair[1]}: {best} sold, its premiums are closest ("
                + "; ".join(f"{k} CE {px[k, 'CE']:.2f} / PE {px[k, 'PE']:.2f}, {gap[k]:.2f} apart" for k in pair) + ")")
        return best

    def _start_day(self, ctx, today: str) -> None:
        p = self.p
        why = self.regime.check(ctx, p, until=ctx.now.date())
        if why:
            self.day = {"date": today, "skip": why}
            ctx.log(f"No trade today: {why}")
            return
        expiry = ctx.pick_expiry(p.min_dte)
        if expiry is None:
            return
        atm = self._straddle_strike(ctx, expiry)
        strikes = {"CE": snap(ctx, expiry, "CE", atm + p.offset, +1), "PE": snap(ctx, expiry, "PE", atm - p.offset, -1)}
        self.count += 1
        group = f"{self.count:03d} | {ctx.now:%d %b %y}"
        start = ctx.net_realized
        legs = {}
        entry = ctx.open_legs([(ctx.option(expiry, k, right), "SELL", p.lots, "Entry", group) for right, k in strikes.items()])
        for (right, k), f in zip(strikes.items(), entry):      # both legs together: a live session sends both orders at once
            legs[right] = {"strike": k, "first": f.price, "sold": f.price, "low": f.price, "open": True, "reentries": 0,
                           "stop": f.price * (1 + p.leg_stop_pct / 100)}
        self.day = {"date": today, "expiry": expiry.isoformat(), "group": group, "legs": legs,
                    "start_realized": start}
        ctx.log(f"Day {group}: sold {strikes['CE']} CE at {legs['CE']['sold']:.2f} and {strikes['PE']} PE at "
                f"{legs['PE']['sold']:.2f} (NIFTY {ctx.spot:,.0f}, VIX {ctx.vix or 0:.1f})")

    def _at_exit(self, ctx) -> float | None:
        """The day's P&L if everything were closed now, after the exit charges."""
        left = ctx.closing_pnl()
        return None if left is None else ctx.net_realized - self.day["start_realized"] + left

    def _target_reached(self, ctx) -> bool:
        now = self._at_exit(ctx)
        return ctx.target_held(self._target_since, "day", now is not None and now >= self.p.day_target)

    def _close_day(self, ctx, reason: str) -> None:
        d = self.day
        close_shorts_first(ctx, reason)
        for leg in d["legs"].values():
            leg["open"] = False
        d["closed"] = True
        ctx.log(f"Day {d['group']} closed ({reason}): net Rs {ctx.net_realized - d['start_realized']:,.0f}")
