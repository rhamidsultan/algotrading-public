"""Expiry-day cheap strangle: late on expiry day, sell the call and the put priced just under Rs 20, each with its
own stop at 3x its sold price.

  Day        expiry days only (the nearest listed expiry is today); nothing on other days, nothing held overnight.
  Entry      at `entry_time` (14:45 IST), on each side (`sides`), sell the out-of-the-money option priced under
             `max_premium` (Rs 20) and at least `min_premium`: the dearest such strike (closest to Rs 20).
             Both legs are opened together. A side with no option in that range is skipped (logged).
             A session started after `entry_time` enters at once, up to `last_entry_time`.
  Leg stops  each leg is bought back when its price reaches `stop_mult` (3x) its sold price. The other leg is
             kept with its own stop.
  Exit       everything left at `exit_time` (15:25). "15:30" = hold to expiry and let it settle.
  One cycle per expiry day; no re-entry.

Decisions use last traded prices; backtest and paper fills are at the bid (sell) and ask (buy).
"""
from __future__ import annotations

import math
from datetime import date

from ..strategy import Param, Strategy, parse_time
from ._common import close_shorts_first


class ExpiryCheapStrangle(Strategy):
    name = "expiry_cheap_strangle"
    title = "Expiry-day cheap strangle (sell calls/puts under Rs 20 at 14:45, 3x leg stops)"
    description = ("On expiry days only, at 14:45 IST sells the call and the put priced just under Rs 20 (the "
                   "dearest strike under that), each with its own stop at 3x its sold price. Squares off at 15:25. "
                   "Premium limit, stop multiple, times, sides and lots are all settings.")
    live_ready = False   # paper only until the order-execution-reviewer has checked it for live
    # Orders & stops set to "framework": the strategy's own stops, switched off (algolab/risk.py)
    STOP_OFF = {"stop_mult": 1e6}
    PARAMS = {
        "lots": Param(1, "Lots per leg", min=1),
        "entry_time": Param("14:45", "Entry time on expiry day (IST, HH:MM)"),
        "last_entry_time": Param("15:00", "No entry after (IST, HH:MM), e.g. for a late-started session"),
        "max_premium": Param(20.0, "Sell the option priced under this (Rs)", min=0.5),
        "min_premium": Param(1.0, "...and at least this (Rs)", min=0.05),
        "stop_mult": Param(3.0, "Stop per leg: buy back at this many times its sold price", min=1.1),
        "sides": Param("both", "Which options to sell", choices=["both", "CE", "PE"]),
        "exit_time": Param("15:25", "Square-off (IST, HH:MM; 15:30 = let it settle)"),
        "search_points": Param(2000, "Look this many index points from spot for strikes", min=200),
    }

    def __init__(self, **params):
        super().__init__(**params)
        self.day: dict | None = None     # today's cycle: {date, expiry, group, legs: {CE/PE: {...}}, ...}
        self.count = 0

    # ---- state that survives a paper-trading restart -------------------
    def get_state(self) -> dict:
        return {"day": self.day, "count": self.count}

    def set_state(self, s: dict) -> None:
        self.day, self.count = s.get("day"), s.get("count", 0)

    def status(self, ctx) -> dict | None:
        d = self.day
        if not d or d.get("date") != ctx.now.date().isoformat():
            return {"note": f"Waits for an expiry day; sells at {self.p.entry_time}"}
        if d.get("skip"):
            return {"note": f"No entry today: {d['skip']}"}
        legs = d.get("legs") or {}
        return {"pnl": ctx.net_realized - d["start_realized"] + ctx.unrealized,
                "levels": {f"{r} sold": leg["strike"] for r, leg in legs.items()},
                "note": "; ".join(f"{r} {leg['strike']} sold {leg['sold']:.2f}, stop {leg['stop']:.2f}"
                                  f"{'' if leg['open'] else ' (out)'}" for r, leg in legs.items())}

    # ---- helpers -------------------------------------------------------
    def _pick(self, ctx, expiry: date, right: str):
        """The dearest OTM strike priced in [min_premium, max_premium): (strike, price) or (None, None)."""
        p, step, spot = self.p, ctx.strike_step, ctx.spot
        if right == "CE":
            first = int(math.floor(spot / step) * step) + step
            strikes = list(range(first, int(spot + p.search_points) + 1, step))
        else:
            first = int(math.ceil(spot / step) * step) - step
            strikes = list(range(first, int(spot - p.search_points) - 1, -step))
        listed = ctx.listed_strikes(expiry, right)
        if listed is not None:
            strikes = [k for k in strikes if k in listed]
        if not strikes:
            return None, None
        q = ctx.quotes([ctx.option(expiry, k, right) for k in strikes])
        best = None
        for k in strikes:
            px = q[ctx.option(expiry, k, right)].last
            if px is None or px != px or not (p.min_premium <= px < p.max_premium):
                continue
            if best is None or px > best[1]:
                best = (k, px)
        return best if best else (None, None)

    def _contract(self, ctx, right: str, leg: dict):
        return ctx.option(date.fromisoformat(self.day["expiry"]), leg["strike"], right)

    def _leg_out(self, contract, why: str, ctx) -> None:
        d = self.day
        if not d or d.get("skip") or contract in ctx.positions:
            return
        leg = (d.get("legs") or {}).get(contract.right)
        if leg is not None and leg.get("strike") == contract.strike and leg.get("open"):
            leg["open"] = False
            ctx.log(f"{contract.right} {contract.strike}: {why}")

    # ---- logic ---------------------------------------------------------
    def on_bar(self, ctx) -> None:
        p, now = self.p, ctx.now
        today, t = now.date(), now.time()
        d = self.day
        if d is None or d.get("date") != today.isoformat():
            if ctx.positions:        # left from an earlier day (the session was off at the close)
                close_shorts_first(ctx, "Square-off (left from an earlier day)")
            expiry = next(iter(ctx.expiries()), None)
            if expiry != today:
                return
            if not (parse_time(p.entry_time) <= t <= parse_time(p.last_entry_time)):
                return
            return self._enter(ctx, expiry)
        if d.get("skip") or d.get("closed"):
            return
        if p.exit_time != "15:30" and t >= parse_time(p.exit_time):
            return self._close_day(ctx, "Square-off")
        if not ctx.positions:
            if not any(leg["open"] for leg in d["legs"].values()) or t >= parse_time("15:30"):
                return self._close_day(ctx, "all legs out" if t < parse_time("15:30") else "settled at expiry")
        for right, leg in d["legs"].items():
            if not leg["open"]:
                continue
            c = self._contract(ctx, right, leg)
            if c not in ctx.positions:
                continue
            px = ctx.price(c)
            if px and px == px and px >= leg["stop"]:
                ctx.close(c, f"Leg stop {right} at {px:.2f} ({p.stop_mult:g}x {leg['sold']:.2f})")
                leg["open"] = False

    def _enter(self, ctx, expiry: date) -> None:
        p = self.p
        rights = ["CE", "PE"] if p.sides == "both" else [p.sides]
        picks = {}
        for right in rights:
            k, px = self._pick(ctx, expiry, right)
            if k is None:
                ctx.log(f"No {right} priced Rs {p.min_premium:g}-{p.max_premium:g}: {right} not sold today")
                continue
            picks[right] = (k, px)
        if not picks:
            self.day = {"date": ctx.now.date().isoformat(), "skip": f"no option priced Rs {p.min_premium:g}-{p.max_premium:g}"}
            ctx.log(f"No entry today: {self.day['skip']}")
            return
        self.count += 1
        group = f"{self.count:03d} | {ctx.now:%d %b %y}"
        start = ctx.net_realized
        fills = ctx.open_legs([(ctx.option(expiry, k, right), "SELL", p.lots, "Entry", group)
                               for right, (k, _) in picks.items()])
        legs = {}
        for (right, (k, px)), f in zip(picks.items(), fills):
            sold = getattr(f, "price", None) or px          # the stop is measured from what was received
            legs[right] = {"strike": k, "sold": sold, "stop": round(sold * p.stop_mult, 2), "open": True}
        self.day = {"date": ctx.now.date().isoformat(), "expiry": expiry.isoformat(), "group": group,
                    "legs": legs, "start_realized": start}
        ctx.log(f"Day {group}: sold " + " and ".join(f"{leg['strike']} {r} at {leg['sold']:.2f} (stop {leg['stop']:.2f})"
                                                       for r, leg in legs.items())
                + f", NIFTY {ctx.spot:,.2f}")

    def _close_day(self, ctx, reason: str) -> None:
        d = self.day
        close_shorts_first(ctx, reason)
        for leg in d["legs"].values():
            leg["open"] = False
        d["closed"] = True
        ctx.log(f"Day {d['group']} closed ({reason}): net Rs {ctx.net_realized - d['start_realized']:,.0f}")

    # ---- session hooks -------------------------------------------------
    def leg_levels(self, ctx) -> dict:
        d = self.day or {}
        out = {}
        for c in ctx.positions:
            leg = (d.get("legs") or {}).get(c.right)
            if leg and leg.get("open") and leg.get("strike") == c.strike:
                out[c.label] = {"sl": round(float(leg["stop"]), 2)}
        return out

    def on_stop_filled(self, ctx, contract, qty, price) -> None:
        self._leg_out(contract, f"bought at {price:.2f} by its SL order at Zerodha", ctx)

    def on_outside_close(self, ctx, contract, qty) -> None:
        self._leg_out(contract, "squared off in Kite; the other leg keeps its stop", ctx)

    def on_squared_off(self, ctx, contract, qty, reason) -> None:
        self._leg_out(contract, "closed by the session's stop", ctx)
