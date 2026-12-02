"""2 Dec 2026: Rename and Edit on a session's card. Rename is at once (no restart); Edit changes the settings of the
same session: a running one restarts with them (positions kept, not a Resume), a stopped one keeps them for its next
Resume and is not started."""
import json

from test_recheck_archive import _app as _app0
from test_recheck_archive import _sess


def _app(tmp_path, monkeypatch):
    mod, c = _app0(tmp_path, monkeypatch)
    mod.RT.mkdir(parents=True, exist_ok=True)
    (mod.RT / "strategies.json").write_text(json.dumps([
        {"name": n, "title": n, "live_ready": True, "params": [{"key": "leg_stop_pct", "label": "Leg stop %", "default": 30,
                                                                  "type": "int"}]} for n in ("intraday_strangle", "iron_fly")]))
    return mod, c


def test_rename_a_running_and_a_stopped_session(tmp_path, monkeypatch):
    mod, c = _app(tmp_path, monkeypatch)
    _sess(mod, "r-1", True, mode="paper")
    _sess(mod, "s-1", False, mode="paper")
    assert c.post("/api/paper/rename", json={"id": "r-1", "label": "  target   15 "}).get_json()["label"] == "target 15"
    assert json.loads((mod.SESS / "r-1" / "desired.json").read_text())["label"] == "target 15"
    assert json.loads((mod.SESS / "r-1" / "state.json").read_text())["label"] == "target 15"
    c.post("/api/paper/rename", json={"id": "s-1", "label": "old run"})
    s = {x["id"]: x for x in c.get("/api/paper?kind=paper").get_json()["sessions"]}
    assert s["s-1"]["label"] == "old run" and s["r-1"]["label"] == "target 15"
    assert not (mod.SESS / "s-1" / "desired.json").exists()                      # renaming does not start it
    c.post("/api/paper/rename", json={"id": "r-1", "label": ""})                   # cleared: back to its id
    assert "label" not in json.loads((mod.SESS / "r-1" / "desired.json").read_text())
    assert c.post("/api/paper/rename", json={"id": "nope", "label": "x"}).status_code == 404


def _edit(c, sid, **kw):
    body = {"id": sid, "edit": True, "strategy": "intraday_strangle", "feed": "kite", "mode": "paper",
            "params": {"leg_stop_pct": 55}, "label": "tighter"}
    body.update(kw)
    return c.post("/api/paper/start", json=body)


def test_edit_a_stopped_session_saves_for_resume_without_starting(tmp_path, monkeypatch):
    mod, c = _app(tmp_path, monkeypatch)
    _sess(mod, "s-1", False, mode="paper")
    j = _edit(c, "s-1").get_json()
    assert j["saved"] and j["id"] == "s-1"
    st = json.loads((mod.SESS / "s-1" / "state.json").read_text())
    assert st["params"]["leg_stop_pct"] == 55 and st["label"] == "tighter"
    assert not (mod.SESS / "s-1" / "desired.json").exists()                      # not started


def test_edit_a_running_session_applies_without_a_resume(tmp_path, monkeypatch):
    mod, c = _app(tmp_path, monkeypatch)
    _sess(mod, "r-1", True, mode="paper")
    j = _edit(c, "r-1").get_json()
    assert j["ok"] and not j.get("saved")
    want = json.loads((mod.SESS / "r-1" / "desired.json").read_text())
    assert want["params"]["leg_stop_pct"] == 55 and want["label"] == "tighter"
    assert "resumed" not in want                                                # not a Resume: no fresh cycle
    # a Resume (no edit) still marks itself
    c.post("/api/paper/start", json={"id": "r-1", "strategy": "intraday_strangle", "feed": "kite", "mode": "paper",
                                     "params": {}})
    assert "resumed" in json.loads((mod.SESS / "r-1" / "desired.json").read_text())


def test_edit_keeps_the_strategy_and_mode(tmp_path, monkeypatch):
    mod, c = _app(tmp_path, monkeypatch)
    _sess(mod, "s-1", False, mode="paper")
    assert _edit(c, "s-1", strategy="iron_fly").status_code == 400
    _sess(mod, "l-1", False)                                                      # a LIVE session
    r = _edit(c, "l-1", live={"max_lots": 1, "daily_loss_limit": 4000}, mode="live")
    assert r.status_code == 400 and "LIVE" in r.get_json()["error"]               # typed LIVE needed
    r = _edit(c, "l-1", live={"max_lots": 2, "daily_loss_limit": 4000}, mode="live", confirm="LIVE")
    assert r.get_json()["saved"]
    assert json.loads((mod.SESS / "l-1" / "state.json").read_text())["live"]["max_lots"] == 2


def test_the_page_offers_rename_and_edit(tmp_path, monkeypatch):
    mod, c = _app(tmp_path, monkeypatch)
    page = c.get("/paper").get_data(as_text=True)
    assert 'data-act="rename"' in page and 'data-act="edit"' in page and "/api/paper/rename" in page
    page = c.get("/paper/new").get_data(as_text=True)
    assert "function editInit(x)" in page and "edit: true" in page


def test_the_engine_takes_a_new_name_without_a_restart():
    from algolab import paper
    m = type("M", (), {"want": {"params": {"a": 1}, "feed": "kite", "mode": "paper", "label": "old"},
                       "close": lambda self: (_ for _ in ()).throw(AssertionError("restarted")), "bars": 0})()
    g = paper.Group.__new__(paper.Group)
    g.members, g.max_bars, g.feed, g.fresh, g.cfg = {"s": m}, None, None, False, {}
    g.wanted = lambda: {"s": {"params": {"a": 1}, "feed": "kite", "mode": "paper", "label": "new"}}
    g.sync()
    assert g.members["s"] is m and m.want["label"] == "new"
