"""Can a 1-minute backtest trust each day? Looks at the data the way the 1-minute engine sees it.

    python -m algolab.minute_check                                   # NIFTY_minute, everything stored
    python -m algolab.minute_check --from 2025-01-01 --to 2026-11-27 --strikes 5

For every day of the index data set it takes the nearest expiry and the strikes around the money at 09:50,
and asks what went wrong in the 27 Oct - 27 Nov comparison with the 1-second backtests:

- Stops late: does each option have 1-minute candles (open / high / low / close) for the day, or only
  closes? With closes only, a spike inside a minute is missed and a stop fires late (29 Oct, 9 Nov, 17 Nov).
- Wrong strike: is the at-the-money strike listed (has enough prices that day)? If not, a strategy picks the
  nearest strike it can see, up to hundreds of points away (30 Oct, 6 Nov).
- Day filters: is the exchange's previous trading day (bhavcopies, else weekdays without config holidays) in
  the same data set? If not, the gap and VIX-spike checks are skipped that day (11 Nov on 1-second data).
- Index: are the day's index bars complete?

Grade per day (worst first): no options / ATM not listed / closes only / gaps / full. "full" = every strike
within --core strikes of the money has candles for at least 90% of the session and is listed.

Writes data/review/minute-check-<date-time>/days.csv (one row per day), strikes.csv (one row per strike and
day) and report.md (by month). Reads only; changes no data.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

try:
    from .config import DATA, load_config, to_date
    from .feeds import OptionStore, load_dataset, weekly_expiries
    from .models import Contract
except ImportError:  # run as a plain script
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from algolab.config import DATA, load_config, to_date
    from algolab.feeds import OptionStore, load_dataset, weekly_expiries
    from algolab.models import Contract

STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}
SESSION_MINUTES = 375            # 09:15-15:29 bar starts
FULL_SHARE = 0.9                 # a strike with candles for 90% of the session counts as full
ATM_AT = time(9, 50)
GRADES = ["no options", "ATM not listed", "closes only", "gaps", "full"]     # worst first


def _day_count(series_or_frame, day: date) -> int:
    """Bars of `day` (indexed by when each was complete: 09:16 .. 15:30)."""
    if series_or_frame is None or len(series_or_frame) == 0:
        return 0
    idx = series_or_frame.index
    lo = idx.searchsorted(pd.Timestamp(datetime.combine(day, time(9, 16))))
    hi = idx.searchsorted(pd.Timestamp(datetime.combine(day, time(15, 30))), side="right")
    return int(hi - lo)


def _closes(store: OptionStore, c: Contract):
    """Every 1-minute price the store has for a contract (recordings and candle closes), as the engine reads
    them without strict data."""
    first = store.candles_first
    store.candles_first = False
    try:
        return store._series(c)
    finally:
        store.candles_first = first


def _prev_trading_day(day: date, holidays: set, exchange: set) -> date:
    """The exchange's previous trading day: from its own F&O day list (bhavcopies) where stored, else weekdays
    without config.yaml's holidays."""
    d = day - timedelta(days=1)
    top = max(exchange) if exchange else None
    while (d in exchange) is False if top and d <= top else (d.weekday() >= 5 or d in holidays):
        d -= timedelta(days=1)
        if d < day - timedelta(days=15):
            break
    return d


def exchange_days() -> set:
    try:
        from .datacheck import trading_calendar
    except ImportError:
        from algolab.datacheck import trading_calendar
    return trading_calendar(DATA)


def check(cfg: dict, dataset: str = "NIFTY_minute", start=None, end=None, strikes: int = 5, core: int = 2,
          store: OptionStore | None = None, spot: pd.DataFrame | None = None, exchange: set | None = None):
    """(days, strike_rows): one dict per day of the data set and one per strike checked."""
    und = cfg["market"].get("underlying", "NIFTY")
    step = STEP.get(und, 50)
    spot = spot if spot is not None else load_dataset(dataset, start, end)
    store = store or OptionStore(und)
    holidays = {to_date(h) for h in (cfg["market"].get("holidays") or [])}
    exchange = exchange_days() if exchange is None else exchange
    days_in_set = sorted({t.date() for t in spot.index})
    have = set(days_in_set)
    expiries = weekly_expiries(days_in_set[0], days_in_set[-1] + timedelta(days=45),
                               cfg["market"]["expiry_rules"], have)
    stored = set(store.stored_expiries())
    out, rows = [], []
    for day in days_in_set:
        bars = spot[spot.index.date == day]
        at = bars[bars.index >= pd.Timestamp(datetime.combine(day, ATM_AT))]
        ref = float((at if len(at) else bars)["close"].iloc[0])
        atm = int(round(ref / step) * step)
        listed_exp = store.expiries_on(day)
        exp = listed_exp[0] if listed_exp else next((e for e in sorted(stored | set(expiries)) if e >= day), None)
        prev = _prev_trading_day(day, holidays, exchange)
        d = {"day": day.isoformat(), "index_bars": len(bars), "prev_day_in_set": prev in have,
             "atm": atm, "expiry": exp.isoformat() if exp else "", "expiry_listed": bool(listed_exp)}
        full = closes_only = missing = 0
        atm_listed = True
        for k in range(-strikes, strikes + 1):
            strike = atm + k * step
            for right in ("CE", "PE"):
                c = Contract(und, exp, strike, right) if exp else None
                n_c = _day_count(store.bars(c), day) if c else 0
                n_p = _day_count(_closes(store, c), day) if c else 0
                listed = bool(c) and strike in store.strikes_on(exp, right, day)
                rows.append({"day": d["day"], "expiry": d["expiry"], "strike": strike, "right": right,
                             "from_atm": k, "candle_minutes": n_c, "price_minutes": n_p, "listed": listed})
                if abs(k) <= core:
                    if n_c >= FULL_SHARE * SESSION_MINUTES and listed:
                        full += 1
                    elif n_p > 0 and n_c < FULL_SHARE * SESSION_MINUTES:
                        closes_only += 1
                    elif n_p == 0:
                        missing += 1
                if k == 0 and not listed:
                    atm_listed = False
        n_core = 2 * (2 * core + 1)
        d.update(core_full=full, core_closes_only=closes_only, core_missing=missing, core_strikes=n_core)
        if not any(r["price_minutes"] for r in rows if r["day"] == d["day"]):
            g = "no options"
        elif not atm_listed:
            g = "ATM not listed"
        elif closes_only:
            g = "closes only"
        elif full < n_core or len(bars) < SESSION_MINUTES - 5:
            g = "gaps"
        else:
            g = "full"
        d["grade"] = g
        out.append(d)
    return out, rows


def report(days: list, path: Path) -> str:
    df = pd.DataFrame(days)
    lines = ["# Can a 1-minute backtest trust each day?", "",
             f"{len(df)} days, {df['day'].min()} to {df['day'].max()}. Grade per day (see algolab/minute_check.py):", ""]
    total = Counter(df["grade"])
    lines += [f"- **{g}**: {total.get(g, 0)} days" for g in GRADES]
    lines += ["", f"- previous trading day missing from the data set: {int((~df['prev_day_in_set']).sum())} days "
              "(gap and VIX-spike checks skipped)", "", "## By month", "",
              "| Month | " + " | ".join(GRADES) + " |", "|---" * (len(GRADES) + 1) + "|"]
    df["month"] = df["day"].str[:7]
    for m, g in df.groupby("month"):
        c = Counter(g["grade"])
        lines.append(f"| {m} | " + " | ".join(str(c.get(x, 0) or "") for x in GRADES) + " |")
    bad = df[df["grade"] != "full"]
    if len(bad):
        lines += ["", "## Days that are not full", "", "| Day | Grade | Expiry | ATM | Core strikes full / closes only / missing | Index bars | Previous day |",
                  "|---|---|---|---|---|---|---|"]
        for r in bad.itertuples():
            lines.append(f"| {r.day} | {r.grade} | {r.expiry} | {r.atm} | {r.core_full} / {r.core_closes_only} / "
                         f"{r.core_missing} of {r.core_strikes} | {r.index_bars} | {'yes' if r.prev_day_in_set else 'missing'} |")
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dataset", default="NIFTY_minute")
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", dest="end")
    ap.add_argument("--strikes", type=int, default=5, help="strikes each side of the money to check")
    ap.add_argument("--core", type=int, default=2, help="strikes each side that must be full for a full day")
    a = ap.parse_args(argv)
    days, rows = check(load_config(), a.dataset, a.start, a.end, a.strikes, a.core)
    out = DATA / "review" / f"minute-check-{datetime.now():%Y%m%d-%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(days).to_csv(out / "days.csv", index=False)
    pd.DataFrame(rows).to_csv(out / "strikes.csv", index=False)
    text = report(days, out / "report.md")
    print(text.split("## Days that are not full")[0])
    print(f"Written: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
