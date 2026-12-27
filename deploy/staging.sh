#!/usr/bin/env bash
# Staging: a second, separate copy of Algo Lab on the same server, for trying a branch before it is merged.
# Sent to the server by deploy/staging.command on the Mac; it needs nothing installed there first.
#
#   sudo bash deploy/staging.sh deploy <branch>    put this branch on staging (first time: sets staging up)
#   sudo bash deploy/staging.sh status             what staging runs, its memory, its address
#   sudo bash deploy/staging.sh stop | start       switch staging off / on
#
# Staging can never trade, for three independent reasons (docs/ENVIRONMENTS.md):
#   1. no Zerodha key or login is given to it, and its own user cannot open the live folders;
#   2. the code refuses a Zerodha login when ALGOLAB_ENV is not live;
#   3. systemd blocks its programs from every address except this server itself. Proven on every deploy, before start.
# Live is never edited, stopped or restarted. The one shared file is the web server's (one block of our own at its
# end, checked before use); reloading it does not stop the dashboard. Staging gets a small, capped share of the server.
# After a server restart staging stays off until `start` or the next deploy.
# If the new branch does not work, the previous staging version is put back (first time: staging is left off).
set -uo pipefail

ROOT="${STAGING_ROOT:-/opt/algolab-staging}"
UNITS="${UNIT_DIR:-/etc/systemd/system}"
CADDY="${CADDYFILE:-/etc/caddy/Caddyfile}"
SELF="${SELF_UPDATE_HOME:-/opt/algo-trading}"
U=algolab-staging
WEB_PORT=5110
STUDIO_PORT=8120
SERVICES="algolab-staging-web algolab-staging-paper algolab-staging-studio"
LIVE_SERVICES="trader-app trader-auth algolab-paper algolab-studio"
BROKER=https://api.kite.trade/

say() { echo "==> $*"; }
die() { echo "!! $*"; exit 1; }
as_user() { sudo -H -u "$U" "$@"; }
live_pids() { for s in $LIVE_SERVICES; do echo "$s=$(systemctl show -p MainPID --value "$s" 2>/dev/null)"; done; }

checks() {
  command -v systemctl >/dev/null || die "This needs a server with systemd."
  case "$ROOT" in /opt/algolab|/opt/trader|/opt/algo-trading|/|"") die "Staging must have its own folder." ;; esac
  # the first set-up and every deploy install packages: keep that away from trading
  local t; t="$(TZ=Asia/Kolkata date +%u%H%M)"
  if [ "${FORCE:-0}" != 1 ] && [ "${t:0:1}" -le 5 ] && [ "${t:1}" -ge 0845 ] && [ "${t:1}" -le 1540 ]; then
    die "The market is open or about to open (weekdays 8:45-15:40 IST). Run this after the close. Nothing was changed."
  fi
  local mem disk
  mem="$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo)"
  disk="$(df -Pm "$(dirname "$ROOT")" | awk 'NR==2{print $4}')"
  if ! systemctl is-active --quiet algolab-staging-web && [ "$mem" -lt 1300 ]; then
    die "Only $mem MB of memory is free; staging needs 1300 MB so live is never short. Nothing was changed."
  fi
  [ "$disk" -ge 3000 ] || die "Only $disk MB of disk is free; staging needs 3000 MB. Nothing was changed."
}

fence() {   # what every staging program may do: used by the services and by the proof below
  cat <<UNIT
User=$U
Slice=algolab-staging.slice
IPAddressDeny=any
IPAddressAllow=localhost
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=$ROOT/state
InaccessiblePaths=-/opt/trader
InaccessiblePaths=-/opt/algolab
InaccessiblePaths=-/opt/algo-trading
UNIT
}

prove_fence() {   # a program run with the same limits must not reach Zerodha (which this server itself can reach)
  curl -s -o /dev/null --max-time 10 "$BROKER" || { echo "   (this server could not reach Zerodha just now, so the block cannot be proven)"; return 1; }
  local props=() line rc
  while read -r line; do props+=(-p "$line"); done < <(fence)
  systemd-run --quiet --wait --collect "${props[@]}" /usr/bin/true || { echo "   (the limits could not be applied on this server)"; return 1; }
  systemd-run --quiet --wait --collect "${props[@]}" /usr/bin/curl -s -o /dev/null --max-time 8 "$BROKER"; rc=$?
  case "$rc" in
    7|28) ;;                       # curl ran and could not connect: the only answers that prove the block
    0) echo "   (a staging program reached Zerodha)"; return 1 ;;
    *) echo "   (the test connection could not be made: error $rc)"; return 1 ;;
  esac
  echo "    Staging cannot reach Zerodha; the server itself still can."
  return 0                         # proven, also when the Mac is gone and the line above has no reader
}

all_off() { systemctl disable -q --now $SERVICES 2>/dev/null; }

unit() {   # unit <name> <description> <folder> <memory> <command> [Environment=... lines]
  { printf '[Unit]\nDescription=%s\nAfter=network.target\n\n[Service]\n' "$2"
    fence
    printf 'WorkingDirectory=%s\nMemoryMax=%s\nExecStart=%s\n' "$3" "$4" "$5"
    printf 'Environment=ALGOLAB_ENV=staging\nEnvironment=PYTHONUNBUFFERED=1\nEnvironment=PYTHONDONTWRITEBYTECODE=1\n'
    printf 'Environment=ALGOLAB_DIR=%s/current/engine\nEnvironment=SELF_UPDATE_HOME=%s/none\n' "$ROOT" "$ROOT"
    printf 'Environment=BACKTESTS_STORE=%s/state/web-data/backtests\nEnvironment=IBKR_DATA_DIR=%s/state/web-data/ibkr\n' "$ROOT" "$ROOT"
    shift 5; [ $# -eq 0 ] || printf '%s\n' "$@"
    printf 'Restart=on-failure\nRestartSec=10\nNice=10\nOOMScoreAdjust=900\n\n[Install]\nWantedBy=multi-user.target\n'
  } > "$UNITS/$1.service"
}

write_units() {
  cat > "$UNITS/algolab-staging.slice" <<UNIT
[Unit]
Description=Algo Lab staging: its share of the server, so live trading always has room

[Slice]
MemoryMax=1200M
MemorySwapMax=300M
CPUQuota=50%
CPUWeight=20
IOWeight=20
UNIT
  local py="$ROOT/current/venv/bin/python"
  unit algolab-staging-web "Algo Lab STAGING: dashboard" "$ROOT/current/web" 450M "$py app.py --demo"
  unit algolab-staging-paper "Algo Lab STAGING: paper engine (simulated prices)" "$ROOT/current/engine" 550M "$py run.py paper-service"
  unit algolab-staging-studio "Algo Lab STAGING: Studio" "$ROOT/current/engine" 300M "$py -m studio" \
    "Environment=STUDIO_DASHBOARD=http://127.0.0.1:$WEB_PORT" "Environment=STUDIO_PORT=$STUDIO_PORT"
  systemctl daemon-reload
}

build() {   # build <commit> <python environment>: a new release folder, everything that must last linked to state/
  local rel="$ROOT/releases/$1" src="$ROOT/src" f
  rm -rf "$rel.new"; mkdir -p "$rel.new/engine" "$rel.new/web/templates"
  for f in algolab studio run.py config.yaml; do cp -a "$src/$f" "$rel.new/engine/" || return 1; done
  # live's alert settings (email, Telegram) are never used here
  "$2/bin/python" - "$rel.new/engine/config.yaml" <<'PY' || return 1
import sys, yaml
p = sys.argv[1]
c = yaml.safe_load(open(p, encoding="utf-8")) or {}
c.setdefault("alerts", {})["trader_config"] = ""
yaml.safe_dump(c, open(p, "w", encoding="utf-8"), sort_keys=False)
PY
  cp -a "$src"/server/portfolio/*.py "$src"/server/portfolio/*.json "$src"/deploy/portfolio_page/{algolab,pwa,users}_panel.py "$rel.new/web/" || return 1
  cp -a "$src"/server/portfolio/templates/. "$rel.new/web/templates/" || return 1
  cp -an "$src"/data/. "$ROOT/state/data/" 2>/dev/null || true       # the small sample set, first time only
  ln -s "$2" "$rel.new/venv"          # going back brings the older version's own packages back too
  ln -s "$ROOT/state/runtime" "$rel.new/engine/runtime"
  ln -s "$ROOT/state/data" "$rel.new/engine/data"
  ln -s "$ROOT/state/web-data" "$rel.new/web/data"
  for f in config.json demo.db .secret_key; do ln -s "$ROOT/state/$f" "$rel.new/web/$f"; done
  echo "$1" > "$rel.new/engine/.deployed_commit"
  chown -R root:root "$rel.new"; chmod -R a+rX,go-w "$rel.new"
  rm -rf "$rel"; mv "$rel.new" "$rel"
}

point_to() { ln -sfn "$1" "$ROOT/current.new" && mv -fT "$ROOT/current.new" "$ROOT/current"; }

restart_all() {   # never enabled at boot: after a server restart staging stays off until a start proves the block again
  local s
  for s in $SERVICES; do systemctl disable -q "$s" 2>/dev/null; systemctl restart "$s"; done
}

pids() { local s; for s in $SERVICES; do systemctl is-active --quiet "$s" && systemctl show -p MainPID --value "$s" || echo "$s is not running"; done; }

healthy() {   # sign in as a browser would and open the main pages
  local _ out=""
  for _ in $(seq 1 30); do
    sleep 1
    out="$(python3 - "$ROOT/state/config.json" "$WEB_PORT" "$STUDIO_PORT" <<'PY' 2>&1 | tail -1
import http.cookiejar, json, sys, urllib.error, urllib.parse, urllib.request
cfg = json.load(open(sys.argv[1]))
base = f"http://127.0.0.1:{sys.argv[2]}"
web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def page(p, data=None):
    return web.open(base + p, data, timeout=15).read().decode("utf-8", "replace")
assert "STAGING" in page("/signin"), "the sign-in page does not say STAGING"
page("/signin", urllib.parse.urlencode({"username": cfg["dashboard_user"], "password": cfg["dashboard_password"]}).encode())
for p in ("/", "/paper", "/live", "/summary", "/positions", "/backtests"):
    assert "STAGING" in page(p), f"{p} does not say STAGING"
assert "catalog" in json.loads(page("/api/paper")), "the paper page has no strategies"
try:
    urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[3]}/studio/api/me", timeout=10)
    raise AssertionError("Studio is open without a sign-in")
except urllib.error.HTTPError as e:
    assert e.code == 401, f"Studio answered {e.code}"
print("ok")
PY
)"
    [ "$out" = ok ] && break
  done
  [ "$out" = ok ] || { echo "   ($out)"; return 1; }
  local was; was="$(pids)"         # a program can load for a few seconds and then fail: watch all three for a while
  for _ in $(seq 1 10); do
    sleep 1
    [ "$(pids)" = "$was" ] && ! echo "$was" | grep -q "not running" || { echo "   (a staging program stopped after starting)"; return 1; }
  done
}

web_address() {   # https://staging.<live address>: its own name, so the two sign-ins never mix
  [ -f "$CADDY" ] && command -v caddy >/dev/null || { echo "    (no web server with HTTPS here; staging has no web address)"; return 0; }
  local live host bak
  live="$(sed '/^# >>> algolab staging/,/^# <<< algolab staging/d' "$CADDY" \
          | awk '!/^[[:space:]]*#/ && $1 ~ /^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/ && $2=="{" {print $1; exit}')"
  [ -n "$live" ] || { echo "    (no dashboard address found in $CADDY; staging has no web address)"; return 0; }
  host="${STAGING_HOST:-staging.$live}"
  echo "$host" | grep -qE '^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$' && [ "$host" != "$live" ] || { echo "!! '$host' cannot be staging's address"; return 1; }
  if ! getent ahostsv4 "$host" >/dev/null; then
    echo "    ($host has no DNS record yet. Add an A record to this server, then deploy to staging again.)"; return 0
  fi
  if ! grep -qxF "$host {" "$CADDY"; then
    bak="$CADDY.before-staging-$(date +%Y%m%d-%H%M%S)"; cp -p "$CADDY" "$bak"
    python3 - "$CADDY" "$host" "$WEB_PORT" "$STUDIO_PORT" <<'PY' || { cp -p "$bak" "$CADDY"; return 1; }
import re, sys
f, host, web, studio = sys.argv[1:]
s = open(f).read()
s = re.sub(r"\n*# >>> algolab staging.*?# <<< algolab staging\n", "\n", s, flags=re.S).rstrip()
s += f"""

# >>> algolab staging (deploy/staging.sh; keep it last)
{host} {{
    header X-Robots-Tag noindex
    @studio path /studio /studio/*
    handle @studio {{
        reverse_proxy 127.0.0.1:{studio}
    }}
    handle {{
        reverse_proxy 127.0.0.1:{web}
    }}
}}
# <<< algolab staging
"""
open(f, "w").write(s)
PY
    if ! caddy validate --config "$CADDY" --adapter caddyfile >/dev/null 2>&1; then
      cp -p "$bak" "$CADDY"; echo "!! The web server did not accept staging's address; its settings are as before."; return 1
    fi
    if ! systemctl reload caddy; then
      cp -p "$bak" "$CADDY"; systemctl reload caddy; echo "!! The web server could not load staging's address; its settings are as before."; return 1
    fi
  fi
  echo "$host" > "$ROOT/address"
}

deploy() {
  local branch="${1:-main}" repo commit prev="" before venv fail=""
  echo "$branch" | grep -qE '^[A-Za-z0-9][A-Za-z0-9._/-]*$' || die "'$branch' is not a branch name."
  checks
  repo="${STAGING_REPO:-$(cat "$SELF/update_repo" 2>/dev/null | tr -d ' \r\n')}"
  [ -n "$repo" ] || die "No public GitHub repo is recorded in $SELF/update_repo. Update live once, then try again."
  before="$(live_pids)"

  say "Staging's own user and folders"
  id "$U" >/dev/null 2>&1 || useradd --system --home-dir "$ROOT/home" --shell /usr/sbin/nologin "$U" || die "Could not make the user $U."
  mkdir -p "$ROOT/releases" "$ROOT/home" "$ROOT/state"/{runtime,data,web-data/backtests}
  mkdir -p "$ROOT/src" "$ROOT/venvs"
  chown "$U:$U" "$ROOT/home" "$ROOT/src" "$ROOT/venvs"; chmod 755 "$ROOT"
  local f
  for f in /opt/trader/.env /opt/trader/config.json /opt/algolab/secrets.yaml; do
    [ -e "$f" ] && as_user test -r "$f" && die "Staging's user can read $f. Fix that first: sudo chmod 600 $f"
  done

  say "Getting the branch $branch"
  [ -d "$ROOT/src/.git" ] || as_user git init -q "$ROOT/src" || die "git did not start."
  as_user git -C "$ROOT/src" fetch -q --depth 1 "$repo" "refs/heads/$branch" || die "Could not get the branch '$branch' from GitHub. Staging is as it was."
  as_user git -C "$ROOT/src" checkout -q -f --detach FETCH_HEAD && as_user git -C "$ROOT/src" clean -qfdx || die "Could not unpack the branch."
  commit="$(as_user git -C "$ROOT/src" rev-parse HEAD)"
  grep -q ALGOLAB_ENV "$ROOT/src/server/portfolio/app.py" && grep -q ALGOLAB_ENV "$ROOT/src/algolab/kite.py" \
    || die "This branch is older than staging: it does not know ALGOLAB_ENV. Bring it up to date with main first."

  say "Python packages (a few minutes the first time)"
  # one environment per list of packages, so an older version never runs with a newer branch's packages
  venv="$ROOT/venvs/$(cat "$ROOT/src/requirements-server.txt" "$ROOT/src/server/portfolio/requirements.txt" | sha256sum | cut -c1-12)"
  if [ ! -f "$venv/ready" ]; then
    as_user rm -rf "$venv"
    as_user python3 -m venv "$venv" || die "Could not make the Python environment. Staging is as it was."
    as_user nice -n 15 "$venv/bin/pip" install -q --no-cache-dir --disable-pip-version-check -r "$ROOT/src/requirements-server.txt" \
      -r "$ROOT/src/server/portfolio/requirements.txt" cryptography || die "Could not install the Python packages. Staging is as it was."
    as_user touch "$venv/ready"
  fi

  if [ ! -f "$ROOT/state/config.json" ]; then
    (umask 077; python3 - "$ROOT/src/server/portfolio/config.example.json" "$ROOT/state/config.json" "$WEB_PORT" <<'PY'
import json, secrets, sys
c = json.load(open(sys.argv[1]))
c.update(api_key="", api_secret="", dashboard_user="admin", dashboard_password=secrets.token_urlsafe(12), port=int(sys.argv[3]),
         live_stream=False)
c["alerts"]["price_levels"] = []
json.dump(c, open(sys.argv[2], "w"), indent=2)
PY
) || die "Could not write staging's settings."
  fi
  chown -R "$U:$U" "$ROOT/state"; chmod 700 "$ROOT/state"

  say "Installing it beside the current staging version"
  [ -L "$ROOT/current" ] && prev="$(readlink "$ROOT/current")"
  # the same commit again: keep the running folder in place until the new one is complete
  build "$commit" "$venv" || die "Could not build the release. Staging is as it was."
  write_units

  say "Proving staging cannot reach Zerodha"
  if ! prove_fence; then
    all_off
    die "The block could not be proven, so staging stays off. Live was not touched."
  fi

  say "Starting staging"
  point_to "$ROOT/releases/$commit"
  restart_all
  healthy || fail=1
  if [ -n "$fail" ]; then
    journalctl -u algolab-staging-web -u algolab-staging-paper -u algolab-staging-studio -n 25 --no-pager 2>/dev/null
    if [ -n "$prev" ] && [ "$prev" != "$ROOT/releases/$commit" ] && [ -d "$prev" ]; then
      echo "!! $branch does not work on staging; putting the previous version back."
      point_to "$prev"; restart_all
      healthy && echo "   Staging runs its previous version." || echo "   The previous version does not answer either; staging needs a look."
    else
      all_off
      [ -n "$prev" ] || rm -f "$ROOT/current"          # it never worked: nothing to go back to or to start
      echo "!! $branch does not work on staging; staging is switched off."
    fi
    [ "$before" = "$(live_pids)" ] && echo "   Live was not touched."
    exit 1
  fi
  echo "$branch" > "$ROOT/branch"
  web_address || echo "    (staging runs, but without a web address)"
  # keep the three newest releases
  ls -1dt "$ROOT"/releases/*/ 2>/dev/null | tail -n +4 | while read -r f; do
    [ "$(readlink -f "$f")" = "$(readlink -f "$ROOT/current")" ] || rm -rf "$f"
  done
  for f in "$ROOT"/venvs/*/; do                       # and only the packages those releases use
    readlink "$ROOT"/releases/*/venv | grep -qxF "${f%/}" || rm -rf "$f"
  done

  echo
  echo "Staging runs $branch ($(echo "$commit" | cut -c1-7))."
  [ -f "$ROOT/address" ] && echo "  Open:      https://$(cat "$ROOT/address")/   (the certificate can take a minute the first time)"
  echo "  Sign in:   $(sign_in)"
  if [ "$before" = "$(live_pids)" ]; then echo "  Live:      same programs running as before; none was restarted."
  else echo "!! A live program restarted meanwhile. Before: $(echo $before)  Now: $(echo $(live_pids))"; fi
}

sign_in() { python3 -c 'import json,sys; c=json.load(open(sys.argv[1])); print(c["dashboard_user"], "/", c["dashboard_password"])' "$ROOT/state/config.json"; }

status() {
  [ -L "$ROOT/current" ] || { echo "Staging is not set up yet."; return 0; }
  echo "Branch:  $(cat "$ROOT/branch" 2>/dev/null) ($(basename "$(readlink "$ROOT/current")" | cut -c1-7))"
  echo "Sign in: $(sign_in)"
  echo "Address: https://$(cat "$ROOT/address" 2>/dev/null || echo '(none)')/"
  local s
  for s in $SERVICES; do echo "$s: $(systemctl is-active "$s")"; done
  echo "Memory:  $(systemctl show -p MemoryCurrent --value algolab-staging.slice | awk '{print ($1+0) ? int($1/1048576) " MB of 1200" : "off"}')"
}

main() {
  [ "$(id -u)" = 0 ] || die "Run with sudo."
  trap '' HUP PIPE                 # the Mac may go away half-way: finish, or put the previous version back
  if [ "${1:-}" != status ]; then
    exec 9>"$ROOT.lock" || die "Could not write $ROOT.lock."
    flock -n 9 || die "Another staging command is still running. Wait for it, then try again."
  fi
  case "${1:-}" in
    deploy) deploy "${2:-main}" ;;
    status) status ;;
    stop)   systemctl disable -q --now $SERVICES && echo "Staging is off. Live was not touched." ;;
    start)  [ -L "$ROOT/current" ] || die "Staging is not set up yet."
            checks; prove_fence || { all_off; die "The block could not be proven, so staging is off. Live was not touched."; }
            restart_all; healthy && status ;;
    *) die "Use: deploy <branch> | status | stop | start" ;;
  esac
}
main "$@" </dev/null
