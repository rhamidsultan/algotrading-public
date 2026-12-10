"""Data › Sectors: sector rotation map (RS-Ratio / RS-Momentum against NIFTY) from Zerodha's day candles."""
import importlib.util
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest


def _panel(tmp_path, monkeypatch, name="algolab_panel_sectors"):
    monkeypatch.setenv("ALGOLAB_DIR", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parent.parent / "deploy" / "portfolio_page" / "algolab_panel.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _days(n, start=date(2026, 1, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def test_wma_weights_newest_most(tmp_path, monkeypatch):
    mod = _panel(tmp_path, monkeypatch)
    assert mod._wma([1, 2, 3], 3) == [None, None, (1 * 1 + 2 * 2 + 3 * 3) / 6]
    assert mod._wma([5, 5, 5, 5], 2)[1:] == [5.0, 5.0, 5.0]


def test_quadrants_and_formula(tmp_path, monkeypatch):
    mod = _panel(tmp_path, monkeypatch)
    assert mod._quadrant(101, 101) == "Leading" and mod._quadrant(101, 99) == "Weakening"
    assert mod._quadrant(99, 99) == "Lagging" and mod._quadrant(99, 101) == "Improving"
    days = _days(80)
    bench = {d: 100.0 for d in days}
    flat = {d: 50.0 for d in days}                                  # moves exactly with the benchmark
    ser = mod.rotation_series(flat, bench, 14, 36, 8)
    assert len(ser) == 80 - 35 - 8 and all(abs(r - 100) < 1e-9 and abs(m - 100) < 1e-9 for _, r, m in ser)
    up = {d: 100.0 * 1.01 ** i for i, d in enumerate(days)}          # beats the benchmark every day
    d, r, m = mod.rotation_series(up, bench, 14, 36, 8)[-1]
    assert d == days[-1] and r > 100                                  # strong
    # hand check of the last point
    rs = [100.0 * up[x] / bench[x] for x in days]
    w = lambda xs, n, i: sum(xs[i - n + 1 + j] * (j + 1) for j in range(n)) / (n * (n + 1) / 2)  # noqa: E731
    ratio = lambda i: 100 * w(rs, 14, i) / w(rs, 36, i)              # noqa: E731
    assert abs(r - ratio(79)) < 1e-9 and abs(m - 100 * ratio(79) / ratio(71)) < 1e-9


def test_rotation_map_counts_days_in_quadrant_and_weekly(tmp_path, monkeypatch):
    mod = _panel(tmp_path, monkeypatch)
    days = _days(300)
    bench = {d: 100.0 for d in days}
    # outperforms for 288 days, then drops for 12: ends Weakening or Lagging after a run in Leading
    turn = {d: (100 * 1.004 ** i if i < 288 else 100 * 1.004 ** 288 * 0.99 ** (i - 288)) for i, d in enumerate(days)}
    lead = {d: 100 * 1.003 ** i for i, d in enumerate(days)}
    m = mod.rotation_map({"Turn": turn, "Lead": lead}, bench, "daily", tail=5)
    rows = {r["name"]: r for r in m["sectors"]}
    assert m["as_of"] == days[-1] and m["params"] == {"fast": 14, "slow": 36, "mom": 8}
    assert rows["Lead"]["quadrant"] in ("Leading", "Weakening") and rows["Lead"]["rs"] > 100
    assert rows["Turn"]["quadrant"] in ("Lagging", "Weakening") and rows["Turn"]["mom"] < 100
    assert all(len(r["tail"]) == 5 for r in rows.values())
    assert 1 <= rows["Turn"]["days"] <= 12                            # only since the turn
    assert [r["name"] for r in m["sectors"]][0] == "Lead"              # Leading sorts first
    wk = mod._to_weekly({"2026-12-07": 1, "2026-12-08": 2, "2026-12-11": 3, "2026-12-14": 4})
    assert wk == {"2026-12-11": 3, "2026-12-14": 4}
    mw = mod.rotation_map({"Lead": lead}, bench, "weekly", tail=3)
    assert mw["sectors"] and mw["params"]["slow"] == 15
    assert mod.rotation_map({"Short": {days[0]: 1.0}}, bench)["sectors"] == []   # too little history: left out


class _IdxKite:
    access_token = "tok"

    def __init__(self):
        self.hist = 0

    def instruments(self, exchange):
        names = ["NIFTY 50", "NIFTY IT", "NIFTY AUTO", "NIFTY PVT BANK"]
        return [{"tradingsymbol": n, "instrument_token": 500 + i, "segment": "INDICES"} for i, n in enumerate(names)] + \
               [{"tradingsymbol": "RELIANCE", "instrument_token": 9, "segment": "NSE"}]

    def historical_data(self, token, start, end, interval):
        assert interval == "day"
        self.hist += 1
        growth = {500: 1.0, 501: 1.003, 502: 0.998, 503: 1.0005}[token]
        d0 = datetime(2025, 10, 1)
        return [{"date": d0 + timedelta(days=i), "close": 100 * growth ** i} for i in range(200)]


def test_sectors_api_and_page(tmp_path, monkeypatch):
    flask = pytest.importorskip("flask")
    mod = _panel(tmp_path, monkeypatch, "algolab_panel_sectors_api")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    app = flask.Flask("t")
    app.register_blueprint(mod.panel)
    c = app.test_client()
    main = sys.modules["__main__"]
    monkeypatch.setattr(main, "kite", None, raising=False)
    mod._CACHE.clear()
    r = c.get("/api/sectors")
    assert r.status_code == 503 and "log" in r.get_json()["error"].lower()     # no Zerodha login yet
    k = _IdxKite()
    monkeypatch.setattr(main, "kite", k, raising=False)
    mod._CACHE.clear()
    d = c.get("/api/sectors?tail=4").get_json()
    rows = {s["name"]: s for s in d["sectors"]}
    assert set(rows) == {"IT", "Auto", "Private Bank"} and d["bench"] == "NIFTY"
    assert "Pharma" in d["missing"] and "IT" not in d["missing"]
    assert rows["IT"]["rs"] > 100 and rows["Auto"]["rs"] < 100 and len(rows["IT"]["tail"]) == 4
    calls = k.hist
    c.get("/api/sectors?tail=9")
    assert k.hist == calls                                             # closes are kept, not fetched again
    assert c.get("/api/sectors?tf=hourly").status_code == 400
    assert c.get("/api/sectors?tail=x").status_code == 400
    assert c.get("/api/sectors?tf=weekly").status_code == 200
    page = c.get("/sectors")
    assert page.status_code == 200 and b"Sector rotation" in page.data
    assert ("Sectors", "/sectors") in mod.SUBNAV["/market-data"] and "/sectors" in mod._NAV_PATHS
