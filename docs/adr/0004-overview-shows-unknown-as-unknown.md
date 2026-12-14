# The Overview states what the data backs and names what it does not

## Status

accepted

## Context & decision

The main view sets passive income against spending, the Rich Dad Poor Dad way. The app reads
Binance, Wise and (with its key) IBKR, and holds a few typed-in values. Without IBKR's key, Frankly
pillar 3a and the UBS fund as typed-in holdings, those holdings are not read, and the app has no
list of fixed costs. A
headline that added what is known and called it the total would look complete when it is not.

So every figure is one of three things: exact, a floor ("at least"), or unknown. Passive income
is the sum of the incomes the stored data shows (`backend.income`); it is a floor while any
asset's income is unknown or a holding is not read, and unknown while none is read. Spending is
last month's (stored bank lines and cash only, so it can fall short of what was spent), and unknown
when no bank feeds that month. Income is a twelve-month average and spending one month: the page says so. Coverage is unknown when either side is,
and a floor when income is. Holdings with no reader are named rows (`Not connected`), and
recurring costs are "not known yet" with what would fill them. The page reads only data already
stored: no new source, key or stored field, and `GET /overview` computes on request.

## Considered options

- **Show zero where nothing is read**: rejected. Zero reads as "this asset pays nothing".
- **Estimate income from today's yields or spending from a typical household**: rejected. A guess
  in a view meant to steer long-term decisions is worse than a blank.
- **Value every reward at today's price**: rejected where a month-end price is stored; it is the
  fallback for a coin no month end prices.
- **Detect recurring costs from bank lines**: left out. The lines are not categorised and Wise
  serves no statements; the column says so instead.
