# Overview

The main view the app opens on: the money laid out the Rich Dad Poor Dad way. A headline sets passive income per month against the monthly costs the owner entered (last month's measured spending while none is entered) and says how much of them the income covers. An income statement follows, with Income (each source whose income is known) beside Expenses (the monthly costs you entered and last month's measured spending), then a balance sheet with Assets (each shown source with its value and the income it paid) beside Liabilities (each debt, nothing else). Whatever the stored data cannot back reads `Unknown` or `Not known`, never zero, and holdings no reader covers are listed as `Not connected`. Under the balance sheet, the [Returns](./returns.md) section sets what the accounts gained against the money put in. It can show amounts in CHF or USD.

## Sub-features

- `ov-unknown` shows `Unknown` for passive income and spending, and no coverage share, while nothing is read.
- `ov-not-connected` lists `Interactive Brokers`, `Frankly pillar 3a` and `UBS fund` as `Not connected`, with what would fill each.
- `ov-income` shows passive income and the share of spending it covers once income and spending are read.
- `ov-assets` lists every shown holding with its value and, for a hand-typed one, `Income unknown`.
- `ov-debt` lists a negative holding under Liabilities as owed, not under Assets; with none, Liabilities says `No debt is recorded.`
- `ov-statements` draws the page as `Income statement` (`Income / month`, `Expenses / month`) above `Balance sheet` (`Assets`, `Liabilities`); the entered costs sit under Expenses, never under Liabilities.
- `ov-costs` lists the monthly costs you entered with their total, labelled as typed in, and sets passive income against that total.
- `ov-costs-edit` adds, changes and deletes a cost from `Edit costs`, and the total and share update.
- `ov-currency` switches every amount between CHF and USD.
- `ov-account-links` makes an asset's name a link to the page that lists what it holds: `Binance ›` to `/crypto`, `IBKR ›` to `/stocks`, `Capital.com ›` to `/trading`.
- `ov-nav` reaches Net worth, Update and Settings from the tab bar (phone) or the header (desktop).

## How to get to it (user POV)

- Open the app root `/`; it is the first page.
- Choose `link "Overview"` in the bottom tab bar (phone width) or `link "Overview"` in the header (desktop width).
- Choose a USD or CHF button next to the `Overview` heading.

## Driving it with control.sh

Preconditions:

- Baseline instance and 390 px wide (or 1280 px for the desktop header).

- **Fresh state.** Run `$S browser $RUN open "$($S url $RUN)/"`. The snapshot has `heading "Overview"`, `heading "Income statement"` above `heading "Balance sheet"` above `region "Returns"`, `"No debt is recorded. Monthly costs are under Expenses."`, two `"Unknown"` figures, `"How far passive income covers your costs is not known."`, three `"Not connected"` rows (`"Interactive Brokers"`, `"Frankly pillar 3a"`, `"UBS fund"`), `"None entered"` under `Monthly costs you entered` and `"3 holdings are not connected"`.
- **Costs.** Choose `button "Edit costs"`, fill `textbox "New cost name"` with `Phone` and `textbox "New cost CHF per month"` with `50`, scroll `button "Add cost"` into view (at 390 px the tab bar covers it: the click does nothing there) and choose it. `Expenses / month` reads `CHF 50` (and `Monthly costs you entered` reads `None entered` until then), `Phone` is listed, and the headline's second figure is `Costs / month` with `"Costs you entered, not measured spending."`. Read back with `$S api $RUN GET /fixed-costs`. `button "Change Phone"` then a new amount and `button "Save"` changes it; `button "Delete Phone"` removes it and the total returns to `None entered`. A fresh instance holds no cost: to see the owner's list, load a file with `python -m backend.fixed_costs`.
- **A hand-typed holding.** After the [Other holdings](./other-holdings.md) recipe saves `Frankly pillar 3a` (category Pension) at `18400`, reopen `/`. The Assets column lists `"Frankly pillar 3a"` with `CHF 18'400` and `"Income unknown."`; `"Frankly pillar 3a"` is no longer `Not connected`; the footer says `"2 holdings are not connected"`. Read back with `$S api $RUN GET /overview`: `assets_chf` is `18400.0` and `not_connected` holds two entries.
- **A debt.** The Update page takes no negative amount, so this precondition goes through the API: `$S api $RUN POST /holdings '{"label":"Car loan","asset_class":"other","amount":-6500}'`. Reopen `/`: `"Car loan"` is under Liabilities in red with `CHF 6'500`, not under Assets, and `debts_chf` in `GET /overview` is `6500.0`.
- **Currency.** Choose USD: with outbound HTTP blocked and no rate stored, the page says `no exchange rate from CHF to USD`; launched with `FD_VERIFY_ALLOW_FX=1`, the amounts show `$`. Choose CHF again once either shows.
- **Account links.** After `$S seed $RUN` (see [Crypto](./crypto.md)), reopen `/`: `Binance`, `IBKR` and, once a Capital.com statement is loaded, `Capital.com` are links in Assets (`link "Binance ›"`); `Bybit` and `Bitcoin wallets` are plain text. `Interactive Brokers` is no longer `Not connected`, and `Frankly pillar 3a` and `UBS fund` still are. `link "IBKR ›"` opens `/stocks`.
- **Navigation.** Choose `link "Net worth"`: the net worth page opens at `/net-worth`. Choose `link "Overview"` to return. More on tabs and icons in [Navigation](./navigation.md).
- **Proof.** `$S browser $RUN screenshot <proof>/overview-phone.png` at 390 px and at 1280 px, plus the `GET /overview` read-back.

## Gotchas

- Passive income and spending with figures need Binance rewards, stored Wise statement lines or IBKR cash transactions, and none can be created through the app in a fresh instance (blank credentials, no statement upload for Wise): report `ov-income` and the coverage share as not verified. Tests cover them. Do not write rows into the database to get around it; a screenshot of seeded demo rows must say it is seeded.
- A holding counts as `Frankly pillar 3a` or `UBS fund` when its name has that word (`Frankly`, `UBS`), as a whole word.
- The sync button lives on the Net worth page, not here.
- A seeded instance (`$S seed $RUN`) lists its exchanges under Assets, each with `Income unknown.`; the passive income figure stays `Unknown`.
