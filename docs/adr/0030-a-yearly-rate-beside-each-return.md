# A yearly rate beside each return, from the dated deposits and withdrawals alone

## Status

accepted; amends [0023](0023-return-of-each-account-and-the-total.md), which had rejected a yearly rate

## Context & decision

A return over the whole time held cannot be compared with another: the same percent over one year and over five are not
the same investment. ADR 0023 left a yearly rate out because it "needs the value at every movement". That holds for the
time-weighted kind only. The **money-weighted** rate, the one yearly rate at which the dated deposits and withdrawals
grow to the value now, needs nothing but the movements the put in already sums and the value already shown.

`backend.yearly_rate` works it out, and the Overview shows it, small, under each return and under the total's.

- **The same figures as the return beside it.** The put in hands over the very movements it summed, at the same prices,
  and the value is the one shown. The total's rate takes the movements of all the counted accounts together, not an
  average of their rates. A transfer counts on the day it left on both sides, so a move between two counted accounts
  cancels.
- **No rate rather than a doubtful one**, with the reason in a few words: the put in is not known; the money was in for
  less than a year, since a few months blown up to a year mislead; or the deposits and withdrawals give no clear answer.
  The last covers several rates that fit, none that does, money out before any came in, and a rate above 10,000% a year.
- **The answers are counted.** A search from a first guess finds one rate and is silent about a second. Every possible rate
  is covered instead: each stretch of rates is shown to hold none or exactly one, or is cut in two.
- **An account worth nothing.** With nothing left today, today has no part in the sum: the rate is that of the movements
  alone, it stops at the last withdrawal, and so does the time the one-year rule looks at. Money that stayed a few months
  has no yearly rate, however long ago it left. Where nothing was ever taken out, no rate above −100% can lead to nothing, so
  −100% it is, whatever the time.
- **More taken out than put in** has a gain and no percent (ADR 0023), and still has a yearly rate: each franc is counted
  for the time it was in.
- **Years of 365 days**, as a spreadsheet's XIRR counts them, so the figure can be checked there.
- **Not a forecast.** The page says it tells how the past went, not what comes next.

## Considered options

- **The time-weighted rate**: rejected. It needs each account's value at every movement, which only IBKR reports, and it
  answers how the investments did whatever the owner put in when, not how the owner's money did.
- **The return divided by the years, or compounded over them**: rejected. It takes every franc as put in on the first day,
  so an account that grew by later deposits reads far below what its money earned.
- **Following an emptied account to today**: rejected. A sum with nothing at its end has no today, and showing a rate for
  a few months' stay because they were long ago is what the one-year rule is there to prevent.
