# Trading

The Trading page (`/trading`) shows each trading account from the records its statement left, in the account's own currency: the result of the trading in large with its share of what was put in, put in and what is left as two bars, where the result came from (trades, fees, swaps and funding, other), the result added up month by month, the closed deals (win rate, biggest win and loss, the ones Capital.com closed itself) and each instrument's deals, swaps and dividends. Nothing on it is fetched, so it needs no exchange rate.

## Sub-features

- `tr-empty` says `No trading account yet` while no statement is loaded.
- `tr-headline` shows `Result of the trading` with the result, `… of what was put in`, and `Put in` and `Left` with their amounts.
- `tr-parts` lists `Trades`, `Fees`, `Swaps and funding` and `Other`, each with its amount and what is in it (`… deal closes`, `… rebates`, `… overnight swaps`, a dividend adjustment and a correction).
- `tr-curve` draws `Result over time`; hovering a month shows `End of <month>` with the result so far, `That month …` and `Put in …`.
- `tr-deals` shows `Deals` (`… deals · … won · … lost`), `Win rate`, `Deals' result`, `Biggest win`, `Biggest loss`, `A deal is won or lost on what its closing made, before the overnight swaps charged on it.` and `… closed by Capital.com itself`.
- `tr-instruments` lists each instrument under `By instrument` with its net result, `… deals · …% won · best … · worst …` and `Deals … · Swaps … · Dividends …`.
- `tr-nav` opens the page from Capital.com on the Overview and the Net worth page, and from `Trading analytics ›` under Capital.com on the Crypto page's Exchanges view.

## How to get to it (user POV)

- Choose `link "Capital.com ›"` in the Overview's Assets, or the Capital.com row on the Net worth page.
- On `/crypto`, choose `button "Exchanges"`, open the Capital.com row, then choose `link "Trading analytics ›"`.
- Open `/trading`.

## Driving it with control.sh

Preconditions:

- Baseline instance launched with `FD_VERIFY_ALLOW_FX=1` (the statement load and the Crypto page need USD/CHF rates).
- A Capital.com statement loaded through its command, the only user path for it. Write made-up files with a script of your own, never the owner's statement: `backend/tests/test_capital_com.py` holds invented rows in Capital.com's columns, and `statement()` there returns the three files' text in order (funds, trades, orders). From the checkout, write them to a scratch folder (`( cd <checkout> && .venv/bin/python - <dir> )` with `from backend.tests.test_capital_com import statement`), then run from the checkout: `FINANCE_DASH_DB_FILE=<db path from launch> .venv/bin/python -m backend.capital_com funds_history.csv leveraged_trades_history.csv leveraged_orders_history.csv`. It prints the ledger, put in, `What the trading made` by type and the worth.

- **Fresh state.** Before loading, open `$S browser $RUN open "$($S url $RUN)/trading"`: `"No trading account yet: it appears once a Capital.com statement is loaded."`.
- **Direct link.** Open `$S browser $RUN open "$($S url $RUN)/trading"` (a reload does the same): the page loads, not the JSON of `GET /trading/accounts`.
- **From the Overview.** After loading, open `/` at 412 px and choose `link "Capital.com ›"`. Scroll it into view first (`eval "() => document.querySelector('a[href=\"/trading\"]').scrollIntoView({block: 'center'})"`): at phone width the bottom tab bar covers it and the click lands on `Overview`. The page shows `heading "Trading"`, `region "Capital.com"`, `"Result of the trading"` and `"By instrument"`.
- **Figures.** The result, the four parts, the deals and the instruments match what the load printed and `$S api $RUN GET /trading/accounts`: `result` equals the sum of the parts' `amount`, `put_in` plus `result` equals `left`, and `deals.result` equals the `trades` part.
- **Phone and desktop.** At 412 px every section stacks and nothing scrolls sideways (`eval "() => document.documentElement.scrollWidth"` equals the width); at 1280 px the result and its parts sit side by side and the deals' four figures share one row.
- **From the Crypto page.** Open `/crypto`, choose `button "Exchanges"`, open the Capital.com row (`DisclosureTriangle "Capital.com`), choose `link "Trading analytics ›"`: `/trading` opens. The Net worth page's `Capital.com` row is a link to it too.
- **Proof.** Screenshot `/trading` at 412 px (viewport shots scrolled section by section: a full-page shot draws the fixed tab bar in the middle) and at 1280 px, plus the `GET /trading/accounts` read-back.

## Gotchas

- Without `FD_VERIFY_ALLOW_FX=1` the statement load stops (`no USD/CHF rate`) and the Crypto page's Exchanges view fails; the Trading page itself needs no rate.
- Amounts are in the account's currency and print with `$` for USD (`−$ 227.62`); never pass one to `ref`.
