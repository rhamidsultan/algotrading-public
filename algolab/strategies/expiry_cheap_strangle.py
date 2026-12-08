"""Expiry-day cheap strangle: late on expiry day, sell the call and the put priced just under Rs 20, each with its
own stop at 3x its sold price.

  Day        expiry days only (the nearest listed expiry is today); nothing on other days, nothing held overnight.
  Entry      at `entry_time` (14:45 IST), on each side (`sides`), sell the out-of-the-money option priced under
             `max_premium` (Rs 20) and at least `min_premium`: the dearest such strike (closest to Rs 20).
             Both legs are opened together. Only live market prices are used to pick (never model prices). A side
             with no option in that range yet is tried again each bar until `last_entry_time`. A session started
             after `entry_time` enters at once, up to `last_entry_time`.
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
    live_ready = True    # enabled for live by Hamid on 8 Dec 2026, before a full order-execution review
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
        live = getattr(ctx, "is_live_feed", None)
        if live is None:
            live = type(getattr(ctx, "feed", None)).__name__ == "KiteFeed"
        best = None
        for k in strikes:
            quote = q[ctx.option(expiry, k, right)]
            if live and getattr(quote, "source", "market") != "market":   # a failed Zerodha request: a model price
                continue
            px = quote.last
            if px is None or px != px or not (p.min_premium <= px < p.max_premium):
                continue
            if best is None or px > best[1]:
                best = (k, px)
        return best if best else (None, None)

    def _contract(self, ctx, right: str, leg: dict):
        return ctx.option(date.fromisoformat(self.day["expiry"]), leg["strike"], right)

    def _hold_to_expiry(self) -> bool:
        return parse_time(self.p.exit_time) >= parse_time("15:30")

    def _wanted(self) -> list:
        return ["CE", "PE"] if self.p.sides == "both" else [self.p.sides]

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
        in_window = parse_time(p.entry_time) <= t <= parse_time(p.last_entry_time)
        if d is None or d.get("date") != today.isoformat():
            if ctx.positions:        # left from an earlier day (the session was off at the close)
                close_shorts_first(ctx, "Square-off (left from an earlier day)")
            expiry = next(iter(ctx.expiries()), None)
            if expiry != today or not in_window:
                return
            return self._enter(ctx, expiry)
        if d.get("skip") or d.get("closed"):
            return
        if not self._hold_to_expiry() and t >= parse_time(p.exit_time):
            return self._close_day(ctx, "Square-off")
        if in_window and any(r not in d["legs"] for r in self._wanted()):
            self._enter(ctx, date.fromisoformat(d["expiry"]))     # a side not sold yet: try it again
        for right, leg in d["legs"].items():
            if not leg["open"]:
                continue
            c = self._contract(ctx, right, leg)
            if c not in ctx.positions:          # closed by the session's risk rules (or settled)
                leg["open"] = False
                ctx.log(f"{right} {leg['strike']}: no longer held (closed by the session)")
                continue
            px = ctx.price(c)
            if px and px == px and px >= leg["stop"]:
                ctx.close(c, f"Leg stop {right} at {px:.2f} ({p.stop_mult:g}x {leg['sold']:.2f})")
                leg["open"] = False
        if d["legs"] and not any(leg["open"] for leg in d["legs"].values()) and not ctx.positions:
            if t > parse_time(p.last_entry_time) or all(r in d["legs"] for r in self._wanted()):
                self._close_day(ctx, "all legs out" if t < parse_time("15:30") else "settled at expiry")

    def _enter(self, ctx, expiry: date) -> None:
        """Sell the sides not sold yet today. Nothing in range: try again next bar, until last_entry_time."""
        p, today = self.p, ctx.now.date().isoformat()
        d = self.day if self.day and self.day.get("date") == today else None
        todo = [r for r in self._wanted() if not d or r not in d["legs"]]
        picks = {}
        for right in todo:
            k, px = self._pick(ctx, expiry, right)
            if k is not None:
                picks[right] = (k, px)
        missing = [r for r in todo if r not in picks]
        told = self.__dict__.setdefault("_told", set())
        for r in missing:
            if (today, r) not in told:
                told.add((today, r))
                ctx.log(f"No {r} priced Rs {p.min_premium:g}-{p.max_premium:g} at market prices yet: "
                        f"trying again until {p.last_entry_time}")
        if not picks:
            return
        if d is None:
            self.count += 1
            d = {"date": today, "expiry": expiry.isoformat(), "group": f"{self.count:03d} | {ctx.now:%d %b %y}",
                 "legs": {}, "start_realized": ctx.net_realized}
            self.day = d
        fills = ctx.open_legs([(ctx.option(expiry, k, right), "SELL", p.lots, "Entry", d["group"])
                               for right, (k, _) in picks.items()])
        sold = []
        for (right, (k, px)), f in zip(picks.items(), fills):
            price = getattr(f, "price", None) if f is not None else None
            if not price:                        # not filled (live refusal, margin): not recorded as sold
                ctx.log(f"{k} {right}: entry not filled")
                continue
            d["legs"][right] = {"strike": k, "sold": price, "stop": round(price * p.stop_mult, 2), "open": True}
            sold.append(f"{k} {right} at {price:.2f} (stop {d['legs'][right]['stop']:.2f})")
        if sold:
            ctx.log(f"Day {d['group']}: sold " + " and ".join(sold) + f", NIFTY {ctx.spot:,.2f}")

    def _close_day(self, ctx, reason: str) -> None:
        d = self.day
        close_shorts_first(ctx, reason)
        for leg in d["legs"].values():
            leg["open"] = False
        d["closed"] = True
        ctx.log(f"Day {d['group']} closed ({reason}): net Rs {ctx.net_realized - d['start_realized']:,.0f}")

    # ---- session hooks -------------------------------------------------
    def leg_levels(self, ctx) -> dict:
        if self.p.stop_mult > 100:              # stops switched off ("framework"): no SL to show or send
            return {}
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

    def recheck_today(self, today: str) -> str | None:
        d = self.day
        if d and d.get("date") == today and d.get("skip"):
            why, self.day = d["skip"], None
            return why
        self.__dict__.get("_told", set()).clear()
        return None

    def fresh_cycle(self, today: str) -> str | None:
        d = self.day
        if d and d.get("date") == today and not d.get("closed"):
            was, self.day = d.get("group", ""), None
            return f"today's cycle ({was}) set aside: a new one starts at the next bar (until {self.p.last_entry_time})"
        return None
