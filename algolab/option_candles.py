"""Zerodha 1-minute option candles with open, high, low, close, volume and open interest, kept for backtests.

  data/options_1min/<UNDERLYING>/<expiry>/<strike><CE|PE>.csv     time,open,high,low,close,volume,oi

`time` is the bar's start (09:15 = the 09:15:00-09:15:59 minute), as Zerodha gives it; OptionStore reads these files
(a candle's close counts as known at the end of its minute). With high and low, a 1-minute backtest can see a price
the option touched inside a minute (plan: claude/backtest-data-purity-plan.md, step 0).

Why every evening: Zerodha serves minute history (about 60 days) only for contracts still listed. An option's candles
are gone once it expires, so the server saves them after each close (`run.py collect`, 15:45 IST), the contracts
expiring that day included. Contracts saved:
  - calls and puts `sec1.strikes_each_side` strikes around the money (default 30) on the `sec1.expiries` nearest
    expiries (default 2), at today's NIFTY;
  - the far put wing (`collect.puts_below` strikes below the money, default 30);
  - every option recorded that day in data/sec1/<today>/ (the 1-second band and every option a session used).
A contract already saved is topped up from its last saved day; a new one gets the whole history Zerodha has.
The first evening (no candles saved yet) does the same for every listed weekly expiry within 6 weeks, by itself;
`run.py option-candles --backfill` does it on demand.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from .config import DATA

ROOT = DATA / "options_1min"
COLUMNS = ["time", "open", "high", "low", "close", "volume", "oi"]
HISTORY_DAYS = 59                       # Zerodha keeps about 60 days of minute candles for listed contracts
_SEC1_FILE = re.compile(r"(\d{4}-\d{2}-\d{2})_(\d+)(CE|PE)\.csv$")


def path(underlying: str, expiry: date, strike: int, right: str, root: Path = ROOT) -> Path:
    return root / underlying / expiry.isoformat() / f"{int(strike)}{right}.csv"


def recorded_today(day: date, sec1_root: Path | None = None) -> set:
    """(expiry, strike, right) of every option in the day's 1-second folder."""
    from .sec1 import ROOT as SEC1_ROOT
    folder = (sec1_root or SEC1_ROOT) / day.isoformat()
    out = set()
    if folder.is_dir():
        for p in folder.iterdir():
            m = _SEC1_FILE.match(p.name)
            if m:
                out.add((date.fromisoformat(m.group(1)), int(m.group(2)), m.group(3)))
    return out


def wanted(chain: pd.DataFrame, spot: float, cfg: dict, today: date, recorded: set = frozenset(),
           backfill: bool = False, weeks: int = 6) -> pd.DataFrame:
    """The listed contracts to save (rows of the option chain: expiry, strike, right, token)."""
    from . import sec1
    step = int(cfg["market"]["strike_step"])
    s = sec1.settings(cfg)
    each = int(s.get("strikes_each_side", 30))
    below = int((cfg.get("collect") or {}).get("puts_below", 30))
    atm = round(spot / step) * step
    listed = sorted(e for e in chain["expiry"].unique() if e >= today)
    if backfill:
        expiries = [e for e in listed if e <= today + timedelta(weeks=weeks)]
    else:
        expiries = listed[:max(1, int(s.get("expiries", 2)))]
    near = chain["expiry"].isin(expiries)
    k = chain["strike"]
    band = (k - atm).abs() <= each * step
    wing = (chain["right"] == "PE") & (k < atm) & (atm - k <= below * step)
    keys = list(zip(chain["expiry"], chain["strike"].astype(int), chain["right"]))
    rec = pd.Series([key in recorded for key in keys], index=chain.index)
    return chain[(near & (band | wing)) | rec].drop_duplicates(["expiry", "strike", "right"])


def last_saved(p: Path):
    """Day of the last candle in a saved file, or None."""
    if not p.exists():
        return None
    try:
        t = pd.read_csv(p, usecols=["time"])["time"]
        return pd.Timestamp(t.iloc[-1]).date() if len(t) else None
    except (OSError, ValueError, KeyError, IndexError):
        return None


def save(p: Path, df: pd.DataFrame) -> int:
    """Merge candles (datetime or time, open, high, low, close, volume, oi) into the file; a later copy of a minute
    wins (the day's last candle can be revised by Zerodha). Returns the minutes now stored."""
    new = df.rename(columns={"datetime": "time"}).copy()
    for c in COLUMNS:
        if c not in new:
            new[c] = float("nan")
    new = new[COLUMNS]
    new["time"] = pd.to_datetime(new["time"])
    if p.exists():
        old = pd.read_csv(p, parse_dates=["time"])
        for c in COLUMNS:
            if c not in old:
                old[c] = float("nan")
        new = pd.concat([old[COLUMNS], new])
    new = new.dropna(subset=["close"]).drop_duplicates("time", keep="last").sort_values("time")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".csv.tmp")
    new.to_csv(tmp, index=False, date_format="%Y-%m-%d %H:%M:%S")
    tmp.replace(p)
    return len(new)


def collect(kite, cfg: dict | None = None, today: date | None = None, backfill: bool = False, weeks: int = 6,
            root: Path = ROOT, sec1_root: Path | None = None, progress=None) -> str:
    """Save today's (or, with backfill, every listed weekly expiry's) option candles. One request per contract."""
    from .config import load_config
    from .kite import SPOT_SYMBOL, _retry, _transient, fetch_candles, ist_now, option_chain
    cfg = cfg or load_config()
    today = today or ist_now().date()
    und = cfg["market"]["underlying"]
    first = not any((root / und).glob("*/*.csv")) if (root / und).is_dir() else True
    backfill = backfill or first            # the first evening saves every listed weekly expiry (no manual step)
    chain = _retry(lambda: option_chain(kite, und))
    spot = float(_retry(lambda: kite.quote([SPOT_SYMBOL]))[SPOT_SYMBOL]["last_price"])
    rows = wanted(chain, spot, cfg, today, recorded_today(today, sec1_root), backfill=backfill, weeks=weeks)
    saved, failed = 0, []
    for n, r in enumerate(rows.itertuples(), 1):
        p = path(und, r.expiry, r.strike, r.right, root)
        last = last_saved(p)
        start = max(last, today - timedelta(days=HISTORY_DAYS)) if last else today - timedelta(days=HISTORY_DAYS)
        try:
            df = fetch_candles(kite, int(r.token), start, today, "minute", extra=True)
        except Exception as e:  # noqa: BLE001 - one contract that keeps failing does not stop the others
            if not _transient(e):
                raise
            failed.append(f"{int(r.strike)}{r.right} {r.expiry}")
            continue
        if len(df):
            save(p, df)
            saved += 1
        if progress:
            progress(n, len(rows))
    out = f"option 1-minute candles: {saved} of {len(rows)} contracts saved" + (" (first run: all listed weeklies)" if first else "")
    if failed:
        out += f" (failed after retries: {', '.join(failed[:5])}{'…' if len(failed) > 5 else ''})"
    return out


# ---- 1-minute candles built from the 1-second recordings (plan step 3) --------------------------------------
# For the days Zerodha's own candles can no longer be fetched (contracts expired before step 0 started saving
# them), 1-minute candles are built from data/sec1/<day>/ into their own folder, labelled by it:
#   data/options_1min_sec1/<UNDERLYING>/<expiry>/<strike><CE|PE>.csv      same columns as above
# OptionStore reads them below Zerodha's candles: a minute Zerodha has wins. The stream sends snapshots, not every
# trade, so these highs and lows can be a little narrower than Zerodha's. Volume in the 1-second files is the day's
# total so far: a minute's volume is the change over that minute.
SEC1_ROOT_OUT = DATA / "options_1min_sec1"


def minute_candles(sec1_file: Path) -> pd.DataFrame:
    """One contract's 1-second file → 1-minute candles (time = minute start, 09:15-15:29), or an empty frame."""
    try:
        d = pd.read_csv(sec1_file)
    except (OSError, ValueError, pd.errors.EmptyDataError):
        return pd.DataFrame(columns=COLUMNS)
    if d.empty or "time" not in d or "close" not in d:
        return pd.DataFrame(columns=COLUMNS)
    d["time"] = pd.to_datetime(d["time"], errors="coerce")
    d = d.dropna(subset=["time", "close"]).sort_values("time")
    for c in ("open", "high", "low"):
        if c not in d:
            d[c] = d["close"]
    t = d["time"].dt
    mins = t.hour * 60 + t.minute
    d = d[(mins >= 9 * 60 + 15) & (mins <= 15 * 60 + 29)]
    if d.empty:
        return pd.DataFrame(columns=COLUMNS)
    g = d.groupby(d["time"].dt.floor("min"))
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(), "close": g["close"].last()})
    if "volume" in d:
        cum = g["volume"].max()                     # the day's traded quantity so far, at the end of each minute
        out["volume"] = cum.diff().fillna(cum).clip(lower=0)
    else:
        out["volume"] = float("nan")
    out["oi"] = g["oi"].last() if "oi" in d else float("nan")
    return out.rename_axis("time").reset_index()[COLUMNS]


def build_from_sec1(underlying: str = "NIFTY", sec1_root: Path | None = None, out_root: Path = SEC1_ROOT_OUT,
                    days: list | None = None) -> dict:
    """Build the candles of every stored 1-second day not built yet (or of `days`). A marker per day keeps it to
    once. Run by `run.py collect` before old 1-second days are removed."""
    from .sec1 import ROOT as SEC1_ROOT
    src = sec1_root or SEC1_ROOT
    done_dir = out_root / underlying / ".built"
    built, files = [], 0
    if not src.is_dir():
        return {"days": built, "files": files}
    for folder in sorted(p for p in src.iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name)):
        day = date.fromisoformat(folder.name)
        if days is not None and day not in days:
            continue
        if days is None and (done_dir / folder.name).exists():
            continue
        if not (folder / f"{underlying}.csv").exists() and underlying == "NIFTY":
            continue
        for f in folder.iterdir():
            m = _SEC1_FILE.match(f.name)
            if not m:
                continue
            c = minute_candles(f)
            if len(c):
                save(path(underlying, date.fromisoformat(m.group(1)), int(m.group(2)), m.group(3), out_root), c)
                files += 1
        done_dir.mkdir(parents=True, exist_ok=True)
        (done_dir / folder.name).write_text(f"{files}\n")
        built.append(folder.name)
    return {"days": built, "files": files}
