"""Staging (deploy/staging.sh, docs/ENVIRONMENTS.md): separate from live, never near Zerodha, marked on every page.
The CI job `staging` runs the script itself on a real server; here are its rules and the code's own guards."""
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "deploy" / "staging.sh").read_text()


def _run(tmp_path, *args, now="60900", mem=4000, **env):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    stubs = {"id": "echo 0", "systemctl": '[ "$1" = is-active ] && exit 3; exit 0', "date": f"echo {now}",
             "awk": f'case "$1" in *MemAvailable*) echo {mem};; *) exec /usr/bin/awk "$@";; esac',
             "useradd": f"touch {tmp_path}/changed", "chown": f"touch {tmp_path}/changed"}
    for name, body in stubs.items():
        (b / name).write_text(f"#!/bin/bash\n{body}\n")
        (b / name).chmod(0o755)
    e = dict(os.environ, PATH=f"{b}:/usr/bin:/bin", STAGING_ROOT=str(tmp_path / "staging"), UNIT_DIR=str(tmp_path),
             SELF_UPDATE_HOME=str(tmp_path / "self"), CADDYFILE=str(tmp_path / "Caddyfile"), **env)
    r = subprocess.run(["bash", str(ROOT / "deploy" / "staging.sh"), *args], env=e, capture_output=True, text=True)
    return r, (tmp_path / "changed").exists() or (tmp_path / "staging").exists()


@pytest.mark.parametrize("now,refused", [("10845", True), ("51540", True), ("10844", False), ("51541", False), ("61200", False)])
def test_a_deploy_refuses_market_hours(tmp_path, now, refused):
    r, changed = _run(tmp_path, "deploy", "main", now=now)
    assert r.returncode == 1 and not changed
    assert ("market is open" in r.stdout) == refused     # outside them it stops later here: no repo is recorded


def test_a_deploy_refuses_low_memory_bad_names_and_live_folders(tmp_path):
    r, changed = _run(tmp_path, "deploy", "main", mem=900)
    assert r.returncode == 1 and "900 MB of memory" in r.stdout and not changed
    for name in ("-x", "a b", "$(id)", ";ls"):
        r, changed = _run(tmp_path, "deploy", name)
        assert r.returncode == 1 and "not a branch name" in r.stdout and not changed


def test_every_service_has_the_same_fence_that_is_proven_first():
    unit = SCRIPT[SCRIPT.index("unit() {"):SCRIPT.index("write_units() {")]
    proof = SCRIPT[SCRIPT.index("prove_fence() {"):SCRIPT.index("unit() {")]
    assert re.search(r"^    fence$", unit, re.M) and "< <(fence)" in proof
    for line in ("IPAddressDeny=any", "IPAddressAllow=localhost", "ProtectSystem=strict", "InaccessiblePaths=-/opt/trader",
                 "InaccessiblePaths=-/opt/algolab"):
        assert line in SCRIPT
    deploy = SCRIPT[SCRIPT.index("deploy() {"):SCRIPT.index("status() {")]
    assert deploy.index("prove_fence") < deploy.index("restart_all")
    start = SCRIPT[SCRIPT.index("    start)"):]
    assert start.index("prove_fence") < start.index("restart_all")


def test_it_never_stops_or_restarts_a_live_service():
    for line in SCRIPT.splitlines():
        if re.search(r"systemctl (enable|disable|stop|start|restart)\b", line):
            assert "$SERVICES" in line or '"$s"' in line, line
    services = re.search(r'^SERVICES="([^"]+)"', SCRIPT, re.M).group(1).split()
    assert all(s.startswith("algolab-staging-") for s in services)
    assert "systemctl enable" not in SCRIPT      # off after a server restart, until the block is proven again


def test_zerodha_is_off_unless_live(monkeypatch):
    from algolab import kite
    monkeypatch.setenv("KITE_API_KEY", "k")
    monkeypatch.setenv("KITE_API_SECRET", "s")
    for env in ("staging", "test", "Staging ", "prod"):
        monkeypatch.setenv("ALGOLAB_ENV", env)
        with pytest.raises(kite.KiteError, match="switched off"):
            kite.load_secrets()
    for env in ("", "live"):
        monkeypatch.setenv("ALGOLAB_ENV", env)
        assert kite.load_secrets()["api_key"] == "k"


def _app(monkeypatch, env):
    pytest.importorskip("flask")
    monkeypatch.setenv("ALGOLAB_ENV", env)
    spec = importlib.util.spec_from_file_location("portfolio_app_env", ROOT / "server" / "portfolio" / "app.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, mod)      # Flask finds the templates folder through it
    spec.loader.exec_module(mod)
    mod.app.secret_key = "t"
    return mod


def test_pages_say_staging_and_live_pages_are_unchanged(monkeypatch):
    page = _app(monkeypatch, "staging").app.test_client().get("/signin").get_data(as_text=True)
    assert page.count("STAGING · no real orders") == 1
    for env in ("", "live"):
        assert "no real orders" not in _app(monkeypatch, env).app.test_client().get("/signin").get_data(as_text=True)


def test_studio_says_staging(monkeypatch):
    pytest.importorskip("flask")
    from studio.app import create_app
    client = create_app(auth=lambda cookie: {"user": "a", "owner": True}).test_client()
    client.set_cookie("session", "x")
    assert "no real orders" not in client.get("/studio/").get_data(as_text=True)
    monkeypatch.setenv("ALGOLAB_ENV", "staging")
    assert "STAGING · no real orders" in client.get("/studio/").get_data(as_text=True)


def test_a_staging_dashboard_with_a_zerodha_key_does_not_start(tmp_path, monkeypatch):
    mod = _app(monkeypatch, "staging")
    cfg = {"dashboard_user": "a", "dashboard_password": "b", "port": 1, "api_key": "real", "api_secret": ""}
    monkeypatch.setattr(mod, "BASE", tmp_path)
    monkeypatch.setattr(mod, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(sys, "argv", ["app.py"])
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    monkeypatch.delenv("KITE_API_SECRET", raising=False)
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    with pytest.raises(SystemExit, match="must not hold a Zerodha key"):
        mod.main()
    (tmp_path / "config.json").write_text(json.dumps(dict(cfg, api_key="")))
    (tmp_path / "token.json").write_text("{}")
    with pytest.raises(SystemExit, match="must not hold a Zerodha key"):
        mod.main()


def test_error_pages_say_staging_too(monkeypatch):
    mod = _app(monkeypatch, "staging")
    from werkzeug.exceptions import NotFound
    with mod.app.test_request_context("/no-such-page"):
        page = mod.environment_badge(mod.app.make_response(NotFound().get_response())).get_data(as_text=True)
    assert "<body" not in page and page.count("STAGING · no real orders") == 1


def test_nothing_runs_when_a_start_cannot_prove_the_block():
    start = SCRIPT[SCRIPT.index("    start)"):]
    assert re.search(r"prove_fence \|\| \{ all_off; die", start)
    assert "$SERVICES" in SCRIPT[SCRIPT.index("all_off() {"):].splitlines()[0]
