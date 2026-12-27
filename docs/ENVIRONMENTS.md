# Dev, test, staging and live

One change goes through four places, in this order. Merging is what allows it to go live.

| | Where | How it gets there | Zerodha | Prices |
|---|---|---|---|---|
| **Dev** | A branch, on the Mac or in a Claude session | Work starts | The Mac can log in for data, as today | Stored data |
| **Test** | GitHub, for every pull request, then thrown away | Opening or updating the pull request | None | Made up |
| **Staging** | The same server as live, in `/opt/algolab-staging` | `bash deploy/staging.command <branch>` | Blocked | Simulated, demo holdings |
| **Live** | The server: `/opt/algolab`, `/opt/trader` | Merge, then **Update now** on the dashboard | Yes | Zerodha |

"Live" here is the real dashboard: its paper sessions and its LIVE sessions.

## The first time

On the Mac, after the close or at the weekend. Take a Lightsail snapshot first. If the Mac has no copy of this repo yet:
```
git clone https://github.com/rhamidsultan/algotrading-public ~/Trading/algotrading-public
cd ~/Trading/algotrading-public
bash deploy/staging.command main
```
It takes about 5 minutes and prints staging's address and sign-in (`--status` shows them again). On the phone, open the
address and add it to the home screen: the app is called **STAGING**.

## Every change

1. Claude makes a branch and opens a pull request. The tests run by themselves.
2. When they are green, put the branch on staging, on the Mac, after the close:
   ```
   cd ~/Trading/algotrading-public
   git pull
   bash deploy/staging.command <branch>
   ```
3. Open staging on the phone and try the change. Every page says **STAGING · no real orders**.
4. Merge the pull request, then tap **Update now** on the live dashboard (Profile › Server version).

**If it refuses or fails:** it says why in the line with `!!`. Refused: nothing changed; run it again after the close.
Failed: the previous staging version is back, or staging is off. Live is not affected. Give Claude the last lines, without
the sign-in.

## Other commands

```
bash deploy/staging.command --status     # which branch, is it running, its memory
bash deploy/staging.command --stop       # switch staging off (its settings and sessions are kept)
bash deploy/staging.command --start      # not in market hours
```

## Why staging cannot trade

1. It has no Zerodha key or login. Its programs run as their own user, `algolab-staging`, which cannot open live's folders.
2. The code refuses Zerodha when `ALGOLAB_ENV` is not live (`algolab/kite.py` and the dashboard's pages), and the dashboard does not start if it
   finds a Zerodha key or login there.
3. systemd blocks its programs from every address except the server itself. Each deploy and start proves it: a program
   with the same limits must fail to reach Zerodha while the server succeeds. If that cannot be proven, staging stays off.
   After a server restart staging is off too, until `--start` or the next deploy proves it again.

## Why it does not disturb live

- All staging programs together get at most 1200 MB of memory and half of one processor, and are the first to be stopped
  if memory runs out. A deploy needs 1300 MB free and refuses market hours (weekdays 8:45–15:40 IST).
- It has its own folder, user, services (`algolab-staging-*`), ports (5110, 8120), sign-in and web address
  (`https://staging.<live address>/`). No live program is stopped or restarted; each deploy checks that.
- One file is shared: the web server's `/etc/caddy/Caddyfile` gets one marked block at its end, checked before use.
- It is still one machine: if the server is down, both are.

## What staging does not show (yet)

- Real prices. Backtests on stored prices and the after-close recording are not part of staging.
  A backtest sent to "Server" there waits and never starts.
- Real order placement. Order code is covered by the tests, and by a one-lot check on live.
