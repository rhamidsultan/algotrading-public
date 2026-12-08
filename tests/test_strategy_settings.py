"""Algo Studio › Strategies › Settings (8 Dec 2026): the default strategy (picked first on every page), archive and
restore, delete (strategies made in Strategy Developer only) and each strategy's own default settings, read by the
dashboard's pages too."""
import json

import pytest

from test_defined_risk import _panel
from test_strategies_page import VIEWER, _studio


def _dash(tmp_path, monkeypatch):
    flask = pytest.importorskip("flask")
    mod = _panel(tmp_path, monkeypatch)
    app = flask.Flask("t")
    app.register_blueprint(mod.panel)
    return mod, app.test_client()


def test_default_strategy_and_archive(tmp_path, monkeypatch):
    c = _studio(tmp_path, monkeypatch)
    assert c.post("/studio/api/strategies/iron_fly/default", json={"on": True}).status_code == 200
    lst = c.get("/studio/api/strategies").get_json()["strategies"]
    assert lst[0]["name"] == "iron_fly" and lst[0]["is_default"] and sum(s["is_default"] for s in lst) == 1
    assert c.post("/studio/api/strategies/short_straddle/default", json={"on": True}).status_code == 200   # only one
    lst = {s["name"]: s for s in c.get("/studio/api/strategies").get_json()["strategies"]}
    assert lst["short_straddle"]["is_default"] and not lst["iron_fly"]["is_default"]
    assert c.post("/studio/api/strategies/nope/default", json={"on": True}).status_code == 404

    # the dashboard's pages: default first and flagged, archived flagged (the pickers leave those out)
    mod, d = _dash(tmp_path, monkeypatch)
    assert c.post("/studio/api/strategies/iron_fly/archive", json={"on": True}).status_code == 200
    cat = d.get("/api/paper").get_json()["catalog"]
    assert cat[0]["name"] == "short_straddle" and cat[0]["is_default"]
    assert {x["name"]: x for x in cat}["iron_fly"]["archived"] is True
    assert {x["name"]: x for x in d.get("/api/backtest-runner").get_json()["strategies"]}["iron_fly"]["archived"] is True
    # archiving the default clears it; an archived strategy cannot be the default
    assert c.post("/studio/api/strategies/short_straddle/archive", json={"on": True}).status_code == 200
    assert not any(x["is_default"] for x in d.get("/api/paper").get_json()["catalog"])
    assert c.post("/studio/api/strategies/short_straddle/default", json={"on": True}).status_code == 400
    assert c.post("/studio/api/strategies/short_straddle/archive", json={"on": False}).status_code == 200
    assert not {x["name"]: x for x in d.get("/api/paper").get_json()["catalog"]}["short_straddle"]["archived"]
    # a running session: not archived
    s = tmp_path / "runtime" / "sessions" / "short_straddle"
    s.mkdir(parents=True)
    (s / "desired.json").write_text(json.dumps({"strategy": "short_straddle", "feed": "sim"}))
    r = c.post("/studio/api/strategies/short_straddle/archive", json={"on": True})
    assert r.status_code == 400 and "stop it first" in r.get_json()["error"]
    # a viewer may look, not change
    assert _studio(tmp_path, monkeypatch, who=VIEWER).post("/studio/api/strategies/iron_fly/default", json={}).status_code == 403


def test_default_settings_reach_every_page(tmp_path, monkeypatch):
    c = _studio(tmp_path, monkeypatch)
    cat = c.get("/studio/api/strategies/short_straddle").get_json()["catalog"]
    code = {p["key"]: p["code_default"] for p in cat["params"]}
    r = c.post("/studio/api/strategies/short_straddle/defaults",
               json={"params": {**code, "lots": "3", "risk.stops": "framework", "bogus": 1}})
    assert r.status_code == 200 and r.get_json()["saved"] == {"lots": 3, "risk.stops": "framework"}   # only what differs
    assert c.post("/studio/api/strategies/short_straddle/defaults", json={"params": {"lots": "x"}}).status_code == 400
    p = {x["key"]: x for x in c.get("/studio/api/strategies/short_straddle").get_json()["catalog"]["params"]}
    assert p["lots"]["default"] == 3 and p["lots"]["code_default"] == code["lots"] and p["risk.stops"]["default"] == "framework"
    # Orders & stops share the file the Backtest page saves; the strategy's own settings are in strategy_prefs.json
    rt = tmp_path / "runtime"
    assert json.loads((rt / "risk_defaults.json").read_text())["short_straddle"] == {"stops": "framework"}
    assert json.loads((rt / "strategy_prefs.json").read_text())["params"]["short_straddle"] == {"lots": 3}
    mod, d = _dash(tmp_path, monkeypatch)
    dp = {x["key"]: x for x in {x["name"]: x for x in d.get("/api/paper").get_json()["catalog"]}["short_straddle"]["params"]}
    assert dp["lots"]["default"] == 3 and dp["risk.stops"]["default"] == "framework"
    # back to the code's defaults
    assert c.post("/studio/api/strategies/short_straddle/defaults", json={"reset": True}).get_json()["saved"] == {}
    p = {x["key"]: x for x in c.get("/studio/api/strategies/short_straddle").get_json()["catalog"]["params"]}
    assert p["lots"]["default"] == code["lots"] and p["risk.stops"]["default"] == code["risk.stops"]
    assert "short_straddle" not in json.loads((rt / "risk_defaults.json").read_text())


def test_delete_only_strategies_made_in_studio(tmp_path, monkeypatch):
    monkeypatch.setenv("BUILT_STRATEGIES", str(tmp_path / "built"))
    c = _studio(tmp_path, monkeypatch)
    r = c.post("/studio/api/strategies/short_straddle/delete", json={})
    assert r.status_code == 400 and "archive it instead" in r.get_json()["error"]
    spec = {**c.get("/studio/api/builder").get_json()["templates"]["strangle"], "title": "Wide strangle"}
    assert c.post("/studio/api/built", json={"spec": spec}).get_json()["name"] == "b_wide_strangle"
    c.post("/studio/api/strategies/b_wide_strangle/default", json={"on": True})
    c.post("/studio/api/presets", json={"strategy": "b_wide_strangle", "name": "P1", "params": {}})
    d = tmp_path / "runtime" / "sessions" / "b_wide_strangle"
    d.mkdir(parents=True)
    (d / "desired.json").write_text(json.dumps({"strategy": "b_wide_strangle", "feed": "sim"}))
    assert c.post("/studio/api/strategies/b_wide_strangle/delete", json={}).status_code == 400           # running
    (d / "desired.json").unlink()
    assert c.post("/studio/api/strategies/b_wide_strangle/delete", json={}).status_code == 200
    names = [s["name"] for s in c.get("/studio/api/strategies").get_json()["strategies"]]
    assert "b_wide_strangle" not in names
    prefs = json.loads((tmp_path / "runtime" / "strategy_prefs.json").read_text())
    assert prefs["default"] is None
    assert "b_wide_strangle" not in json.loads((tmp_path / "runtime" / "presets.json").read_text())
    assert c.post("/studio/api/strategies/b_wide_strangle/delete", json={}).status_code == 404


def test_pages_pick_the_default_and_hide_archived(tmp_path, monkeypatch):
    c = _studio(tmp_path, monkeypatch)
    js = c.get("/studio/static/app.js").get_data(as_text=True)
    assert '["settings", "Settings"]' in js and "function settingsTab" in js and "/default`" in js and "/archive`" in js
    assert "/defaults`" in js and "/delete`" in js and '"Archived"' in js
    mod, d = _dash(tmp_path, monkeypatch)
    for path in ("/paper/new", "/live/new", "/backtests/run", "/backtests/sweep", "/paper"):
        page = d.get(path).get_data(as_text=True)
        assert "is_default" in page and "archived" in page, path
    page = d.get("/paper/new").get_data(as_text=True)
    assert "function pickable" in page and "function firstPick" in page


def test_saved_defaults_reach_backtests_and_sweeps(tmp_path, monkeypatch):
    """Review of #44: the runner dropped a value equal to the (saved) default, so the engine used the code's."""
    c = _studio(tmp_path, monkeypatch)
    assert c.post("/studio/api/strategies/short_straddle/defaults", json={"params": {"lots": 3}}).status_code == 200
    monkeypatch.setenv("BACKTESTS_STORE", str(tmp_path / "store"))
    mod, d = _dash(tmp_path, monkeypatch)
    spot = tmp_path / "data" / "spot"
    spot.mkdir(parents=True)
    (spot / "NIFTY_minute.csv").write_text("datetime,open,high,low,close,vix\n2025-01-01 09:15:00,1,1,1,1,1\n2026-10-16 15:29:00,1,1,1,1,1\n")
    code = {p["key"]: p["code_default"] for p in {x["name"]: x for x in d.get("/api/backtest-runner").get_json()["strategies"]}["short_straddle"]["params"]}
    body = {"strategy": "short_straddle", "dataset": "NIFTY_minute", "from": "2025-01-01", "to": "2025-03-01"}
    job = d.post("/api/backtest-runner", json={**body, "params": {"lots": 3}}).get_json()["job"]
    assert job["params"]["lots"] == 3                                   # the saved default is sent to the engine
    job = d.post("/api/backtest-runner", json={**body, "params": {"lots": code["lots"]}}).get_json()["job"]
    assert "lots" not in job["params"]                                  # the code's own default: the engine's fallback


def test_partial_defaults_keep_the_rest_and_owner_only(tmp_path, monkeypatch):
    c = _studio(tmp_path, monkeypatch)
    c.post("/studio/api/strategies/short_straddle/defaults", json={"params": {"lots": 3, "risk.stops": "framework"}})
    saved = c.post("/studio/api/strategies/short_straddle/defaults", json={"params": {"stop_loss_pct": 50}}).get_json()["saved"]
    assert saved == {"lots": 3, "risk.stops": "framework", "stop_loss_pct": 50.0}       # nothing else reset
    # a login with Algo Lab "use" (not the owner): may look and delete what Strategy Developer made, not change these
    from studio.app import create_app
    user = create_app(auth=lambda cookie: {"user": "ali", "owner": False, "access": {"backtests": "use"}}).test_client()
    user.set_cookie("session", "x", domain="localhost")
    for path, body in (("defaults", {"params": {"risk.order_type": "market"}}), ("default", {"on": True}), ("archive", {"on": True})):
        r = user.post(f"/studio/api/strategies/short_straddle/{path}", json=body)
        assert r.status_code == 403 and "owner" in r.get_json()["error"], path
    assert json.loads((tmp_path / "runtime" / "risk_defaults.json").read_text())["short_straddle"] == {"stops": "framework"}


def test_broken_prefs_file_is_ignored(tmp_path, monkeypatch):
    c = _studio(tmp_path, monkeypatch)
    (tmp_path / "runtime" / "strategy_prefs.json").write_text(json.dumps({"params": "x", "archived": 5, "default": 7}))
    assert c.get("/studio/api/strategies").status_code == 200
    mod, d = _dash(tmp_path, monkeypatch)
    cat = d.get("/api/paper").get_json()["catalog"]
    assert cat and not any(x["archived"] or x["is_default"] for x in cat)
    (tmp_path / "runtime" / "strategy_prefs.json").write_text("not json")
    assert c.get("/studio/api/strategies").status_code == 200 and d.get("/api/paper").status_code == 200


def test_archived_strategy_sessions_can_still_be_edited_and_copied(tmp_path, monkeypatch):
    mod, d = _dash(tmp_path, monkeypatch)
    page = d.get("/paper/new").get_data(as_text=True)
    fn = page[page.index("function pickable"):page.index("function pickable") + 400]
    assert 'q.get("edit") || q.get("copy")' in fn and "x.strategy" in fn          # the session's strategy is kept
    assert "Every strategy is archived" in page
    assert "Every strategy is archived" in d.get("/backtests/sweep").get_data(as_text=True)
    assert "code_default ?? p.default" in d.get("/paper").get_data(as_text=True)   # chips: changed from the code's defaults
