# KuCoin's past is rebuilt from its ledger, walked one day per request and proven whole against what KuCoin holds

## Status

accepted; amends ADR 0008, whose reasons for reading KuCoin over IPv4 by GET only still hold for every request

## Context & decision

ADR 0008 left KuCoin's past unknown. It rejected rebuilding from the ledger because one day per request meant
"thousands of calls", each coin then needed its own past price, and a stretch the ledger missed would end at an
unknown balance.

A read of the ledger on 19 December 2026 showed otherwise (KuCoin API docs, read that day,
https://www.kucoin.com/docs-new/rest/account-info/account-funding/get-account-ledgers-spot-margin):

- `GET /api/v1/accounts/ledgers` takes at most one day per request (a wider one is refused: "The query time range
  cannot exceed 1 day"), and 500 rows a page.
- Walking it from 1 January 2024 to that day takes about 1,100 requests. KuCoin weighs one request 2 against 2,000
  every 30 seconds, so the command spaces them a tenth of a second apart, far inside that limit; each answer took
  about a second to arrive, so the walk took about twenty minutes.
- KuCoin's docs say the ledger "supports up to 1 year of historical data". It served 2.7 years that day: the
  account's first row, in March 2024, was still there. KuCoin may start enforcing its stated limit at any time, so the
  rows are stored once read.
- Each row's `balance` reads "0": the docs call it deprecated. So, unlike OKX's bills (ADR 0016) and CoinEx's export
  (ADR 0014), no row can be checked against the one before it.
- `amount` is the whole change, fee included, and `direction` says whether it came in or went out. Replaying the rows
  from the empty account gave what KuCoin held that day: every coin to the unit, and four hundred-millionths of a
  USDT more dust than KuCoin keeps.

**Walking the ledger** is a command, `python -m backend.kucoin_history`, not part of the daily sync. It sends GET
requests only, to the read paths of ADR 0008's list, which gains the ledger and the public candles. Tests parse the
KuCoin modules and fail on any other method, and fail if a whole walk sends anything but GETs to those paths.

1. It walks the ledger one day per request from 1 January 2024 (`--since` another day) to now. A full page splits the
   day in two (`history.engine.WindowedDataset`).
2. Every row is stored once under KuCoin's `id` in `history_records` (source `kucoin`, dataset `ledgers`), and the walk's
   position after every day, so a run that stops resumes there and a run again stores nothing twice.
3. **The closing check.** It reads what each account holds, as the sync does (`GET /api/v1/accounts` and the futures
   account), and replays the stored rows from the empty account. The two must be equal for every account and coin, to
   the eighth decimal, or differ by less than a US cent's worth at KuCoin's current tickers. KuCoin keeps a balance to
   fewer decimals than its rows' amounts add up to: on 19 December 2026 the replay gave 0.00003081 USDT of dust where
   KuCoin held 0.00003077, and every other coin to the unit. A coin no pair prices must match to the eighth decimal.
   The replay must also never take a coin below zero: an account older than the walk can end at what KuCoin holds
   after spending what it held before the first row walked. A row missing, an account older than the walk, or an
   account the ledger does not cover (futures,
   the high-frequency account, whose ledger KuCoin keeps apart) all fail it. Only then is the ledger marked whole (the
   `kucoin.ledger` cursor, at the time it was read up to). When it fails, the run names each account and coin that
   differs and exits 1, and the past stays the gap ADR 0008 describes.

The check stands in for the per-row balance KuCoin no longer gives. It compares with KuCoin's balances read right
after the walk, not with the first reading the app stored, because the app keeps no coin quantities of that reading,
only its value: what KuCoin holds now, after every row, proves the same thing more exactly.

**What was held.** Each coin's balance in each account at each month-end, as the replay gives it, from the month of
the first row. The months from the day after the ledger was read until the first recorded snapshot are a gap. The
replay starts from the empty account, so no gap precedes the first row.

**Valued at KuCoin's own prices.** Each coin is valued at KuCoin's close of it in USDT on the last day it traded in
each month (`GET /api/v1/market/candles`, daily candles, public: no key), then at the ECB's USD/CHF rate. Daily candles
give the close of the month's last trading day; KuCoin has no monthly candle, and a weekly one runs past the month's
end. Binance lists few of the small coins held on KuCoin. In a month KuCoin has no candle of a coin, it is valued at
Binance's close, like the other accounts; with neither, it is left out that month and named in the output, never
guessed. The pricing is shared with OKX's (`history.reconstruct.ExchangePrices`).

## Considered options

- **Keep the past unknown** (ADR 0008): rejected. The walk takes minutes, and the closing check proves it whole.
- **Weekly candles**: rejected. A week's close falls up to six days after the month's end; a day's falls on it.
- **Check against the first stored reading**: not possible as such. The app stores that reading's value, not its coins;
  KuCoin's balances read after the walk are the same proof.
- **An exact check, to the eighth decimal**: rejected. KuCoin's own rounding of dust fails it, worth a millionth of a
  cent. A cent stays far below any row a real trade, deposit or transfer leaves out.
- **Walk the ledger at every sync**: not needed. The past ends at the first recorded snapshot. The command walks up to
  the day it runs, and the months after that day until the first snapshot are a gap.

## Consequences

- The futures and high-frequency accounts have ledgers of their own that this walk does not read. While either holds
  anything, the closing check fails and the past stays unknown; reading them is a later change.
- A row KuCoin stops serving after it is stored is kept: the replay reads the stored rows.
- A later run whose check fails (the futures account now holds something, say) unmarks the ledger: the next rebuild
  puts the gap back until a run's check holds again. A past that no longer matches what KuCoin holds is not shown as
  proven.
- Every KuCoin sync rebuilds the past, as OKX's does, so it reads KuCoin's public daily candles of each coin the ledger
  held: a few requests per coin, without the key.
