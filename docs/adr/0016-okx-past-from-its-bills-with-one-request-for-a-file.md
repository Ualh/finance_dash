# OKX's past is rebuilt from its bills, and one request to OKX is not a GET: the one asking for a quarter's file

## Status

accepted; amends ADR 0009, whose reasons for reading OKX by GET only still hold for every other request

## Context & decision

ADR 0009 sends OKX only GET requests, to a fixed list of read paths. The key the owner uses may also hold trade and
withdraw permission, and a GET cannot use them. It also left OKX's past unknown: before the app first read OKX, the
curve lists OKX as not counted.

OKX does keep the past, as bills: every change to a coin's balance in an account, each with the balance after it
(OKX API v5 docs, read 19 Dec 2026, https://www.okx.com/docs-v5/en/):

- **Funding account**: `GET /api/v5/asset/bills-history`, every bill since 1 February 2021 (`#funding-account-rest-api-asset-bills-history`).
- **Trading account, last three months**: `GET /api/v5/account/bills-archive` (`#trading-account-rest-api-get-bills-details-last-3-months`).
- **Trading account, each quarter before**: a file OKX prepares only once asked.
  `POST /api/v5/account/bills-history-archive` with `year` (4 digits) and `quarter` (`Q1` to `Q4`) asks for it
  (`#trading-account-rest-api-apply-bills-details-since-2021`). OKX answers whether the file exists already and
  prepares it, usually within two hours. It takes 12 such requests a day and keeps a file for 30 days.
  `GET /api/v5/account/bills-history-archive` with the same year and quarter gives the file's link once it is ready
  (`#trading-account-rest-api-get-bills-details-since-2021`). The link is a zipped CSV, newest first, with the same
  fields as the bills served by GET.

On 19 December 2026 the owner chose to use the API for this: the app may send OKX that one POST, and no other
request that is not a GET.

**The one POST.** `backend.sources.okx.apply_for_bills_archive(year, quarter)` is the only call in the OKX client
that is not a GET. Its path is a constant. Its body is built from a year between 2021 and 9999 and one of the four
quarter names, and nothing else: OKX's optional `type` filter is never sent. Anything else raises before a request
is made. The request only asks OKX to write a file of bills that already happened. It names no order, instrument,
amount, address or account to move anything to, so it cannot trade, transfer or withdraw. Its answer is whether the
file exists, and a time.

Tests make it hold:

- the code of both OKX modules is parsed, and the test fails if any call in them sends another method;
- a whole sync sends only GETs to the read paths;
- a whole load of the bills sends only GETs to the read paths, the one POST, and GETs of the file links;
- the POST's body is exactly the year and the quarter, and is signed over (timestamp, `POST`, path, body);
- a year or quarter outside the allowed values is never sent.

The file's link points to OKX's storage host, not to its API. It is downloaded by GET without the key's headers, and
only over https.

**Loading the bills** is a command, `python -m backend.okx_history`, not part of the daily sync, which stays GET only:

1. It reads the funding bills.
2. It asks for each ended quarter's trading file, from the quarter of the first funding bill on. A quarter already
   stored, or already asked for, is not asked for again.
3. It waits for the files, then downloads and stores them.
4. It reads the trading bills of the current quarter.

Every bill is stored once under OKX's `billId` (`history_records`, datasets `funding_bills` and `trading_bills`).
Before the bills count, each coin's balance in each account must follow from its previous bill, as the CoinEx import
checks its export (`backend.history.balances`). A missing bill refuses them. Only then is the `okx.bills` cursor set,
at the time they were read up to.

**What was held.** OKX's balance after the last bill by each month-end counts, in each of:

- the funding account;
- the trading account;
- each isolated margin position, at its position-level balance;
- an Earn account built from the funding bills' moves into and out of Simple Earn flexible (types 75 and 76) and
  on-chain earn and staking (80 and 82). OKX pays some Earn interest inside the position, so a move out can bring
  back more than went in. That excess counts from that day, and each month-end it may have been earned in, back to
  when the position was opened, is stored as a `partly_unexplained` stretch, as for Binance (ADR 0015, shared in
  `backend.history.earn`).

A funding bill moving coins into a product these bills cannot follow (Dual Investment, fixed Simple Earn, ETH, SOL
and BTC staking, loans' collateral, and others) refuses the bills and names its type, rather than losing the coins.

The bills start from the empty account, so no gap precedes them, unless a coin's first bill starts from a balance. The
months from the day after the bills were read until the first recorded snapshot are a gap. Until the bills are
loaded, the past stays the gap ADR 0009 describes.

**A renamed coin keeps its balance.** A coin renamed 1:1 gets no bill for the rename: TON became GRAM on 15 June
2026, and the bills end with TON while OKX holds the same amount of GRAM. Bills are read under the coin's current
name (`backend.assets.RENAMED`, which the Binance records already use), so the balance carries on.

**Valued at OKX's own index.** Each coin is valued at OKX's index of it in USD at each month's close
(`GET /api/v5/market/history-index-candles`, monthly UTC candles, public: no key;
`#public-data-rest-api-get-index-candlesticks-history`), then at the ECB's USD/CHF rate. The index keeps its ticker's
whole past, so a renamed coin is valued under its old ticker before the rename: OKX quotes no TON-USDT pair any more,
but the TON-USD index goes back to 2022. Binance lists some coins held on OKX only later (TON from August 2024). In a
month OKX keeps no index of a coin, it is valued at Binance's close, like the other accounts.

## Considered options

- **Keep GET only and leave OKX's past unknown**: rejected by the owner on 19 December 2026. The GET routes reach
  three months of trading bills; OKX's account dates back to February 2024.
- **Download the files from OKX's website by hand**: possible, but the owner chose the API. The POST is narrow, and
  tests hold it to that.
- **Replay trades forward from the empty account**, as Binance's export is: not needed. Every bill carries the
  balance after it, which is exact and lets missing bills be found.
- **Read the bills at every sync**: not needed. The past ends at the first recorded snapshot. The command reads
  them up to the day it runs, and the months after that day until the first snapshot are a gap.
- **Value OKX's coins at Binance's closes**: rejected. It leaves out the months before Binance listed a coin.
- **Value them at OKX's spot pairs (`GET /api/v5/market/history-candles`)**: rejected. A renamed coin's old pair is
  gone with its past (TON-USDT), while its index keeps it.

## Consequences

- An isolated margin position counts at its margin balance. The unrealised profit or loss of a position still open
  at a month-end is not in that month's value. It is realised in the account's balance when the position closes.
- OKX takes 12 requests for files a day, so a run asks for at most 12 quarters. More ended quarters than that need
  the command run again the next day.
