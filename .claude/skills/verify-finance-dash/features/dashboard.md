# Dashboard

The Dashboard (the Net worth page, `/net-worth`) is where the captain reads net worth over time: net worth, the change since the end of last month with a month-by-month curve, when the last sync happened, one row per shown source with the date its figure is valid for (orange when older than 35 days; a stale hand-typed holding links to the Update page), and what was spent this month and last month when a bank feeds them. Neon and Finpension are hidden: they never appear. When the shown sources span more than one asset class, a row of chips (`All`, `Crypto`, `Stocks`, …) narrows the page to one class, with its share of the total. A source with a page of its own (Binance, IBKR, Capital.com) is a link to it. It can show amounts in CHF or USD and has a sync button.

## Sub-features

- `dash-total` shows net worth as the sum of every shown source.
- `dash-sources` lists configured automatic sources and every hand-typed holding, each with its date and amount; a stale hand-typed one links to `/update`.
- `dash-last-sync` shows `Synced …`, orange when missing or old.
- `dash-spending` shows `Spent in <month>` only for a month with a stored bank statement line, with a `CHF … cash` note when cash was recorded.
- `dash-currency` switches every amount between CHF and USD.
- `dash-classes` shows `group "Asset class"` (`All`, `Crypto 78%`, `Stocks 22%`) only when the shown sources hold more than one class; a chip narrows the total, the curve and the rows to that class, and `?class=<class>` opens it directly.
- `dash-source-links` makes the Binance row a link to `/crypto`, IBKR to `/stocks` and Capital.com to `/trading`; the Crypto and Stocks views add `link "Coins ›"` and `link "Stocks ›"`.
- `dash-sync` runs the sync of the automatic sources (Binance, Wise, IBKR); a dry run in this stand-in.
- `dash-curve` shows the month-by-month curve and `… since last month` once a previous month has a snapshot.

## How to get to it (user POV)

- Open `/net-worth`.
- Choose `link "Net worth"` in the bottom tab bar (phone width) or in the header (desktop width).
- Choose a USD or CHF button in the Dashboard header, or in Settings under `Display Currency`.
- Choose `button "Sync now"` (the round arrow icon) in the Dashboard header (on the phone, a pull-down from the top also syncs).
- Choose a class chip, or open `/net-worth?class=crypto` or `?class=stock`.

## Driving it with control.sh

Preconditions:

- Baseline instance, page at `/net-worth` and 390 px wide.
- For a non-empty dashboard, first run the [Other holdings](./other-holdings.md) recipe.

- **Fresh state.** Open the page. Run `$S browser $RUN open "$($S url $RUN)/net-worth"`. The snapshot has `heading "Net worth"`, `"CHF 0"`, `"Synced"` … `"never"`, no source row, no `Spent in` line, and no mention of Neon or Finpension.
- **Totals after updates.** After the other-holding recipe saves `Verify fund` at `12000`, reopen `/net-worth`. The total reads `CHF 12'000` and a `"Verify fund"` row shows today's date. Read back with `$S api $RUN GET /dashboard`: `total_chf` is `12000.0`.
- **Currency.** Choose USD. Run `$S browser $RUN click "$($S ref $RUN 'button "USD"')"`. The total shows `$` and `"Old exchange rate"` appears: outbound HTTP is blocked, so the rate falls back to 1.0. `$S sql $RUN "select value from settings where key='display_currency'"` prints `USD`. Choose `button "CHF"` on the same page to restore, and check the `sql` query prints `CHF`.
- **Sync (dry run).** First read `$S sql $RUN "select snapshot_date, created_at from nw_snapshots where source='total'"`. Choose sync. Run `$S browser $RUN click "$($S ref $RUN 'button "Sync now"')"`. The page reloads its data and still says `Synced never`. `$S sql $RUN "select count(*) from sync_log"` prints `0` (no source was called), and the same `nw_snapshots` query shows today's row with a later `created_at` (the sync still rewrites the day's snapshot; every save does too, so the row alone proves nothing).
- **No spending without bank data.** After the [cash recipe](./cash-withdrawals.md) records `200` today, reopen `/net-worth`. There is still no `Spent in` line, and `$S api $RUN GET /dashboard` has `"spending":[]`.
- **Asset classes.** After `$S seed $RUN` (see [Crypto](./crypto.md)), open `/net-worth`: `button "All"` pressed, `button "Crypto …%"` and `button "Stocks …%"`. The Binance and IBKR rows are links (`link "Binance …›"`). Choose `button "Crypto` (match the name up to its share): the heading becomes `Crypto`, the total is `crypto_chf` of `$S api $RUN GET /crypto/holdings`, `link "Coins ›"` appears, and the rows narrow to the crypto sources. `$S browser $RUN open "$($S url $RUN)/net-worth?class=stock"` opens the Stocks view with `button "Stocks …%"` pressed. A fresh instance has one class or none: no chips.
- **Proof.** Capture the populated state. Run `$S browser $RUN snapshot --full | tee <proof>/dashboard.aria.txt` and `$S browser $RUN screenshot <proof>/dashboard.png --full-page`.

## Gotchas

- `dash-spending` with a figure needs a stored bank statement line, and no user path creates one: report it as not verified in a fresh instance. Tests cover it.
- `dash-curve` and `… since last month` need a snapshot from a previous month. A fresh instance only has today's, and no user path writes a past date, so both stay hidden. Report `dash-curve` as not verified: precondition "a snapshot from an earlier month" cannot be created through the app in a fresh instance. Do not write rows into the database to get around it.
- The sync never contacts a source here, so `Synced` stays `never`. Real syncs, their errors and the Wise note are not verifiable in this stand-in. The `sync_log` count of `0` holds on a fresh instance only: a seeded Bitcoin wallet makes the sync ask the explorer, which the dead proxy refuses, and logs one `bitcoin_wallets` error row (the sync answers 502).
- The `Sync now` button is an icon: its accessible name is `Sync now`, no visible text.
- USD amounts use the fallback rate 1.0 unless the instance was launched with `FD_VERIFY_ALLOW_FX=1`. Do not report USD figures as correct conversions without it.
- The currency choice is stored server-side (`display_currency` setting) and survives reloads; restore CHF before driving other recipes that assert `CHF` amounts. A freshly loaded page shows CHF until the stored choice arrives, with `button "CHF"` disabled, so a click on it right after a reload does nothing. Wait for `$` before choosing CHF, or restore on the page where you chose USD.
- The floating `Note` pill of the live app never loads here (see [Navigation](./navigation.md)), so there is nothing to check for overlap.
