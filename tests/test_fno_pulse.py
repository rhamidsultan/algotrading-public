"""Data › F&O pulse: PCR, max pain, OI floors / ceilings, ATM straddle move and VIX band from Zerodha quotes."""
import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest


def _panel(tmp_path, monkeypatch, name="algolab_panel_pulse"):
    monkeypatch.setenv("ALGOLAB_DIR", str(tmp_path))
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parent.parent / "deploy" / "portfolio_page" / "algolab_panel.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CHAIN = [  # strike, CE OI, PE OI, CE price, PE price
    (25800, 10, 90, 260.0, 20.0), (25900, 20, 120, 170.0, 35.0), (26000, 100, 80, 95.0, 70.0),
    (26100, 140, 30, 40.0, 120.0), (26200, 60, 10, 15.0, 210.0)]


def _rows():
    return [{"strike": float(k), "ce_oi": c, "pe_oi": p, "ce_ltp": cl, "pe_ltp": pl} for k, c, p, cl, pl in CHAIN]


def test_pcr_max_pain_walls_straddle(tmp_path, monkeypatch):
    mod = _panel(tmp_path, monkeypatch)
    rows = _rows()
    assert mod.pulse_pcr(rows) == round(330 / 330, 2) and mod.pulse_pcr([{"strike": 1, "ce_oi": 0, "pe_oi": 5}]) is None
    # hand check of max pain: buyers' total payout at each settlement price
    pay = {k: sum(c * max(0, k - s) + p * max(0, s - k) for s, c, p, _, _ in CHAIN) for k, *_ in CHAIN}
    assert mod.max_pain(rows) == min(pay, key=pay.get) == 26000
    floors, ceilings = mod.oi_walls(rows, 25960.0)
    assert [w["strike"] for w in floors] == [25900, 25800] and floors[0]["oi"] == 120
    assert [w["strike"] for w in ceilings] == [26100, 26000, 26200]
    st = mod.atm_straddle(rows, 25960.0)
    assert st["strike"] == 26000 and st["premium"] == 165.0 and st["low"] == 25795.0 and st["high"] == 26125.0
    assert mod.vix_band(14.5) == "Calm" and mod.vix_band(15) == "Moderate" and mod.vix_band(22) == "Elevated"
    assert mod.vix_band(30) == "Fear" and mod.vix_band(None) is None
    s = mod.pulse_summary(list(reversed(rows)), 25960.0, 14.48)
    assert s["max_pain_gap"] == 40.0 and [r["strike"] for r in s["strikes"]] == sorted(r["strike"] for r in rows)
    assert s["ce_oi"] == 330 and s["vix_band"] == "Calm"
    assert mod.max_pain([]) is None and mod.atm_straddle([], 1.0) is None


class _ChainKite:
    access_token = "tok"

    def __init__(self, expiry):
        self.expiry, self.quote_calls = expiry, 0

    def instruments(self, exchange):
        out = []
        for k, *_ in CHAIN + [(24000, 0, 0, 0, 0)]:                    # 24000: outside ±6%, not quoted
            for t in ("CE", "PE"):
                out.append({"name": "NIFTY", "expiry": self.expiry, "strike": float(k), "instrument_type": t,
                            "tradingsymbol": f"NIFTYX{k}{t}"})
        return out if exchange == "NFO" else []

    def quote(self, symbols):
        self.quote_calls += 1
        out = {"NSE:NIFTY 50": {"last_price": 25960.0}, "NSE:INDIA VIX": {"last_price": 14.48}}
        for k, c, p, cl, pl in CHAIN:
            out[f"NFO:NIFTYX{k}CE"] = {"oi": c, "last_price": cl}
            out[f"NFO:NIFTYX{k}PE"] = {"oi": p, "last_price": pl}
        assert "NFO:NIFTYX24000CE" not in symbols
        return {s: out[s] for s in symbols if s in out}


def test_fno_pulse_api_and_page(tmp_path, monkeypatch):
    flask = pytest.importorskip("flask")
    mod = _panel(tmp_path, monkeypatch, "algolab_panel_pulse_api")
    app = flask.Flask("t")
    app.register_blueprint(mod.panel)
    c = app.test_client()
    main = sys.modules["__main__"]
    monkeypatch.setattr(main, "kite", None, raising=False)
    mod._CACHE.clear()
    assert c.get("/api/fno-pulse").status_code == 503                    # no Zerodha login yet
    exp = date.today() + timedelta(days=3)
    k = _ChainKite(exp)
    monkeypatch.setattr(main, "kite", k, raising=False)
    mod._CACHE.clear()
    d = c.get("/api/fno-pulse?u=nifty").get_json()
    assert d["expiry"] == exp.isoformat() and d["expiries"] == [exp.isoformat()]
    assert d["max_pain"] == 26000 and d["pcr"] == 1.0 and d["support"][0]["strike"] == 25900
    assert d["resistance"][0]["strike"] == 26100 and d["vix_band"] == "Calm" and len(d["strikes"]) == 5
    n = k.quote_calls
    c.get("/api/fno-pulse")
    assert k.quote_calls <= n + 1                                          # the chain is kept; only index + VIX again
    assert c.get("/api/fno-pulse?u=XYZ").status_code == 400
    assert c.get("/api/fno-pulse?expiry=2020-01-01").status_code == 400
    page = c.get("/fno-pulse")
    assert page.status_code == 200 and b"F&amp;O pulse" in page.data
    assert ("F&amp;O pulse", "/fno-pulse") in mod.SUBNAV["/market-data"]
