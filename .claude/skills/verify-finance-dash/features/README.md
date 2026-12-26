# finance_dash verification map

This directory is the maintained source for verifying the user-facing behavior of finance_dash. Read this index before driving the app, then use the matching feature file as the recipe. `S` below is `.claude/skills/verify-finance-dash/scripts/control.sh` and `RUN` is your run id (see `../SKILL.md`).

## Baseline preconditions

- A fresh instance from `$S launch $RUN`: empty scratch database, blank source credentials, outbound HTTP blocked. Nothing is seeded; a fresh instance shows net worth `CHF 0`, no source rows, no spending lines and `Synced never`.
- `$S doctor $RUN` prints only `ok` lines.
- `CHROME_DEVTOOLS_AXI_EXECUTABLE_PATH` points at a Chrome binary (see `../SKILL.md`, Drive).
- The page is open and at phone width: `$S browser $RUN open "$($S url $RUN)/"`, then `$S browser $RUN resize 390 844`. Resize after the first `open`: on a new bridge, `open` moves to a new tab and a resize done before it is lost.
- Never drive an instance this run did not launch.
- A recipe that needs coins, stocks, exchanges or deposits starts with `$S seed $RUN`: invented lines written through the app's own repository, because no user path loads them without a real account. Say "seeded" in the proof.

## Driving conventions

- Start every recipe from the baseline unless its preconditions say otherwise. A recipe that needs data says how to create it, through the UI where a user path exists.
- Find elements with `$S ref $RUN '<role> "<name>"'` exactly as the snapshot prints them, then pass the printed `@ref` to `click`, `fill` or `upload`. Never reuse a ref after another action.
- Pages: Overview `/`, Dashboard (net worth) `/net-worth`, Update `/update`, Settings `/settings`; and three that are no tab and open from an account: Crypto `/crypto`, Stocks `/stocks`, Trading `/trading`. At phone width the bottom tab bar has `link "Overview"`, `link "Net worth"`, `link "Update"` and `link "Settings"`; from desktop width the header has the same four links.
- Date fields (`Date` group): `fill` does not reach React. Click the `spinbutton "Month Month"`, then `$S browser $RUN type MMDDYYYY`.
- A list row that opens (a coin, an exchange, a stock, an account's return) is a `DisclosureTriangle` whose accessible name carries its amounts: match its first word (`ref $RUN 'DisclosureTriangle "Bitcoin'`).
- At 390 px the fixed tab bar covers the bottom of the viewport: scroll a button or link there into view (`eval "() => document.querySelector('<selector>').scrollIntoView({block: 'center'})"`) before clicking it, or the click lands on a tab or does nothing.
- Amounts are typed plain (`42000`). The page prints them Swiss-style with a no-break space after the currency (`CHF 42'000`, `CHF 1'350.00` as written in this map). Assert on the words around the number and on the stored value via `sql`; never pass an amount to `ref`.
- Never click `button "Note"` and never type in `textbox "Observation"`: that widget posts to the captain's real notes service. In this stand-in it never loads (its scripts live on the tailnet, which the browser cannot reach), so neither exists in a snapshot.
- Treat every command as literal. Keep quoted names unchanged.

## Proof and skip reporting

- Capture the user action and the resulting state, not only the final screen: save the snapshot each action prints (`| tee <proof>/NN-<step>.aria.txt`) and a screenshot (`$S browser $RUN screenshot <proof>/NN-<step>.png`).
- Mutation proof includes a second, read-only view: the Dashboard or Settings page reopened, plus `$S sql $RUN "…"` of the stored row.
- Record the feature ID and the entry point used with every artifact (file names or `transcript.md`).
- Report an unreachable path with the command tried and the missing precondition. Do not report a skipped entry point as verified through a different one.
- Proof survives `$S stop $RUN`; check the proof dir after cleanup.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behavior. It then uses exactly four H2 sections in this order.

1. `Sub-features` lists short IDs with one line for each behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with control.sh` starts with `Preconditions:` and uses labeled bullets that pair each user action with an exact command and observable result.
4. `Gotchas` lists traps that can waste or invalidate a verification run.

Keep implementation details out of the map. Name only user paths, stable handles, required state, commands, and observable proof.

## Features

- [Overview](./overview.md) covers the main view: passive income against spending, assets, liabilities, the not-connected rows and the monthly costs typed in.
- [Returns](./returns.md) covers the Returns section at the foot of the Overview: the return over the accounts whose put-in is known, and one line per account.
- [Dashboard](./dashboard.md) covers net worth, the asset-class switch, the source rows and their staleness, spending, the currency toggle and the sync button (a dry run here).
- [Crypto](./crypto.md) covers the Crypto page: all crypto, then Coins, Exchanges and Wallets.
- [Stocks](./stocks.md) covers the Stocks page: the IBKR account and its stocks.
- [Cash withdrawals](./cash-withdrawals.md) covers recording, listing and deleting cash.
- [Other holdings](./other-holdings.md) covers adding a manual holding on the Update page and editing its value in Settings.
- [Trading](./trading.md) covers the trading page: a trading account's result against what was put in, its parts, over time, its deals and instruments.
- [Settings](./settings.md) covers the theme, the display currency and the manual holdings list.
- [Navigation](./navigation.md) covers the tab bar and header, the page icons and direct links.
- [Parallel requests](./parallel-requests.md) covers the check that a page's requests, sent at once, all answer.

Not mapped: the `/freshness` endpoint (API only), the account-file import commands (`python -m backend.binance_export`, `backend.coinex`, `backend.swissborg` and the other exchange statements, which need real exports and the public price service) and the history backfill and backup CLIs (real accounts or files outside the instance). The Capital.com statement command is driven in [Trading](./trading.md).
