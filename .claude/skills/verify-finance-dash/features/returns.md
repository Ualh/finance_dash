# Returns

The Returns section sits at the foot of the Overview, under the balance sheet. It answers what the accounts gained against the money put in: one return over the accounts whose put-in is known (the gain, the put-in, the worth now, and how much of what is held that covers), then one line per account. An account with a known put-in shows its return and opens to deposited, taken out, put in, value now and gain; one without says `Put in: not known` and why, and is left out of the total, never counted as zero. It follows the currency chosen for the page.

## Sub-features

- `ret-empty` says `Put in: not known` and `No account has a known put in yet.` while no account has a stored deposit or withdrawal.
- `ret-total` shows the total return (`+22.1%`), `Gain … on … put in, worth … now.`, `Over 1 of 5 accounts: … of the … you hold (14%).` and `Left out, put in not known: …`.
- `ret-account` lists each account with its value and return; a tap shows `Deposited`, `Taken out`, `Put in`, `Value now`, `Gain` and `Since <month>`.
- `ret-yearly` shows, small, under the total and under each return the yearly rate (`+11.7% a year`), or `No yearly rate: …` and why (the money was in for less than a year; no clear one).
- `ret-not-known` lists an account without a known put-in with the reason (`no deposit or withdrawal is stored`).
- `ret-assumed` names under the total the accounts that rest on something assumed (`Partly assumed, not proven: …`); opening one shows `Assumed: …`.
- `ret-closed` folds the accounts that hold nothing any more under `Closed or emptied (n)`; their gain or loss is in the total.
- `ret-currency` follows the USD/CHF toggle.

## How to get to it (user POV)

- Open the Overview (`/`) and scroll to `region "Returns"`.

## Driving it with control.sh

Preconditions:

- Baseline instance launched with `FD_VERIFY_ALLOW_FX=1` (a deposit is priced through the ECB rate of its day), 390 px wide, then `$S seed $RUN`: its BloFin account holds one invented USDT deposit.

- **Fresh state.** Before seeding, open `/`: `region "Returns"` has `"Put in: not known"`, `"No account has a known put in yet."`, an empty `list "Return of each account"`, and the three lines about how a return and its yearly rate are worked out.
- **Seeded.** Reload. The total reads a positive percent with `Gain` on `put in, worth` and `Over 1 of 5 accounts`; `Left out, put in not known:` names `Bitcoin wallets, IBKR, Binance, Bybit`. Read back with `$S api $RUN GET /returns`: `total.return_pct` is the percent shown, `total.gain_chf` equals `total.value_chf` minus `total.put_in_chf`, `total.counted` is `1`, and `total.yearly_rate_pct` is the `… a year` shown, the same as BloFin's.
- **An account.** `$S browser $RUN click "$($S ref $RUN 'DisclosureTriangle "BloFin')"` shows `Deposited`, `Taken out`, `Put in`, `Value now`, `Gain` and `Since Mar 2025`. The other four accounts read `Put in: not known` with their reason, and none shows a figure.
- **Assumed and closed.** Write `moves.json` in the scratch dir: an account `bybit` with an `assumed` sentence and one CHF deposit, an account `old` with one CHF deposit, `values` empty. Load it with `FINANCE_DASH_DB_FILE=<scratch db> .venv/bin/python -m backend.confirmed_moves <file>` and reload: Bybit has a return and its sentence, the total names it, and `Closed or emptied (1)` opens on `old` at −100.0%.
- **Currency.** Choose `button "USD"`: the Returns amounts print `$ …` and, with FX allowed, differ from the CHF ones by the real rate; choose `button "CHF"` again and check `$S sql $RUN "select value from settings where key='display_currency'"` prints `CHF`.
- **Proof.** A screenshot of `region "Returns"` open on `BloFin` and the `/returns` read-back.

## Gotchas

- Without `FD_VERIFY_ALLOW_FX=1` the deposit cannot be priced: the account reads `Put in: not known` and the total stays empty. Do not report the return as verified then.
- The figure moves with the day's ECB rate: assert the relations (`gain = value − put in`, the percent shown equals `return_pct`), not a fixed amount.
- A put-in is made from stored deposits and withdrawals. Binance needs an export file, IBKR its Flex history, Wise its statements: no fresh-instance user path writes them without a real account, so only an exchange seeded as above reaches `ret-account`.
- The page asks `/returns`, `/overview` and `/settings/theme` at the same time: see [Parallel requests](./parallel-requests.md).
