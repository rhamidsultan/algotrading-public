"""Zerodha 1-minute option candles with high, low, volume and OI saved every evening (plan step 0)."""
from datetime import date, datetime, timedelta

import pandas as pd

from algolab import kite, option_candles as oc
from algolab.config import load_config
from algolab.feeds import Contract, OptionStore

TODAY = date(2026, 11, 30)
EXP1, EXP2, EXP3 = date(2026, 12, 1), date(2026, 12, 8), date(2026, 12, 29)


def _chain():
    rows, tok = [], 1000
    for e in (EXP1, EXP2, EXP3):
        for k in range(23000, 28050, 50):
            for r in ("CE", "PE"):
                tok += 1
                rows.append({"expiry": e, "strike": k, "right": r, "tradingsymbol": f"N{tok}", "token": tok, "lot_size": 65})
    return pd.DataFrame(rows)


class FakeKite:
    def __init__(self):
        self.calls = []

    def quote(self, syms):
        return {kite.SPOT_SYMBOL: {"last_price": 26012.0}}

    def historical_data(self, token, a, b, interval, oi=False):
        assert interval == "minute" and oi is True
        self.calls.append((token, a.date(), b.date()))
        t = datetime.combine(b.date(), datetime.min.time()) + timedelta(hours=9, minutes=15)
        return [{"date": t + timedelta(minutes=i), "open": 100 + i, "high": 104 + i, "low": 99 + i, "close": 101 + i,
                 "volume": 650 * (i + 1), "oi": 13000 + i} for i in range(3)]


def test_wanted_band_wing_recorded_and_backfill(tmp_path):
    cfg = load_config()
    ch = _chain()
    w = oc.wanted(ch, 26012.0, cfg, TODAY, recorded={(EXP3, 23100, "CE")})
    keys = set(zip(w.expiry, w.strike, w.right))
    assert {e for e, _, _ in keys} == {EXP1, EXP2, EXP3}        # 2 nearest + the recorded far one
    assert (EXP1, 26000 + 30 * 50, "CE") in keys and (EXP1, 26000 + 31 * 50, "CE") not in keys   # ±30 strikes
    assert (EXP1, 26000 - 30 * 50, "PE") in keys                 # far put wing
    assert (EXP3, 23100, "CE") in keys and (EXP3, 26000, "CE") not in keys
    b = oc.wanted(ch, 26012.0, cfg, TODAY, backfill=True, weeks=6)
    assert set(b.expiry) == {EXP1, EXP2, EXP3}
    assert len(b) == 3 * 61 * 2


def test_recorded_today_reads_the_1_second_folder(tmp_path):
    d = tmp_path / TODAY.isoformat()
    d.mkdir()
    for n in ("NIFTY.csv", "INDIAVIX.csv", "2026-12-01_26000CE.csv", "2026-12-08_25500PE.csv"):
        (d / n).write_text("time\n")
    assert oc.recorded_today(TODAY, tmp_path) == {(EXP1, 26000, "CE"), (date(2026, 12, 8), 25500, "PE")}


def test_collect_saves_ohlcv_oi_tops_up_and_the_backtest_reads_it(tmp_path, monkeypatch):
    monkeypatch.setattr(kite._time, "sleep", lambda s: None)
    monkeypatch.setattr(kite, "option_chain", lambda k, u: _chain()[lambda d: d.expiry == EXP1])
    cfg = load_config()
    fk = FakeKite()
    out = oc.collect(fk, cfg, today=TODAY, root=tmp_path / "options_1min", sec1_root=tmp_path / "sec1")
    assert out.startswith("option 1-minute candles: 122 of 122 contracts saved") and "first run" in out   # backfill
    p = oc.path("NIFTY", EXP1, 26000, "CE", tmp_path / "options_1min")
    df = pd.read_csv(p)
    assert list(df.columns) == oc.COLUMNS and len(df) == 3
    assert df.iloc[0].to_dict() == {"time": "2026-11-30 09:15:00", "open": 100, "high": 104, "low": 99, "close": 101,
                                    "volume": 650, "oi": 13000}
    assert all(a == TODAY - timedelta(days=oc.HISTORY_DAYS) for _, a, _ in fk.calls)   # new: all the history there is
    fk2 = FakeKite()                                             # next evening: from the last saved day only
    out2 = oc.collect(fk2, cfg, today=TODAY + timedelta(days=1), root=tmp_path / "options_1min", sec1_root=tmp_path / "sec1")
    assert "first run" not in out2
    assert all(a == TODAY for _, a, _ in fk2.calls)
    assert len(pd.read_csv(p)) == 6
    store = OptionStore("NIFTY", root=tmp_path / "options")     # OptionStore reads the candles' closes
    store.minute_root = tmp_path / "options_1min" / "NIFTY"
    c = Contract("NIFTY", EXP1, 26000, "CE")
    assert store.price(c, datetime(2026, 11, 30, 9, 17)) == 102.0   # 09:16 candle, known at 09:17


def test_save_merges_and_later_copy_of_a_minute_wins(tmp_path):
    p = tmp_path / "x.csv"
    oc.save(p, pd.DataFrame({"datetime": pd.to_datetime(["2026-11-30 09:15", "2026-11-30 09:16"]), "open": [1, 2],
                             "high": [1, 2], "low": [1, 2], "close": [1, 2], "volume": [1, 2], "oi": [1, 2]}))
    oc.save(p, pd.DataFrame({"datetime": pd.to_datetime(["2026-11-30 09:16", "2026-11-30 09:17"]), "open": [9, 3],
                             "high": [9, 3], "low": [9, 3], "close": [9, 3], "volume": [9, 3], "oi": [9, 3]}))
    d = pd.read_csv(p)
    assert d["close"].tolist() == [1, 9, 3] and oc.last_saved(p) == date(2026, 11, 30)


def test_one_contract_timing_out_does_not_stop_the_others(tmp_path, monkeypatch):
    monkeypatch.setattr(kite._time, "sleep", lambda s: None)
    monkeypatch.setattr(kite, "option_chain", lambda k, u: _chain()[lambda d: (d.expiry == EXP1) & (d.strike == 26000)])

    class Flaky(FakeKite):
        def historical_data(self, token, a, b, interval, oi=False):
            if token % 2:
                raise TimeoutError("Read timed out.")
            return super().historical_data(token, a, b, interval, oi)
    out = oc.collect(Flaky(), load_config(), today=TODAY, root=tmp_path / "o", sec1_root=tmp_path / "s")
    assert "1 of 2 contracts saved" in out and "failed after retries: 26000" in out


def _sec1(folder, name, rows):
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["time,open,high,low,close,bid,ask,volume,oi,ticks,day_open,day_high"]
    for t, o, h, lo, c, vol, oi in rows:
        lines.append(f"{t},{o},{h},{lo},{c},{c - 0.1},{c + 0.1},{vol},{oi},1,{o},{h}")
    (folder / f"{name}.csv").write_text("\n".join(lines) + "\n")


def test_candles_built_from_1_second_bars(tmp_path):
    day = tmp_path / "sec1" / "2026-11-17"
    _sec1(day, "NIFTY", [("2026-11-17 09:15:00", 1, 1, 1, 1, 0, 0)])
    _sec1(day, "2026-11-17_25350CE", [
        ("2026-11-17 10:21:58", 99.0, 99.0, 99.0, 99.0, 1000, 50),
        ("2026-11-17 10:22:30", 98.55, 98.75, 98.55, 98.75, 1300, 51),
        ("2026-11-17 10:22:31", 102.35, 103.6, 102.35, 103.6, 1500, 52),
        ("2026-11-17 10:22:59", 99.7, 99.7, 99.65, 99.65, 1900, 53),
        ("2026-11-17 15:31:00", 5, 5, 5, 5, 9999, 9)])                # after the close: left out
    c = oc.minute_candles(day / "2026-11-17_25350CE.csv")
    assert c["time"].astype(str).tolist() == ["2026-11-17 10:21:00", "2026-11-17 10:22:00"]
    m = c.iloc[1].to_dict()
    assert (m["open"], m["high"], m["low"], m["close"], m["volume"], m["oi"]) == (98.55, 103.6, 98.55, 99.65, 900, 53)
    out = tmp_path / "options_1min_sec1"
    r = oc.build_from_sec1("NIFTY", tmp_path / "sec1", out)
    assert r == {"days": ["2026-11-17"], "files": 1}
    assert oc.build_from_sec1("NIFTY", tmp_path / "sec1", out)["days"] == []       # once per day
    f = oc.path("NIFTY", date(2026, 11, 17), 25350, "CE", out)
    assert pd.read_csv(f)["high"].max() == 103.6


def test_zerodha_candles_win_over_built_ones(tmp_path):
    store = OptionStore("NIFTY", root=tmp_path / "options")
    store.minute_root = tmp_path / "z" / "NIFTY"
    store.sec1_minute_root = tmp_path / "s" / "NIFTY"
    c = Contract("NIFTY", date(2026, 11, 17), 25350, "CE")
    frame = lambda close: pd.DataFrame({"time": pd.to_datetime(["2026-11-17 10:22"]), "open": [1], "high": [1],  # noqa: E731
                                        "low": [1], "close": [close], "volume": [1], "oi": [1]})
    oc.save(oc.path("NIFTY", c.expiry, 25350, "CE", tmp_path / "s"), frame(99.0))
    assert store.price(c, datetime(2026, 11, 17, 10, 23)) == 99.0
    oc.save(oc.path("NIFTY", c.expiry, 25350, "CE", tmp_path / "z"), frame(100.0))
    store2 = OptionStore("NIFTY", root=tmp_path / "options")
    store2.minute_root, store2.sec1_minute_root = tmp_path / "z" / "NIFTY", tmp_path / "s" / "NIFTY"
    assert store2.price(c, datetime(2026, 11, 17, 10, 23)) == 100.0


def test_strikes_and_expiries_are_listed_from_built_candles_too(tmp_path):
    """30 Oct and 6 Nov: the ATM strike had only candles built from the 1-second recordings, so a 1-minute
    backtest did not list it and sold a strike 300 points away. Built candles now count when listing."""
    store = OptionStore("NIFTY", root=tmp_path / "options")
    store.minute_root = tmp_path / "z" / "NIFTY"
    store.sec1_minute_root = tmp_path / "s" / "NIFTY"
    times = pd.date_range("2026-10-30 09:15", periods=120, freq="1min")
    frame = pd.DataFrame({"time": times, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1, "oi": 1})
    for k in range(store.MIN_CONTRACTS_PER_DAY):
        oc.save(oc.path("NIFTY", date(2026, 11, 3), 23000 + 50 * k, "CE", tmp_path / "s"), frame)
    assert 23000 in store.strikes_on(date(2026, 11, 3), "CE", date(2026, 10, 30))
    assert store.expiries_on(date(2026, 10, 30)) == [date(2026, 11, 3)]
    assert date(2026, 10, 30) in store.real_days()
