# staging-environment (27 Dec 2026, written afterwards)

**Asked by Hamid:** "I want to create a simple setup of dev, test, staging and live environment for trading. Start with
simple step by step guide. Use the existing aws instance for this purpose. First create the setup and then we proceed with
each functionality one by one." Later: the server has 4 GB; separate environments for Algo Lab itself.

**Goal:** Hamid can try a branch on the server, on his phone, before it reaches the copy that trades real money.
**Risk:** money (a mistake could stop or disturb live trading).

- R1 Given a branch on GitHub, when `bash deploy/staging.command <branch>` runs on the Mac, then staging runs that branch and prints its web address and sign-in.
- R2 Given staging, when any of its programs tries to reach Zerodha, then it cannot: no key, refused in code, blocked by the server.
- R3 Given the block in R2 cannot be proven, when staging is deployed or started, then no staging program is running afterwards. After a server restart staging is off until it is started again (assumed).
- R4 Given live is running, when staging is deployed, stopped, started or fails, then no live program is stopped, restarted or changed.
- R5 Given a branch that does not start, when it is deployed, then the previous staging version runs again; on a first deploy staging is off.
- R6 Given weekdays 08:45-15:40 IST, less than 1300 MB free memory (while staging is off) or less than 3000 MB free disk, when a deploy runs, then it refuses and changes nothing.
- R7 Given staging, when any page is opened, then it says STAGING; live pages look as before.
- R8 Given staging, when all its programs run, then together they use at most 1200 MB and half of one processor.
- R9 Given staging, when it is stopped and started, then its sign-in, sessions and settings are kept.
- R10 Given `ALGOLAB_ENV` is unset, as on live, when the change is installed there, then nothing behaves differently.
- R11 Given the web server does not accept its settings, when staging's address is added, then the old settings are back and live's address works.
- R12 `docs/ENVIRONMENTS.md` tells Hamid in steps how a change goes from dev to live.

**Not included:** real prices or backtests on stored prices in staging, real orders in staging, a second server.

## Results (27 Dec 2026)

First version `b48530f`: business analyst **GAPS**, tester **FAIL** (7 faults). None let staging trade by itself: the missing
key and the code's refusal still held. Fixed in the next commit; the scripts are `tests/test_staging_cases.py`.

| Found | By | Fixed |
|---|---|---|
| `--start` said "off" while staging kept running | both | it is switched off first |
| Staging came back after a server restart without a new proof | both | off after a restart, until started |
| Two deploys at once mixed two branches | tester | one at a time |
| Three dashboard pages could still make a Zerodha client | tester | they refuse too |
| A test connection that could not run counted as "blocked" | tester | only "could not connect" counts |
| A lost connection from the Mac left a broken version | tester | the deploy finishes or goes back by itself |
| An engine failing after a few seconds was reported as working | tester | all programs are watched for 10 s |
| Going back kept the newer packages; a failed first version could be "put back" | analyst | packages per version; a version that never worked is forgotten |
| Error pages without STAGING; same app name as live on the phone | both | marked; the app is called STAGING |
| Password and alert settings could not be saved on staging | analyst | saved in staging's own folder |
| (second round) A connection lost early switched a good version off | analyst | it finishes |
| No first-time steps in the guide | analyst | added |

**Check by hand on staging, after the close:** T28 (tell the two apps apart on the iPhone), T7 and T13 (live keeps its prices
and its session during a deploy), T30 (memory under 1200 MB with `--status`), T35 (follow the guide once).

**Left as it is:** a deploy is refused on weekday holidays too, and is allowed on a special weekend session (T22, T23).
Backtests sent to "Server" on staging do not run yet.

## Test cases

| ID | Rule | Kind | Given | When | Then |
|---|---|---|---|---|---|
| T1 | R1 | normal | Staging off; branch `feature/x` at commit `abc1234` on GitHub; Sun 27 Dec 12:00; 2000 MB memory and 5000 MB disk free | `bash deploy/staging.command feature/x` | Exit 0; staging's installed commit is `abc1234`; all staging programs active; output holds staging's `https://` address, user and password; that address with that sign-in returns 200 |
| T2 | R1, R5 | failure | Staging runs commit `aaa1111`; branch `no-such-branch` is not on GitHub | Deploy `no-such-branch` | Exit not 0; staging still runs `aaa1111`; same live snapshot |
| T3 | R1 | edge | Staging runs `feature/x` at `abc1234`; the branch then moves to `def5678` | Deploy `feature/x` again | Installed commit is `def5678`, not `abc1234`; exactly 1 of each staging program |
| T4 | R2 | safety | Fresh staging; live's `secrets.yaml` holds key `LIVEKEY1` | Search staging's files and the environment of every staging process for live's key, secret and token | 0 matches; staging's Zerodha key is absent or empty |
| T5 | R2 | safety | `ALGOLAB_ENV=staging`; a fake key and token are put in on purpose; network replaced by a recorder | In turn: log in, ask a quote, open the stream, place, change and cancel an order | All 6 calls raise an error; recorder counts 0 requests to Zerodha |
| T6 | R2 | safety | Staging running; the refusal in code is bypassed | As each user that staging programs run as, connect to port 443 of each Zerodha address, over IPv4 and IPv6 | Every connection fails (0 succeed); the same IPv4 connection as live's user succeeds |
| T7 | R2, R4 | safety | The block is in place, live logged in to Zerodha | Live asks for one quote during a staging deploy and one after it | Both answered with a price; live's stream connection count is unchanged and has 0 reconnects |
| T8 | R3 | safety | Staging off; the command that sets the server block fails | Deploy | Exit not 0; number of staging processes = 0; same live snapshot |
| T9 | R3 | safety | Staging running; the block is reported as set, but a test connection from staging's user to `api.kite.trade` succeeds | Deploy again | Exit not 0; number of staging processes = 0 (the previous version is **not** brought back); same live snapshot |
| T10 | R3 | safety | Staging stopped; the block has been removed | Start staging | Exit not 0; number of staging processes = 0 |
| T11 | R3 | safety | Staging running; the server is rebooted and the block does not come back | Server has finished booting, wait 60 s | Number of staging processes = 0; every live program that starts at boot is active |
| T12 | R3 | failure | The proof cannot run at all (test tool missing, or no answer until its time limit) | Deploy | Counted as not proven: exit not 0, number of staging processes = 0 |
| T13 | R4 | safety | Sun 27 Dec; live paper session open with 1 position of 65 (1 NIFTY lot) | In turn: deploy, stop, start | Same live snapshot after each of the 3; the position is still 65 and the session never paused |
| T14 | R4, R5 | safety | Live running; the branch being deployed crashes at start | Deploy | Same live snapshot, also after the roll-back |
| T15 | R4 | safety | A live order is sent and its answer has not come yet; staging was deployed earlier | Stop and start staging (allowed at any time, see U3) | Live process id unchanged; order log holds exactly 1 order; its later answer is recorded once |
| T16 | R4 | failure | A staging deploy is cut off half-way (connection from the Mac lost) | Look at the server, then deploy again | Same live snapshot after the cut; the second deploy exits 0 with exactly 1 of each staging program |
| T17 | R4 | edge | Staging running | Two deploys start within 1 second | At most 1 of them changes staging; at the end the installed commit is one whole branch, not a mix; exactly 1 of each staging program; same live snapshot |
| T18 | R5 | failure | Staging runs `aaa1111`; the new branch has a syntax error in the engine | Deploy | Exit not 0; staging runs `aaa1111`; its page returns 200 with the old sign-in |
| T19 | R5 | failure | First deploy ever; the branch does not start | Deploy | Exit not 0; number of staging processes = 0; same live snapshot |
| T20 | R5 | failure | Staging runs `aaa1111`; in the new branch the engine starts but the dashboard page returns 500 | Deploy | Exit not 0; staging runs `aaa1111` for engine and dashboard both |
| T21 | R6 | edge | Mon 28 Dec 2026; memory and disk sufficient; server clock in UTC, Mac in Qatar time (UTC+3) | Deploy at 08:44:59, 08:45:00, 15:39:59 and 15:41:00 IST | Allowed, refused, refused, allowed. (08:45 IST = 03:15 UTC = 06:15 Qatar; 15:41 IST = 10:11 UTC = 13:11 Qatar) |
| T22 | R6 | edge | Sat 26 Dec and Sun 27 Dec 2026, 11:00 IST | Deploy | Allowed on both days |
| T23 | R6 | edge | Fri 25 Dec 2026 (holiday, but a weekday), 11:00 IST | Deploy | Refused: the rule says weekdays, not trading days (see U2) |
| T24 | R6 | edge | Staging off, Sunday, 5000 MB disk free; free memory 1299, 1300, 1301 MB | Deploy | Refused, allowed, allowed |
| T25 | R6 | edge | Sunday, 2000 MB memory free; free disk 2999, 3000, 3001 MB | Deploy | Refused, allowed, allowed |
| T26 | R6 | edge | Staging running and using 600 MB; 900 MB free; 5000 MB disk free; Sunday | Deploy | Allowed: the memory limit counts only while staging is off |
| T27 | R6 | safety | Staging runs `aaa1111`; Mon 28 Dec 11:00 | Deploy `feature/x` | Exit not 0; output names the reason (market hours); staging's files, commit and process ids unchanged; web server settings file has the same checksum; same live snapshot |
| T28 | R7 | screen | Staging with no sessions | Open every page in the menu, plus the sign-in page and the phone app, at 390 px and 1280 px, light and dark | The word `STAGING` is visible without scrolling on each; no sideways scrolling at 390 px. Pictures by script; **by hand:** Hamid opens staging and live on his iPhone after the first deploy and confirms he can tell them apart |
| T29 | R7, R10 | screen | `ALGOLAB_ENV` unset; the same test data before and after the change | Render every page | The HTML before and after is identical (apart from times and one-time form tokens); `STAGING` appears 0 times |
| T30 | R8 | edge | All staging programs running together | Read the limits of the group they share, then make staging ask for 1300 MB and use 2 busy loops for 60 s | One shared limit: memory 1200 MB, processor 50% of one. Measured: memory never over 1200 MB; processor time at most 60 × 0.5 = 30 s (+1 s for measuring); same live snapshot |
| T31 | R9 | normal | Staging with password `P`, 2 saved sessions, and one setting changed from its default | Stop, then start; repeat the next day | Sign-in with `P` returns 200; the same 2 session ids are listed; the setting has the changed value |
| T32 | R10 | safety | `ALGOLAB_ENV` unset; live's sessions, settings and results saved before the change; fake Zerodha | Install the change, resume, place 1 order of 65, then undo the update | All saved sessions open; fake Zerodha gets exactly 1 order of 65, same fields as before the change; after the undo the same sessions open again |
| T33 | R11 | failure | Live's address returns 200; the web server's own check refuses the new settings | Deploy | Settings file has the checksum from before; live's address returns 200 on each check, once a second, during and after; web server process id unchanged |
| T34 | R2, R7 | safety | Staging and live both have an account `hamid` with different passwords; `203-0-113-10.sslip.io` as test address | Open a staging page with nobody signed in; with live's session cookie; with live's password | No session data shown in any of the 3: each ends on the sign-in page or is refused |
| T35 | R12 | normal | `docs/ENVIRONMENTS.md` | Read it by script, then **by hand:** Hamid follows it once with a small text change, Sunday, staging then live | Names dev, test, staging, live in that order as numbered steps; holds `bash deploy/staging.command <branch>`, the merge and **Update now**; every file named in it exists; holds no real server address. By hand: the text change is seen in staging first, and in live only after Update now |

## Rules that were unclear

- **U1 (R6)** Is 15:40:00 itself refused? T21 leaves it out: 15:39:59 is refused, 15:41:00 allowed.
- **U2 (R6)** On an NSE holiday that is a weekday, should a deploy be refused? As written: yes (T23). And is a weekend
  special session (Muhurat, Budget day) meant to be allowed, although live trades then? As written: yes.
- **U3 (R6)** The refusal names only a deploy. May staging be stopped and started in market hours? T15 assumes yes. Starting takes up
  to 1200 MB beside live: does the 1300 MB memory limit apply to a start too?
- **U4 (R6)** While staging is on, is there any lower limit for free memory? None is given (T26).
- **U5 (R3)** The rule covers deploy and start. If the block disappears while staging is already running, must staging
  stop, and within how many seconds?
- **U6 (R3, R9)** After a server reboot, should staging come back by itself, or stay off until Hamid starts it?
- **U7 (R3 against R5)** If the block cannot be proven, R3 says nothing runs and R5 says the previous version runs. T9
  takes R3 as stronger. Correct?
- **U8 (R2)** Only Zerodha is named. May staging reach TrueData, IBKR, or send Hamid alerts by phone or mail that look
  like live ones? No rule says so.
- **U9 (R9)** Are sign-in, sessions and settings also kept when a **new branch** is deployed, and after a roll-back?
  The rule names only stop and start.
- **U10 (R10)** What happens when `ALGOLAB_ENV` has an unknown value, such as `stagin`, or is empty? Behaving as live
  would be dangerous on staging.
- **U11 (R8)** What should happen when staging reaches 1200 MB: is it ended, restarted, or slowed, and what does Hamid see?
- **U12 (R2)** A branch made before this change has no refusal in code and no STAGING mark. Should deploying it be refused?
- **U13 (R1, R3, R5, R6, R11)** No wording is given for the failure messages, so the cases check the exit code and state,
  not the text. In R11, does staging stay on without an address, or go off?

## Coverage

**Rules**

| Rule | Cases |
|---|---|
| R1 | T1, T2, T3 |
| R2 | T4, T5, T6, T7, T34 |
| R3 | T8, T9, T10, T11, T12 |
| R4 | T7, T13, T14, T15, T16, T17 (and the live snapshot in T2, T8, T9, T19, T27, T30) |
| R5 | T2, T14, T18, T19, T20 |
| R6 | T21, T22, T23, T24, T25, T26, T27 |
| R7 | T28, T29, T34 |
| R8 | T30 |
| R9 | T31 |
| R10 | T29, T32 |
| R11 | T33 |
| R12 | T35 |

**Headings of `TEST_CONDITIONS.md`**

| Heading | Cases |
|---|---|
| Time | T21, T22, T23, T31 (next day). First bar, last entry, square-off and frozen index: not applicable, because the change adds no trading times |
| Expiry and contracts | Not applicable, because the change picks no strikes, expiries or lots; that live still does so as before is T32 |
| Prices | Not applicable, because staging has no real prices ("Not included") and live's price handling is unchanged; that live's stream is not cut is T7 |
| Zerodha | Not logged in or login ended: T4, T5 (staging never logs in), T7 (live keeps its login). Answer never comes: T15. Refused, partly or late filled orders, too many requests, leg closed by hand, stop not filled: not applicable, because staging sends no orders and live's order handling is unchanged (T32) |
| Restarts | Server reboot: T11. Position open: T13. Middle of an order: T15. Nothing open: T1, T19. Update during a session: T32. Stop, then start, same and next day: T31 |
| Money | Not applicable to P&L, charges and limits, because no calculation changes; same order and quantity on live: T32 |
| Several at once | Two deploys: T17. Live and staging side by side: T7, T13, T30. Two sessions of one strategy or on one contract: not applicable, because session handling is unchanged |
| People and environments | Nobody signed in, live's login on staging: T34. Owner: T1. "View" and no-access logins: not applicable, because the change adds no rights. Live as before: T29, T32. Staging never reaches Zerodha: T4, T5, T6 |
| Screen | T28, T29. "Loading" and "a lot": not applicable, because only a mark is added to existing pages |
| Old data | T31, T32 |
