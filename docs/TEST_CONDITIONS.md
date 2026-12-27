# Conditions every change is checked against

Used by the agents `functional-reviewer`, `test-designer` and `tester` (`.claude/agents/`). For each change, every heading
is either covered or marked "not applicable, because …". When something goes wrong in real trading, add it here.

Dates, lots, expiries, holidays and charges come from `config.yaml` and `algolab/nse_holidays.txt`, never from memory.

## Time
- Before 09:15, first bar, last entry time, square-off, after the close; the index frozen after 15:15 while options trade on.
- Weekend, NSE holiday, special session; started late in the day; still open the next day.
- IST everywhere, also on a phone in another time zone.

## Expiry and contracts
- Expiry day, the day before, an expiry moved by a holiday, two expiries at once.
- The strike is missing, not traded yet, or beyond the recorded strikes. The lot size changed between two dates.

## Prices
- No price, an old price, one side only (bid or ask), zero, a sudden jump, beyond the circuit limit.
- A gap at the open. The stream stops for a minute and comes back.

## Zerodha
- Not logged in; the login ends during the day.
- An order is refused, partly filled, filled late, or the answer never comes (it may still have gone through).
- Too many requests. A leg closed by hand in Kite. A stop that triggers but does not fill.

## Restarts
- The engine or the server restarts with nothing open, with a position open, and in the middle of an order.
- An update is installed during a session. Stop, then Resume, the same day and the next day.

## Money
- Entry, exit, charges and P&L add up, by leg, session, day and in total. Buying and selling have the right sign.
- One lot and many; day loss limit, orders per day and max lots: just below, at and just above.
- Backtest, paper and live follow the same rule for the same thing.

## Several at once
- Two sessions of one strategy; paper and live side by side; two sessions on the same contract.
- The same button pressed twice; two phones open.

## People and environments
- Owner, a login with "view", a login without access, nobody signed in.
- Live behaves as before when the change is switched off. Staging never reaches Zerodha.

## Screen
- Phone (390 px) and Mac; light and dark; nothing yet, a lot, loading, and an error the person can understand.
- Paper, live and staging cannot be mistaken for each other.

## Old data
- Sessions, settings and results saved before the change still open. The update can be undone.
