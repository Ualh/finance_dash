# MEXC's past is counted from a Spot Statement with no movement, valued at MEXC's own monthly closes

## Status

accepted; amends ADR 0010, whose reasons for reading MEXC over IPv4 by GET only still hold for every request

## Context & decision

ADR 0010 left MEXC's past unknown: the API serves 90 days, so the app's record of MEXC began the day it was first read.
MEXC's Account Data Export lists the spot account's movements from 1 October 2024 on (MEXC's help centre, read on 19
December 2026), in spreadsheets: Spot Statement, Order History, Trade History and Convert History. Each gives its period
in its name only.

A Spot Statement lists every movement of the spot account: trades, deposits, withdrawals, transfers, Earn and dust
conversions. With no row in it, nothing entered or left the account over the period, so what the account holds when
the app reads it is what it held from the period's first day to its last. Other statements, with rows to replay, are
not handled.

**Importing** is a command, `python -m backend.mexc_history <statement>`, not part of the daily sync.

1. It reads the period from the file's name (`-<first day>-<last day>.xlsx`) and refuses a name that gives none, a date
   that does not exist and a period that ends before it starts.
2. It checks the first sheet's headings against the Spot Statement's (`UID`, `Creation Time(UTC+01:00)`, `Crypto`,
   `Transaction Type`, `Direction`, `Quantity`) and refuses any other. It refuses a statement with any row below the
   headings, saying so plainly: replaying rows is not supported. The file is opened read-only and never stored.
3. The coins are the ones the last sync stored for MEXC's spot account (`holdings`, source `mexc`, lines labelled
   `MEXC Spot <coin>`); the futures account is not in a spot statement and is not carried back. A MEXC the app has not
   read, or whose spot account holds nothing, is refused.
4. It stores the period and the coins as one record in `history_records` (source `mexc`, dataset `statement`), replacing
   the one stored before, and rebuilds MEXC's past.

**What was held.** Each month-end from the month of the statement's first day, up to the day before the app first
recorded MEXC (the day its own readings take over), counts those coins in those quantities. If the statement ends
before that day, month-ends after its last day are not counted and the days between are a gap with the date. A
statement that starts mid-month counts from that month's end.

**What stays unknown.** The time before the statement's first day is a gap, as ADR 0010 stored it, with a reason that
names the date ("MEXC's Spot Statement starts on 1 October 2024, so its balance before that day is unknown."). The
coins are never carried back past it.

**Valued at MEXC's own closes.** Each coin is valued at MEXC's close of it in USDT in each month that has ended
(`GET /api/v3/klines`, interval `1M`, public: no key), counted as USD like the sync counts MEXC's USDT prices, then at
the ECB's USD/CHF rate. Many of the small coins MEXC lists are not on Binance, whose closes (`MarketPrices`) are the fallback. In a
month MEXC has no close of a coin, it is valued at Binance's close; with neither it is left out of that month and named
in the output ("no market price, left out"), never counted as zero silently. The pricing is shared with OKX's and
KuCoin's (`history.reconstruct.ExchangePrices`). MEXC's klines are opened on the first of the month at 00:00 UTC; the
month in progress is not used.

`GET /api/v3/klines` joins `READ_ONLY_PATHS`. Tests fail on any request that is not a GET to a read path, and one runs a
whole import and checks the klines are the only requests MEXC sees.

## Considered options

- **Replay the rows of a statement with movement**: out of scope. A statement with rows needs the trades, fees,
  conversions and transfers of ADR 0015's replay, which this change does not attempt.
- **Read the coins from the statement**: the file gives none; with no row there is nothing to read. The app's reading
  is the only source of quantities.
- **Carry the coins back before the statement's first day**: rejected. Nothing says what was held then.
- **Keep the statement's coins fixed forever**: they are what the account held when the statement was imported. A later
  sync that reads other coins does not change the past already stored; a later statement replaces it.

## Consequences

- The coins are as the last sync read them. Importing long after the statement's last day claims that nothing moved
  since then too: import soon after exporting, with a sync that follows the export.
- Every MEXC sync rebuilds the past from the stored statement, so it reads MEXC's public monthly klines of each coin
  held, without the key. A failure keeps the last past and never fails the sync.
- Without a stored statement nothing changes: the past is the gap ADR 0010 describes.
- Rollback: the statement record and the past it produced can be dropped (`history_records` source `mexc`, dataset
  `statement`), then `python -m backend.history --reconstruct-only` puts the gap back.
