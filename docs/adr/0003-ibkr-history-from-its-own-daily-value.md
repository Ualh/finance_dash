# IBKR's past is its own daily value; what was put in is told apart from profit

## Status

accepted

## Context & decision

Connecting IBKR added its whole value to the curve on the day it synced first, so the
dashboard read it as a month's gain. IBKR's Activity Flex report gives the account's net asset
value for every day, every deposit and withdrawal, every trade and every day's close of each
stock, for any range of up to 366 days (`fd`/`td` on SendRequest). So the IBKR sync stores all of
it, from the day the account opened, in `history_records`, and every sync rebuilds IBKR's
month ends from the stored daily value (`rebuild_ibkr`), not from replayed activity: IBKR's own
figure needs no walk and has no gap.

What was put in (deposits less withdrawals, in CHF at each day's rate) is kept apart from the
value: the Stocks page shows the account's profit as worth less what was put in, month by month,
and each stock's cost from its trades. The dashboard's "since last month" stays the change in
net worth: money arriving from an account the app does not track is still more net worth.

## Considered options

- **Reconstruct IBKR from trades and prices**, as Binance is: rejected. IBKR reports the value
  itself; a replay would add corporate actions, fees and FX as ways to be wrong.
- **Run the IBKR history only from the backfill CLI**, as Binance and Wise do: rejected as the
  only way. IBKR's whole history is a handful of requests, so the first sync reads it and the
  curve is right without a manual step. The CLI (`--source ibkr`) reads it too.
- **Subtract deposits from the dashboard's monthly change**: rejected. Net worth does grow when
  money comes from outside the accounts the app sees; the profit an investment made is the Stocks
  page's figure.

## Consequences

- IBKR answers error 1003 ("Statement is not available") both for days before the account
  opened and for a range ending on a past day without a statement (a Saturday). A range is
  retried ending a day earlier, up to a week; the walk back stops at the report whose first
  day finds the account empty.
- The first sync after connecting IBKR takes about a minute (one request per year of
  history); later syncs read the days since the last, less a week.
- Shares transferred in from another broker have no deposit: with any transfer stored, what
  was put in is unknown rather than guessed.
