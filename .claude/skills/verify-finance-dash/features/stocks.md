# Stocks

The Stocks page (`/stocks`) shows the Interactive Brokers account: its worth, what was put in and what it made beyond that, when it last synced, its worth over time, then each stock as a row (ticker, shares, worth, change since cost) and the cash that is not invested. A tap on a stock shows its profit-and-loss line and its full name.

## Sub-features

- `stk-empty` says `No IBKR account yet: it appears after the next sync.` while no IBKR account is read.
- `stk-account` shows the account's worth, `Put in … · …`, and `Synced …`.
- `stk-rows` lists each stock (`DEMO 10 shares · STK`) and a `Cash` row (`Not invested`) when more than CHF 1 of the worth is not in a stock.
- `stk-logo` shows a stock's logo, or its first letter when `data/stock_logos/` has none.
- `stk-detail` opens a stock: why it has no line (`No profit and loss line: most of this stock is not in the trades IBKR reports, so its cost is unknown.`), its full name and `Not in history +…`.
- `stk-nav` opens the page from the Overview, the Net worth page and its Stocks view.

## How to get to it (user POV)

- Open `/stocks` (a reload does the same).
- On the Overview, choose `link "IBKR ›"` in Assets.
- On `/net-worth`, choose the `IBKR` source row, or choose `button "Stocks …%"` and then `link "Stocks ›"`.

## Driving it with control.sh

Preconditions:

- Baseline instance, 390 px wide. For rows, `$S seed $RUN` (invented, see [Crypto](./crypto.md)); the seed stores no deposit, so `Put in` reads `CHF 0` and the whole worth shows as gain.

- **Fresh state.** `$S browser $RUN open "$($S url $RUN)/stocks"`: `heading "Stocks"` and `"No IBKR account yet: it appears after the next sync."`.
- **Seeded.** Reload. `"CHF 1'500"`, `"Put in "` `"CHF 0"`, `"Synced "`, one `DisclosureTriangle "DEMO …"` row and a `"Cash"` row of `CHF 300`. They match `$S api $RUN GET /stocks/holdings` (`account.worth_chf`, `account.cash_chf`, `stocks[0].worth_chf`).
- **A stock.** `$S browser $RUN click "$($S ref $RUN 'DisclosureTriangle "DEMO')"`: the no-line text, `"Demo Corp"` and `"Not in history +10"`.
- **From Net worth.** Open `/net-worth?class=stock`: heading `Stocks`, `button "Stocks …%"` pressed, `link "Stocks ›"` to `/stocks`.
- **Proof.** A screenshot of the page with the stock open, and the `/stocks/holdings` read-back.

## Gotchas

- `data/stock_logos/` starts empty in a fresh checkout, so every stock shows its letter: `.venv/bin/python -m backend.stock_logos` fills it (public downloads, no account), or write one invented `DEMO.svg` there.
- The account's profit-and-loss line, the put-in from real deposits and a stock's cost need the stored Flex history of a real IBKR account. Report them as not verified.
- Match a row by its first word; its accessible name carries the amounts.
- With a stored IBKR history in dollars and no saved rate (the default here: outbound HTTP goes to a dead proxy), `Put in` is left out and the page says `A price source did not answer, so what was put in and what some stocks cost are unknown: try again later.`; `$S api $RUN GET /stocks/holdings` shows `unanswered: true`. The seed stores no history: write one into the scratch database with `backend.history.ibkr.statement_records` and `save_history_batch`, invented amounts only.
