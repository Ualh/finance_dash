# OKX's balance is read from its API, over IPv4, by GET only, and its past starts at the first reading

## Status

accepted; amended by ADR 0016: OKX's past is rebuilt from its bills, and one request, asking OKX for a quarter's file
of bills, is a POST

## Context & decision

OKX was a place (`backend.crypto_places`, key `okx`) held unmeasured, listed as not connected. A key (key,
secret and passphrase, in `.env`) is now enough to read it: `backend.sources.okx` signs each request
(HMAC-SHA256 over an ISO-8601 millisecond UTC timestamp, the method, the path and its query, base64) and reads
four parts of the account, one line per coin in each:

- **Trading** (`/api/v5/account/balance`): the equity of each coin, at OKX's own USD value (`eqUsd`), which also
  prices a coin no spot pair quotes. A coin OKX gives no value for is priced like the other parts.
- **Funding** (`/api/v5/asset/balances`).
- **Earn** (`/api/v5/finance/savings/balance`): Simple Earn flexible savings.
- **Staking** (`/api/v5/finance/staking-defi/orders-active`): the amount invested in each active order.

Funding, Earn and Staking are valued at OKX's public spot tickers (`/api/v5/market/tickers?instType=SPOT`) with
the price rules the Binance coins use (`binance.usd_price`), then the ECB's USD/CHF rate. The lines are stored as
holdings of the source `okx` in the crypto class and replace the previous ones on each sync. A coin no pair
prices is left out and named in the app log.

OKX's own valuation (`/api/v5/asset/asset-valuation`, in USD, per part of the account) is read as a check, not as
a source of value: a part it puts above zero while nothing was read in the matching account (its legacy Classic
account, or an Earn product that is not read, such as fixed-term Simple Earn) is named in the app log, so
value the reader misses is never silent.

The key is bound to the machine's IPv4 address, but the machine reaches OKX over IPv6 by default, with an address
that changes daily, and OKX refuses the key from it (code 50110). OKX's requests go through their own session,
built with the same `IPv4Adapter` as KuCoin's (`backend.sources.ipv4`), whose sockets are bound to `0.0.0.0` so
that urllib3 skips every IPv6 address of the host. No other source's requests are touched. OKX also answers
Python's default User-Agent with 403, so every request names itself.

The key may carry more than read permission (OKX lets one key hold trade and withdraw permission too). The
module itself cannot use them: it only ever calls `requests.Session.get`, and only for the paths in `READ_ONLY_PATHS`; any other path
raises before a request is made. Tests send a whole sync through the session and fail on any request that is not
a GET to one of those paths, or whose path names an order, a transfer, a withdrawal, a purchase, a redemption or
a conversion. A key with read permission only would do the same work and is what the README asks for.

OKX has no balance history (its bills endpoints list movements, not balances, and only for a limited time), so
no balance in the past is rebuilt: the app's record of OKX starts the day it was first read, and the stretch
before is stored as a gap (`history_gaps`), which the curve lists as not counted. Nothing in the past is
invented.

A refused key (OKX answers HTTP 401 with a code such as 50110 for an address outside the whitelist, 50111 for an
unknown key, 50113 for a wrong signature) is told apart as `KeyRefused` so the dashboard says "refused the API
key". The key, secret and passphrase are only in headers, never in a URL, the log or the stored rows, and OKX's
refusal text, which carries the caller's address and the key's id, is not logged.

## Considered options

- **Value every coin at the public tickers, trading account included**: rejected. OKX's own USD value covers
  coins and derivative equity no spot pair prices, and is what OKX itself shows as the account's worth.
- **Take each part's total from `asset-valuation`**: rejected. It has no coins, and the Overview lists holdings
  coin by coin like the other exchanges.
- **Force IPv4 for the whole process**: rejected for the reason given in ADR 0008.
