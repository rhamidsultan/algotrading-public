"""The test cases T1-T35 of the change "staging-environment", in the order of its case list.

deploy/staging.sh runs here for real, in a temporary folder and as an ordinary user: the commands that need a server
(systemctl, systemd-run, sudo, caddy, the clock ...) are small stand-ins placed first in PATH. The stand-in systemctl
really starts the programs. What only a real systemd can show (the block itself, the memory and processor limits) is
the CI job `staging` or a check by hand; those cases say so and are not scripted here."""
import http.cookiejar
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
LIVE = ("trader-app", "trader-auth", "algolab-paper", "algolab-studio")
STAGING = ("algolab-staging-web", "algolab-staging-paper", "algolab-staging-studio")
SUNDAY = datetime(2026, 12, 27, 12, 0, tzinfo=IST)
CADDY = "203-0-113-10.sslip.io {\n    reverse_proxy 127.0.0.1:5010\n}\n"

STUBS = {
    "id": "echo 0",
    "sudo": 'while [ $# -gt 0 ]; do case "$1" in -H) shift;; -u) shift 2;; *) break;; esac; done; exec "$@"',
    "useradd": "exit 0", "chown": "exit 0", "journalctl": "exit 0",
    "date": 'exec /usr/bin/date -d "@$(cat $BOX/now)" "$@"',
    "awk": 'case "$1" in *MemAvailable*) cat $BOX/mem;; *) exec /usr/bin/awk "$@";; esac',
    "df": 'printf "head\\nfs 1 1 %s 1%% /\\n" "$(cat $BOX/disk)"',
    "seq": "/usr/bin/seq 1 $(cat $BOX/tries)", "sleep": "exec /usr/bin/sleep 0.25",
    "getent": "exit 0",
    "curl": "exit $(cat $BOX/host_curl)",
    "caddy": 'echo "caddy $*" >> $BOX/calls; exit $(cat $BOX/caddy_validate)',
    # the proof runs `true`, then `curl`, under the limits
    "systemd-run": 'echo "systemd-run $*" >> $BOX/calls; case "$*" in *curl*) exit $(cat $BOX/fence_curl);; *) exit $(cat $BOX/fence_true);; esac',
    "python3": """if [ "$1 $2" = "-m venv" ]; then
  mkdir -p "$3/bin"
  printf '#!/bin/bash\\nexec "%s" "$@"\\n' "$REAL_PY" > "$3/bin/python"
  printf '#!/bin/bash\\n[ ! -f "%s/pip_hook" ] || . "%s/pip_hook"\\n' "$BOX" "$BOX" > "$3/bin/pip"
  chmod +x "$3/bin/python" "$3/bin/pip"; exit 0
fi
exec "$REAL_PY" "$@" """,
    "systemctl": r"""echo "systemctl $*" >> $BOX/calls
now=0; q=0; a=()
for x in "$@"; do case "$x" in --now) now=1;; -q|--quiet) q=1;; --value) ;; -p) ;; MainPID|MemoryCurrent) ;; *) a+=("$x");; esac; done
c=${a[0]}; u=("${a[@]:1}")
halt() { [ -f $BOX/run/$1 ] || return 0; kill -9 -- -$(cat $BOX/run/$1) 2>/dev/null; rm -f $BOX/run/$1; }
case $c in
  restart|start) for s in "${u[@]}"; do halt $s; f=$BOX/units/$s.service
      wd=$(sed -n 's/^WorkingDirectory=//p' $f); ex=$(sed -n 's/^ExecStart=//p' $f)
      mapfile -t en < <(sed -n 's/^Environment=//p' $f)
      cd $wd; setsid env -i PATH=/usr/bin:/bin HOME=$BOX "${en[@]}" $ex > $BOX/run/$s.log 2>&1 < /dev/null 9>&- &
      echo $! > $BOX/run/$s; cd /; done;;
  enable) for s in "${u[@]}"; do touch $BOX/enabled/$s; done;;
  disable) for s in "${u[@]}"; do rm -f $BOX/enabled/$s; [ $now = 0 ] || halt $s; done;;
  stop) for s in "${u[@]}"; do halt $s; done;;
  is-active) if [ -f $BOX/run/${u[0]} ] && kill -0 $(cat $BOX/run/${u[0]}) 2>/dev/null && ! grep -q '^State:.Z' /proc/$(cat $BOX/run/${u[0]})/status
      then [ $q = 1 ] || echo active; else [ $q = 1 ] || echo inactive; exit 3; fi;;
  show) cat $BOX/live/${u[0]} 2>/dev/null || echo 0;;
  reload) exit $(cat $BOX/caddy_reload);;
esac
exit 0""",
}

# ---- a tiny Algo Lab, so a deploy takes a second: a dashboard with a sign-in, an engine, a Studio ----------------
WEB = '''import http.server, json, os, sys, urllib.parse
from pathlib import Path
# ALGOLAB_ENV
MARK, MODE = "@MARK@", "@MODE@"
cfg = json.loads(Path("config.json").read_text())
class H(http.server.BaseHTTPRequestHandler):
    def out(self, code, body, cookie=None, to=None):
        self.send_response(code)
        if cookie: self.send_header("Set-Cookie", cookie)
        if to: self.send_header("Location", to)
        self.end_headers(); self.wfile.write(body.encode())
    def do_GET(self):
        if self.path == "/signin": return self.out(200, "STAGING")
        if "session=ok" not in (self.headers.get("Cookie") or ""): return self.out(303, "", to="/signin")
        if MODE == "500": return self.out(500, "oops")
        self.out(200, "STAGING " + MARK + json.dumps({"x": 1}) if not self.path.startswith("/api/") else '{"catalog": []}')
    def do_POST(self):
        f = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        ok = f["username"][0] == cfg["dashboard_user"] and f["password"][0] == cfg["dashboard_password"]
        self.out(303 if ok else 401, "", cookie="session=ok" if ok else None, to="/" if ok else None)
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(("127.0.0.1", cfg["port"]), H).serve_forever()
'''
ENGINE = '''import time, os
MARK, MODE = "@MARK@", "@MODE@"
if MODE == "crash": raise SystemExit("broken engine")
if MODE == "crash-later": time.sleep(2.5); raise SystemExit("broken engine")
while True: time.sleep(1)
'''
STUDIO = '''import http.server, os
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self): self.send_response(401); self.end_headers()
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", int(os.environ["STUDIO_PORT"])), H).serve_forever()
'''


def _free_ports(n):
    socks = [socket.socket() for _ in range(n)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


def _git(repo, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(repo), *a],
                          check=True, capture_output=True, text=True).stdout.strip()


class Server:
    """A server with live running on it, and the Mac's launcher beside it."""

    def __init__(self, box: Path):
        self.box, self.root, self.repo = box, box / "opt" / "staging", box / "repo"
        for d in ("bin", "run", "units", "enabled", "live", "self", "opt", "mac/deploy"):
            (box / d).mkdir(parents=True)
        for name, body in STUBS.items():
            (box / "bin" / name).write_text(f"#!/bin/bash\n{body}\n")
            (box / "bin" / name).chmod(0o755)
        (box / "bin" / "ssh").write_text('#!/bin/bash\nexec bash -c "${@: -1}"\n')
        (box / "bin" / "ssh").chmod(0o755)
        self.set(now=int(SUNDAY.timestamp()), mem=2000, disk=5000, host_curl=0, fence_true=0, fence_curl=7, tries=12,
                 caddy_validate=0, caddy_reload=0, calls="")
        for n, s in enumerate(LIVE):
            (box / "live" / s).write_text(f"{100 + n}\n")
            (box / "units" / f"{s}.service").write_text("[Service]\nExecStart=/live\n")
        self.caddy = box / "Caddyfile"
        self.caddy.write_text(CADDY)
        self.web, self.studio = _free_ports(2)
        for f in ("staging.sh", "staging.command", "server_login.sh"):
            s = (ROOT / "deploy" / f).read_text()
            if f == "staging.sh":
                assert "WEB_PORT=5110" in s and "STUDIO_PORT=8120" in s
                s = s.replace("WEB_PORT=5110", f"WEB_PORT={self.web}").replace("STUDIO_PORT=8120", f"STUDIO_PORT={self.studio}")
            (box / "mac/deploy" / f).write_text(s)
        self.env = {"PATH": f"{box}/bin:/usr/bin:/bin", "HOME": str(box), "BOX": str(box), "REAL_PY": sys.executable,
                    "STAGING_ROOT": str(self.root), "UNIT_DIR": str(box / "units"), "CADDYFILE": str(self.caddy),
                    "SELF_UPDATE_HOME": str(box / "self"), "STAGING_REPO": str(self.repo), "TZ": "UTC",
                    "ALGO_HOST": "ubuntu@203.0.113.10", "KITE_API_KEY": "LIVEKEY1", "KITE_API_SECRET": "LIVESECRET1"}

    def set(self, **k):
        for name, v in k.items():
            (self.box / name).write_text(str(v))

    # ---- branches
    def branch(self, name="main", web="ok", engine="ok", real=False) -> str:
        r = self.repo
        if not (r / ".git").exists():
            r.mkdir(exist_ok=True)
            _git(r, "init", "-q")
        if real:
            for f in subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True).stdout.split("\n"):
                if f and not f.startswith("tests/") and (ROOT / f).is_file():
                    (r / f).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(ROOT / f, r / f)
        else:
            self.n = getattr(self, "n", 0) + 1
            fill = lambda s, mode: s.replace("@MARK@", f"v{self.n}").replace("@MODE@", mode)  # noqa: E731
            files = {"run.py": fill(ENGINE, engine), "config.yaml": "alerts: {trader_config: /opt/trader/config.json}\n",
                     "algolab/kite.py": "# ALGOLAB_ENV\n", "studio/__init__.py": "", "studio/__main__.py": STUDIO,
                     "server/portfolio/app.py": fill(WEB, web), "server/portfolio/templates/a.html": "",
                     "server/portfolio/config.example.json": (ROOT / "server/portfolio/config.example.json").read_text(),
                     "server/portfolio/requirements.txt": "", "requirements-server.txt": "", "data/spot/a.csv": "x"}
            files |= {f"deploy/portfolio_page/{p}_panel.py": "" for p in ("algolab", "pwa", "users")}
            for f, s in files.items():
                (r / f).parent.mkdir(parents=True, exist_ok=True)
                (r / f).write_text(s)
        _git(r, "add", "-A")
        _git(r, "commit", "-q", "--allow-empty", "-m", "x")
        _git(r, "branch", "-f", name) if _git(r, "branch", "--show-current") != name else None
        return _git(r, "rev-parse", "HEAD")

    # ---- commands
    def run(self, *args, **env):
        return subprocess.run(["bash", str(self.box / "mac/deploy/staging.sh"), *args], env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)

    def popen(self, *args, **k):
        return subprocess.Popen(["bash", str(self.box / "mac/deploy/staging.sh"), *args], env=self.env,
                                text=True, start_new_session=True, **k)

    def mac(self, *args):
        return subprocess.run(["bash", str(self.box / "mac/deploy/staging.command"), *args], env=self.env,
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)

    # ---- what is there
    def commit(self):
        cur = self.root / "current"
        return (cur / "engine/.deployed_commit").read_text().strip() if cur.is_symlink() else None

    def procs(self) -> dict:
        """Every process that belongs to staging, found by its environment: {service part: how many}."""
        out = {}
        for p in Path("/proc").iterdir():
            if not p.name.isdigit():
                continue
            try:
                env, cmd = (p / "environ").read_bytes(), (p / "cmdline").read_bytes().replace(b"\0", b" ").decode()
            except OSError:
                continue
            if f"ALGOLAB_DIR={self.root}/".encode() in env and cmd:
                kind = next((k for k in ("app.py", "paper-service", "studio") if k in cmd), cmd)
                out[kind] = out.get(kind, 0) + 1
        return out

    def password(self):
        return json.loads((self.root / "state/config.json").read_text())["dashboard_password"]

    def signed_in(self, password=None):
        b = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        b.open(f"http://127.0.0.1:{self.web}/signin", urllib.parse.urlencode(
            {"username": "admin", "password": password or self.password()}).encode(), timeout=20)
        return b

    def page(self, path="/", browser=None):
        with (browser or self.signed_in()).open(f"http://127.0.0.1:{self.web}{path}", timeout=20) as r:
            return r.status, r.read().decode("utf-8", "replace")

    def tree(self):
        return {str(p.relative_to(self.root)): (os.readlink(p) if p.is_symlink() else p.stat().st_mtime_ns)
                for p in sorted(self.root.rglob("*")) if "/state/" not in str(p)}

    def live_untouched(self):
        """No command of the script names a live program except to read its state; live's units and address are as before."""
        for line in (self.box / "calls").read_text().splitlines():
            w = line.split()
            if w[0] != "systemctl" or w[1] in ("show", "is-active", "daemon-reload"):
                continue
            named = [x for x in w[2:] if not x.startswith("-")]
            assert (w[1], named) == ("reload", ["caddy"]) or (named and all(x in STAGING for x in named)), line
        for s in LIVE:
            assert (self.box / "units" / f"{s}.service").read_text() == "[Service]\nExecStart=/live\n"
        assert self.caddy.read_text().startswith(CADDY)
        return True

    def close(self):
        for f in (self.box / "run").glob("*"):
            if f.suffix != ".log":
                try:
                    os.killpg(int(f.read_text()), signal.SIGKILL)
                except (OSError, ValueError):
                    pass


ALL = {"app.py": 1, "paper-service": 1, "studio": 1}


@pytest.fixture
def srv(tmp_path):
    s = Server(tmp_path / "box")
    yield s
    s.close()


def _at(srv, y, mo, d, h, mi, s=0):
    srv.set(now=int(datetime(y, mo, d, h, mi, s, tzinfo=IST).timestamp()))


# ---- R1 ----------------------------------------------------------------------------------------------------------
def test_T1_T3_T4_the_launcher_puts_a_branch_and_its_later_commit_on_staging(srv):
    first = srv.branch("feature/x")
    r = srv.mac("feature/x")
    assert r.returncode == 0, r.stdout + r.stderr
    assert srv.commit() == first and srv.procs() == ALL
    assert "https://staging.203-0-113-10.sslip.io/" in r.stdout and f"admin / {srv.password()}" in r.stdout
    assert srv.page()[0] == 200
    assert "staging.203-0-113-10.sslip.io {" in srv.caddy.read_text() and str(srv.web) in srv.caddy.read_text()
    second = srv.branch("feature/x")                                              # T3: the branch moved
    assert srv.mac("feature/x").returncode == 0
    assert srv.commit() == second != first and srv.procs() == ALL
    assert srv.caddy.read_text().count("staging.203-0-113-10.sslip.io {") == 1     # not a second address
    assert srv.live_untouched()
    # T4: live's key is nowhere in staging's files, services or running programs
    for p in [*srv.root.rglob("*"), *(srv.box / "units").glob("algolab-staging*")]:
        if p.is_file():
            assert b"LIVEKEY1" not in p.read_bytes() and b"LIVESECRET1" not in p.read_bytes(), p
    for s in STAGING:
        assert b"LIVE" not in Path(f"/proc/{(srv.box / 'run' / s).read_text().strip()}/environ").read_bytes()
    cfg = json.loads((srv.root / "state/config.json").read_text())
    assert not cfg["api_key"] and not cfg["api_secret"] and not list(srv.root.rglob("secrets.yaml"))


def test_T2_a_branch_that_is_not_on_github_changes_nothing(srv):
    old = srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    pids = srv.box.joinpath("run", STAGING[0]).read_text()
    r = srv.run("deploy", "no-such-branch")
    assert r.returncode != 0 and srv.commit() == old and srv.procs() == ALL
    assert srv.box.joinpath("run", STAGING[0]).read_text() == pids and srv.live_untouched()


# ---- R2 ----------------------------------------------------------------------------------------------------------
@pytest.fixture
def recorder(monkeypatch):
    """The network, replaced: remembers every address asked for and lets nothing out."""
    asked = []

    def no(*a, **k):
        asked.append(a)
        raise OSError("no network in this test")
    monkeypatch.setattr(socket, "getaddrinfo", no)
    monkeypatch.setattr(socket.socket, "connect", no)
    monkeypatch.setenv("ALGOLAB_ENV", "staging")
    monkeypatch.setenv("KITE_API_KEY", "fakekey")
    monkeypatch.setenv("KITE_API_SECRET", "fakesecret")
    return asked


def test_T5_the_engine_refuses_every_zerodha_call_even_with_a_key_and_a_login(recorder, tmp_path, monkeypatch):
    pytest.importorskip("kiteconnect")
    from algolab import kite
    from algolab.config import ist_now
    monkeypatch.setattr(kite, "SESSION_FILE", tmp_path / "s.json")
    (tmp_path / "s.json").write_text(json.dumps({"access_token": "faketoken", "date": ist_now().date().isoformat()}))
    assert kite.session_info()["access_token"] == "faketoken"        # the fake login is really there
    calls = {"login": lambda: kite.complete_login("request"), "quote": lambda: kite.client().quote(["NSE:NIFTY 50"]),
             "stream": lambda: kite.make_stream(kite.client(), {}).start(),
             "place": lambda: kite.client().place_order("regular", "NFO", "X", "BUY", 65, "NRML", "LIMIT"),
             "change": lambda: kite.client().modify_order("regular", "1", price=1),
             "cancel": lambda: kite.client().cancel_order("regular", "1")}
    for name, call in calls.items():
        with pytest.raises(kite.KiteError, match="switched off"):
            call()
            pytest.fail(name)
    assert recorder == []


@pytest.mark.parametrize("module,ask", [("order_test_panel", "_kite"), ("positions_panel", "_kite"), ("backtests_panel", "_server_kite")])
def test_T5_the_dashboard_pages_refuse_zerodha_too(recorder, tmp_path, monkeypatch, module, ask):
    """These pages make their own Zerodha client from config.json and token.json: with both there, staging must refuse."""
    pytest.importorskip("kiteconnect")
    spec = importlib.util.spec_from_file_location(f"{module}_staging", ROOT / "server/portfolio" / f"{module}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "BASE", tmp_path)
    (tmp_path / "config.json").write_text(json.dumps({"api_key": "fakekey"}))
    (tmp_path / "token.json").write_text(json.dumps({"access_token": "faketoken"}))
    k, why = getattr(mod, ask)()
    assert k is None, f"{module}.{ask}() gave a Zerodha client on staging"


# ---- R3 ----------------------------------------------------------------------------------------------------------
UNPROVEN = {"T8 the block cannot be set": {"fence_true": 1}, "T9 staging reaches Zerodha": {"fence_curl": 0},
            "T12 the server gets no answer itself": {"host_curl": 28},
            "T12 the test tool is missing": {"fence_curl": 203}}


@pytest.mark.parametrize("why", UNPROVEN)
def test_T8_T9_T12_nothing_runs_when_the_block_is_not_proven(srv, why):
    srv.branch()
    if why.startswith("T9"):                               # staging already running: the old version is not brought back
        assert srv.run("deploy", "main").returncode == 0
        srv.branch()
    srv.set(**UNPROVEN[why])
    r = srv.run("deploy", "main")
    assert r.returncode != 0 and srv.procs() == {}, r.stdout
    assert srv.live_untouched()


def test_T10_start_refuses_when_the_block_is_gone(srv):
    srv.branch()
    assert srv.run("deploy", "main").returncode == 0 and srv.run("stop").returncode == 0
    srv.set(fence_curl=0)
    assert srv.run("start").returncode != 0 and srv.procs() == {} and srv.live_untouched()


def test_T10b_start_while_it_runs_also_ends_with_nothing_running(srv):
    """R3: "when staging is deployed or started ... no staging program is running afterwards"."""
    srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    srv.set(fence_curl=0)
    assert srv.run("start").returncode != 0
    assert srv.procs() == {}, "the block is not proven, but staging still runs"


def test_T11_after_a_reboot_without_the_block_nothing_runs(srv):
    """A boot starts what is enabled. systemd starts a program also when it cannot apply its address limits (it only
    logs a warning), so either staging is not started at boot, or the service proves the block itself first."""
    srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    for s in STAGING:
        subprocess.run([srv.box / "bin/systemctl", "stop", s], env=srv.env, check=True)
    srv.set(fence_curl=0)
    for s in sorted(p.name for p in (srv.box / "enabled").iterdir()):                     # the boot
        unit = (srv.box / "units" / f"{s}.service").read_text()
        first = re.findall(r"^Exec(?:StartPre|Condition)=[+!]*(.+)$", unit, re.M)
        if all(subprocess.run(["bash", "-c", c], env=srv.env).returncode == 0 for c in first):
            subprocess.run([srv.box / "bin/systemctl", "start", s], env=srv.env, check=True)
    time.sleep(0.3)
    assert srv.procs() == {}, "staging came back at boot without the block"


# ---- R4 ----------------------------------------------------------------------------------------------------------
def test_T13_T14_T15_stop_start_and_a_crashing_branch_never_name_a_live_program(srv):
    srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    for what in ("stop", "start"):
        assert srv.run(what).returncode == 0 and srv.live_untouched()
    srv.branch(engine="crash")
    assert srv.run("deploy", "main").returncode != 0 and srv.live_untouched()


def test_T16_a_deploy_cut_off_half_way_can_be_done_again(srv):
    srv.branch()
    srv.set(pip_hook=f"touch {srv.box}/in_pip; /usr/bin/sleep 30")
    p = srv.popen("deploy", "main", stdout=subprocess.DEVNULL)
    _wait(srv.box / "in_pip")
    os.killpg(p.pid, signal.SIGKILL)
    p.wait()
    assert srv.live_untouched()
    (srv.box / "pip_hook").unlink()
    r = srv.run("deploy", "main")
    assert r.returncode == 0, r.stdout + r.stderr
    assert srv.procs() == ALL and srv.live_untouched()


def test_T16b_the_mac_goes_away_while_a_bad_branch_starts(srv):
    """R5 still holds when nobody listens any more: the previous version runs again."""
    old = srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    bad = srv.branch(web="500")
    srv.set(tries=4)
    p = srv.popen("deploy", "main", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for line in p.stdout:
        if "Starting staging" in line:
            break
    p.stdout.close()                                       # the connection is lost
    p.wait(timeout=40)
    assert srv.live_untouched()
    assert srv.commit() == old != bad, "the broken version stays on staging"


def test_T16c_the_mac_goes_away_early_and_a_good_branch_still_arrives(srv):
    """Without a reader every message fails; that must not be taken for a block that could not be proven."""
    srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    new = srv.branch()
    p = srv.popen("deploy", "main", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    p.stdout.readline()
    p.stdout.close()                                       # the connection is lost before the proof
    p.wait(timeout=40)
    assert srv.commit() == new and srv.procs() == ALL and srv.live_untouched()


def _wait(path, seconds=15):
    end = time.time() + seconds
    while not path.exists():
        assert time.time() < end, f"{path} did not come"
        time.sleep(0.05)


def test_T17_two_deploys_at_once_leave_one_whole_branch(srv):
    a = srv.branch("one")
    srv.branch("two")
    # the first deploy is held in the package step while the second one runs from start to end
    srv.set(pip_hook=f"mkdir {srv.box}/first 2>/dev/null && for i in $(/usr/bin/seq 200); do [ -f {srv.box}/go ] && break; /usr/bin/sleep 0.1; done")
    p = srv.popen("deploy", "one", stdout=subprocess.DEVNULL)
    _wait(srv.box / "first")
    srv.run("deploy", "two")
    srv.set(go="")
    p.wait(timeout=40)
    assert srv.procs() == ALL and srv.live_untouched()
    now = srv.commit()
    want = _git(srv.repo, "show", f"{now}:run.py")
    assert (srv.root / "current/engine/run.py").read_text().strip() == want, \
        f"staging says it runs {'one' if now == a else 'two'}, but its files are the other branch's"


# ---- R5 ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("bad", [{"engine": "crash"}, {"web": "500"}], ids=["T18-engine", "T20-page-500"])
def test_T18_T20_a_branch_that_does_not_start_gives_the_previous_version_back(srv, bad):
    old = srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    pw = srv.password()
    srv.branch("new", **bad)
    srv.set(tries=5)
    r = srv.run("deploy", "new")
    assert r.returncode != 0 and srv.commit() == old and srv.procs() == ALL
    status, page = srv.page(browser=srv.signed_in(pw))
    assert status == 200 and "v1" in page and srv.live_untouched()
    assert 'MODE = "v1", "ok"' in (srv.root / "current/engine/run.py").read_text()


def test_T18b_an_engine_that_dies_a_few_seconds_after_the_page_answers_is_noticed(srv):
    """The real engine needs seconds to load before it can fail; the page can answer before that."""
    old = srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    srv.branch("new", engine="crash-later")
    r = srv.run("deploy", "new")
    time.sleep(3)
    assert srv.procs().get("paper-service") == 1, "the deploy said it worked, and the engine is dead"
    assert r.returncode != 0 and srv.commit() == old


def test_T19_a_first_deploy_that_does_not_start_leaves_staging_off(srv):
    srv.branch(engine="crash")
    srv.set(tries=4)
    assert srv.run("deploy", "main").returncode != 0
    assert srv.procs() == {} and not list((srv.box / "enabled").iterdir()) and srv.live_untouched()


# ---- R6 ----------------------------------------------------------------------------------------------------------
def _allowed(srv, reason, **state):
    """Does a deploy get past the checks? (It then stops at once: the branch does not exist.)"""
    srv.branch() if not srv.repo.exists() else None
    srv.set(**state)
    r = srv.run("deploy", "no-such-branch")
    assert r.returncode != 0
    if "Could not get the branch" in r.stdout:
        return True
    assert reason in r.stdout and not srv.root.exists() and not list((srv.box / "units").glob("algolab-staging*"))
    assert srv.caddy.read_text() == CADDY and srv.live_untouched()
    return False


@pytest.mark.parametrize("case,when,allowed", [
    ("T21", (2026, 12, 28, 8, 44, 59), True), ("T21", (2026, 12, 28, 8, 45, 0), False),
    ("T21", (2026, 12, 28, 15, 39, 59), False), ("T21", (2026, 12, 28, 15, 41, 0), True),
    ("T22", (2026, 12, 26, 11, 0), True), ("T22", (2026, 12, 27, 11, 0), True), ("T23", (2026, 12, 25, 11, 0), False)])
def test_T21_T22_T23_market_hours_in_india_on_a_server_in_utc(srv, case, when, allowed):
    _at(srv, *when)
    assert _allowed(srv, "market is open") is allowed


@pytest.mark.parametrize("what,value,allowed", [
    ("mem", 1299, False), ("mem", 1300, True), ("mem", 1301, True),
    ("disk", 2999, False), ("disk", 3000, True), ("disk", 3001, True)])
def test_T24_T25_memory_and_disk_limits(srv, what, value, allowed):
    assert _allowed(srv, "MB of memory" if what == "mem" else "MB of disk", **{what: value}) is allowed


def test_T26_T27_a_running_staging_ignores_the_memory_limit_but_not_market_hours(srv):
    old = srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    srv.branch("feature/x")
    before = srv.tree(), srv.procs(), [(srv.box / "run" / s).read_text() for s in STAGING], srv.caddy.read_bytes()
    _at(srv, 2026, 12, 28, 11, 0)
    r = srv.run("deploy", "feature/x")
    assert r.returncode != 0 and "market is open" in r.stdout and srv.commit() == old
    assert before == (srv.tree(), srv.procs(), [(srv.box / "run" / s).read_text() for s in STAGING], srv.caddy.read_bytes())
    srv.set(now=int(SUNDAY.timestamp()), mem=900)                                         # T26
    assert srv.run("deploy", "feature/x").returncode == 0 and srv.live_untouched()


# ---- R7, R9, R2 with the real programs ---------------------------------------------------------------------------
PAGES = ("/", "/paper", "/paper/overview", "/paper/new", "/live", "/live/overview", "/live/new", "/summary", "/positions",
         "/backtests", "/backtests/run", "/backtests/sweep", "/backtests/compare", "/market-data", "/profile", "/chart",
         "/users", "/account/password", "/us", "/stock", "/gold", "/algo", "/order-test", "/offline")


def test_T31_T28_T34_the_real_programs_on_staging(srv):
    pytest.importorskip("flask")
    srv.branch(real=True)
    srv.set(tries=60)
    r = srv.run("deploy", "main")
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-500:]
    me, pw = srv.signed_in(), srv.password()
    for p in PAGES:                                                                       # T28 (the word; pictures by hand)
        try:
            assert "STAGING · no real orders" in srv.page(p, me)[1], p
        except urllib.error.HTTPError as e:
            pytest.fail(f"{p}: {e.code}")
    end = time.time() + 30                                                                # the engine writes its strategies
    while not (cat := json.loads(srv.page("/api/paper", me)[1])["catalog"]) and time.time() < end:
        time.sleep(0.3)

    def post(path, body):
        q = urllib.request.Request(f"http://127.0.0.1:{srv.web}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"})
        return json.loads(me.open(q, timeout=20).read())
    ids = sorted(post("/api/paper/start", {"strategy": c["name"], "feed": "sim", "params": {}})["id"] for c in cat[:2])
    (srv.root / "state/runtime/strategy_prefs.json").write_text(json.dumps({"default": cat[1]["name"]}))
    assert srv.run("stop").returncode == 0 and srv.procs() == {}
    _at(srv, 2026, 12, 28, 18, 0)                                                         # T31: the next day
    assert srv.run("start").returncode == 0 and srv.procs() == ALL
    assert srv.password() == pw
    me = srv.signed_in(pw)
    d = json.loads(srv.page("/api/paper", me)[1])
    assert sorted(s["id"] for s in d["sessions"]) == ids
    assert d["catalog"][0]["name"] == cat[1]["name"]                                      # the changed default comes first
    # T34: nobody signed in, live's cookie, live's password
    flask = __import__("flask")
    live = flask.Flask("live")
    live.secret_key = "the key of live"
    cookie = live.session_interface.get_signing_serializer(live).dumps({"user": "admin"})
    for headers in ({}, {"Cookie": f"session={cookie}"}):
        with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{srv.web}/paper", headers=headers), timeout=20) as a:
            assert "/signin" in a.url
        with pytest.raises(urllib.error.HTTPError, match="401"):
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{srv.web}/api/paper", headers=headers), timeout=20)
    with pytest.raises(urllib.error.HTTPError, match="401"):
        srv.signed_in("live's password")


def _app(monkeypatch, env):
    pytest.importorskip("flask")
    monkeypatch.setenv("ALGOLAB_ENV", env) if env is not None else monkeypatch.delenv("ALGOLAB_ENV", raising=False)
    spec = importlib.util.spec_from_file_location("portfolio_app_cases", ROOT / "server/portfolio/app.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, mod)
    spec.loader.exec_module(mod)
    mod.app.secret_key = "t"
    return mod


def test_T28_an_error_page_says_staging_too(monkeypatch):
    """R7: any page. A mistyped address or a page that fails must not look like live."""
    c = _app(monkeypatch, "staging").app.test_client()
    with c.session_transaction() as s:
        s["user"] = "admin"
    r = c.get("/no-such-page")
    assert r.status_code == 404 and "STAGING" in r.get_data(as_text=True)


# ---- R8 ----------------------------------------------------------------------------------------------------------
def test_T30_one_shared_limit_for_every_program(srv):
    """The numbers only; that they hold is for a real systemd (by hand on staging)."""
    srv.branch()
    assert srv.run("deploy", "main").returncode == 0
    s = (srv.box / "units/algolab-staging.slice").read_text().splitlines()
    assert "MemoryMax=1200M" in s and "CPUQuota=50%" in s
    for name in STAGING:
        assert "Slice=algolab-staging.slice" in (srv.box / "units" / f"{name}.service").read_text().splitlines()


# ---- R10 ---------------------------------------------------------------------------------------------------------
def test_T29_live_pages_are_the_same_with_and_without_the_change(monkeypatch):
    mod = _app(monkeypatch, None)
    mod.DEMO, c = True, mod.app.test_client()
    with c.session_transaction() as s:
        s["user"] = "admin"
    mark = mod.environment_badge
    for p in ("/signin", "/", "/stock", "/gold", "/algo", "/no-such-page"):
        page = c.get(p)                                    # one rendering: two can differ by a time
        before = page.get_data()
        assert mark(page).get_data() == before and b"STAGING" not in before, p


def test_T32_live_still_sends_exactly_one_order_of_65(monkeypatch):
    from datetime import date

    from algolab import kite
    from algolab.models import Contract, Quote
    from test_platform import NOW, FakeOrders, _live_broker
    monkeypatch.delenv("ALGOLAB_ENV", raising=False)
    monkeypatch.setenv("KITE_API_KEY", "k")
    monkeypatch.setenv("KITE_API_SECRET", "s")
    assert kite.load_secrets() == {"api_key": "k", "api_secret": "s"}
    book = FakeOrders(date(2026, 10, 13))
    b, e = _live_broker(book)
    b.execute(NOW, Contract("NIFTY", e, 24300, "CE"), "BUY", 65, Quote(20.0, bid=19.9, ask=20.1, source="market"), "Entry", "g")
    assert [(o["side"], o["qty"], o["price"], o["type"], o["product"]) for o in book.orders.values()
            if o["type"] == "LIMIT"] == [("BUY", 65, 20.1, "LIMIT", "NRML")]


# ---- R11 --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("fails", ["caddy_validate", "caddy_reload"])
def test_T33_the_web_servers_settings_come_back(srv, fails):
    srv.branch()
    srv.set(**{fails: 1})
    srv.run("deploy", "main")
    assert srv.caddy.read_text() == CADDY and srv.live_untouched()
    calls = (srv.box / "calls").read_text()
    assert calls.count("reload caddy") == (0 if fails == "caddy_validate" else 2)          # the running one never saw it


# ---- R12 --------------------------------------------------------------------------------------------------------
def test_T35_the_guide_names_the_four_places_in_order_and_real_files():
    s = (ROOT / "docs/ENVIRONMENTS.md").read_text()
    rows = re.findall(r"^\| \*\*(\w+)\*\* \|", s, re.M)
    assert rows == ["Dev", "Test", "Staging", "Live"]
    steps = re.findall(r"^(\d)\. (.+(?:\n   .*)*)", s[s.index("## Every change"):s.index("## Other")], re.M)
    order = [next(n for n, t in steps if w in t) for w in ("makes a branch", "bash deploy/staging.command <branch>", "Merge", "Update now")]
    assert order == sorted(order) and [n for n, _ in steps] == ["1", "2", "3", "4"]
    for f in set(re.findall(r"\b((?:deploy|algolab|docs|server|studio)/[\w./-]+\.\w+)", s)):
        assert (ROOT / f).exists(), f
    assert not re.search(r"\b\d{1,3}[.-]\d{1,3}[.-]\d{1,3}[.-]\d{1,3}\b", s)
