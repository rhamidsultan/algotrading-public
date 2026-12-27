#!/bin/bash
# Puts a branch on staging: the separate copy of Algo Lab on the server that can never trade (docs/ENVIRONMENTS.md).
#
#   bash deploy/staging.command                 asks which branch
#   bash deploy/staging.command <branch>        puts that branch on staging
#   bash deploy/staging.command --status | --stop | --start
#
# Live is not changed. A deploy refuses to run in market hours.
cd "$(dirname "$0")/.." || exit 1
. deploy/server_login.sh                 # which server and key (~/.algo-trading/server.env)
WHAT="${1:-}"
if [ -z "$WHAT" ]; then read -r -p "Which branch to put on staging? [main] " WHAT; WHAT="${WHAT:-main}"; fi
case "$WHAT" in
  --status|--stop|--start) ARGS="${WHAT#--}" ;;
  *) echo "$WHAT" | grep -qE '^[A-Za-z0-9][A-Za-z0-9._/-]*$' || { echo "'$WHAT' is not a branch name."; exit 1; }
     ARGS="deploy $WHAT"; echo "Putting $WHAT on staging (about 5 minutes the first time, then about 1)..." ;;
esac
ssh ${ALGO_KEY:+-i "$ALGO_KEY"} -o StrictHostKeyChecking=accept-new -o BatchMode=yes -o ConnectTimeout=20 "$ALGO_HOST" \
  "sudo bash -s -- $ARGS" < deploy/staging.sh
