# Bitget's past is counted from one account statement and one deposit, worked out and said so

## Status

accepted; amends ADR 0006, whose reasons for reading Bitget by GET only and for the gap before the first reading still hold

## Context & decision

ADR 0006 left Bitget's past unknown: the API serves 90 days, and the deposit and withdrawal lists answer empty for old
windows without saying whether nothing happened. The exports Bitget offers can hold no transaction. What can exist is
one deposit the app knows of (a credited transfer of the Bitget place in `crypto_place_credits`, its description
starting with its day) and an account statement, whose report date and total value in USD are read off the PDF by hand.
It lists no coin and no transaction.

The two are bound by the coins the app reads. If those coins were worth the statement's total on its report date, and
were worth the deposit on the day it arrived or the next, the deposit is read as spent on those coins at once and left
untouched since. This is worked out, not recorded: two dates agree and no ledger proves the days between.

**Recording** is a command, `python -m backend.bitget_history <report date> <total in USD>`, not part of the daily sync.

1. Check 2: the total lies in the range the coins were worth on the report date, from the sum of each coin's lowest
   Binance daily price (public `GET /api/v3/klines`, interval `1d`) to the sum of their highest. Check 3: the deposit
   lies in the range the same coins were worth on its day and the day after. A coin Binance has no candle for makes the
   check fail, saying which coin. A failed check refuses the statement, naming the check, and stores nothing.
2. The command rests on exactly one credited deposit, in a dollar coin, whose description starts with its day, and on a
   report date not before it.
3. The coins are the ones the last sync stored for Bitget's Spot and Funding accounts (`holdings`, source `bitget`),
   summed by coin; other accounts are not carried back. A Bitget the app has not read, or whose Spot and Funding hold
   nothing, is refused.
4. The report date, the total, the deposit's day and the coins are stored as one record in `history_records` (source
   `bitget`, dataset `statement`), replacing the one stored before, and Bitget's past is rebuilt.

**What was held.** Each month-end from the deposit's day, up to the day before the app first recorded Bitget (the day
its own readings take over), counts those coins in those quantities. The coins are kept as they were when the statement
was recorded: a later sync that reads other coins does not change the past already stored, as for MEXC (ADR 0018).

**What stays unknown.** The time before the deposit's day is a gap, as ADR 0006 stored it, with a reason that names the
date. The coins are never carried back past it.

**Said to be worked out.** The counted stretch is stored as a gap of the existing kind `partly_unexplained` ("counted,
but part of it the stored activity does not explain"), which the page already lists under the curve, with one sentence:
the balance is worked out, not recorded, counts the coins held when the statement was recorded, which fit that
statement and the first deposit, and no record shows the days between. No new kind and no page change.

**Valued at Bitget's own closes.** Each coin is valued at Bitget's close of it in USDT in each month that has ended
(`GET /api/v2/spot/market/history-candles`, granularity `1Mutc`, public: no key; its monthly candles reach back
before March 2024, checked on 22 December 2026), counted as USD like the sync counts
Bitget's USDT prices, then at the ECB's USD/CHF rate. In a month Bitget has no close of a coin it is valued at Binance's
close; with neither it is left out of that month and named in the output ("no market price, left out"), never counted
as zero silently. The pricing is shared with OKX's, KuCoin's and MEXC's (`history.reconstruct.ExchangePrices`).

Every request is a GET to a public path, without the key; no order, transfer or withdrawal path is reachable.

## Considered options

- **Wait for an export with transactions**: the exports came back empty, so there is nothing to replay.
- **Count the statement's total as one line at its report date**: it would leave every other month empty, while the
  coins say what the account held in between.
- **Carry the coins back before the deposit**: rejected. Nothing says what was held then.
- **Take the coins from the statement**: it lists none. The app's reading is the only source of quantities.

## Consequences

- The reading rests on the coins not having changed since the deposit. The two checks make that likely, not proven;
  the page says so, and a later statement or a different reading replaces the record.
- Every Bitget sync rebuilds the past from the stored statement, so it reads Bitget's public monthly candles of each
  coin held then. A failure keeps the last past and never fails the sync.
- Recording again replaces the stored coins with the ones read at that time, and the past with them: do it only with a
  statement whose total those coins fit.
- Without a stored statement nothing changes: the past is the gap ADR 0006 describes.
- Rollback: drop the statement record (`history_records` source `bitget`, dataset `statement`), then
  `python -m backend.history --reconstruct-only` puts the gap back.
