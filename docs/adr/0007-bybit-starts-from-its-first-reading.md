# Bybit is only ever read, and its past starts at the first reading

## Status

accepted

## Context & decision

Bybit was a place (`backend.crypto_places`, key `bybit`) held unmeasured, listed as not connected.
`backend.sources.bybit` now reads it with the key and secret in `.env`: each request is a GET signed
with hex HMAC-SHA256 over timestamp, key, receive window and query string (v5 headers `X-BAPI-*`).
The coins of the master's three accounts are read: the unified account (`/v5/account/wallet-balance`, each coin at
its equity, so a position's gain counts), the funding account
(`/v5/asset/transfer/query-account-coins-balance`) and earn positions (`/v5/earn/position`, flexible
savings and on-chain). The key is the master account's, and each of its sub-accounts is read too: the
list of sub-accounts (`/v5/user/query-sub-members`), then each one's overview
(`/v5/asset/asset-overview` with its `memberId`), which lists every account it has with each coin's
equity, stored as its own lines (`Bybit <username> Funding USDT`). The funding endpoint cannot stand in
for it: for a sub-account's unified account it wants the coins named up front. They are valued at
Bybit's public spot tickers with the price rules the Binance
and Bitget coins use (`binance.usd_price`) and stored as holdings of the source `bybit`, one line per
coin, in the crypto class, replacing the previous ones on each sync. An exchange place leaves the
Overview's not-connected list once its source (named like the place key) has a stored reading.

The owner's key is not read-only: it also holds trading and transfer permissions. The reader therefore
cannot rely on the key to stay harmless. `_get` is the only function that sends a request; it sends
GET only and refuses any path outside `READ_ENDPOINTS` before sending. A test runs a whole sync below
`requests` (at the transport adapter) and fails if any other method or path is sent, if a known
order, transfer or withdrawal path is in the list, or if the source uses a writing `requests` call.
A path joins `READ_ENDPOINTS` only with a test that reads it through that whole sync.
The key and secret are only in headers, never in a URL, the log or the stored rows.

Bybit offers no endpoint for past balances. Its transaction log lists only the unified account, so it
cannot give a balance across the funding and earn accounts, and no balance in the past can be shown to
be right from it. None is rebuilt: the app's record of Bybit starts the day it was first read, and the
stretch before is stored as a gap (`history_gaps`), which the curve lists as not counted. Nothing in the
past is invented. The Bitget and Bybit gaps share one rule
(`reconstruct.unrebuildable_reconstruction`) and differ only in their wording.

A refused key (code 10003, 10004, 10005, 10010 or 33004) is told apart as `KeyRefused` so the dashboard
says "refused the API key".

## Considered options

- **Rebuild from the unified account's transaction log**: rejected, for the reason above.
- **Value the unified account by Bybit's own `usdValue`**: rejected. It would price some coins at zero
  that a spot pair prices, and the other two accounts carry no valuation; one price source keeps the
  lines comparable.
- **Refuse to read with a key that can do more than read**: rejected. The owner's key is that key; the
  guarantee that matters is that the app only sends reads, and a test holds it.
- **A zero reading shows as not connected**: rejected. Accounts read and found empty store one zero
  Unified line, so "no reader exists" is never said of a key that works.
