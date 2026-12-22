# MEXC's balance is read from its API, over IPv4, by GET only, and its past starts at the first reading

## Status

accepted; amended by ADR 0018: a Spot Statement with no movement moves the start of MEXC's past back to the statement's
first day

## Context & decision

MEXC was a place (`backend.crypto_places`, key `mexc`) held unmeasured, listed as not connected. A key (key
and secret, in `.env`) is now enough to read it: `backend.sources.mexc` lists every coin held in the spot
account (`/api/v3/account`, signed: HMAC-SHA256, hex, over the query string with its timestamp and
`recvWindow`, appended as `signature`, the key in the `X-MEXC-APIKEY` header) and in the futures account
(`/api/v1/private/account/assets` on the futures host, signed over the key and the request time, equity per
settlement coin). Each coin is valued at MEXC's public spot prices (`/api/v3/ticker/price`) with the price
rules the Binance coins use (`binance.usd_price`), one line per account and coin, stored as holdings of the
source `mexc` in the crypto class and replacing the previous ones on each sync. MEXC has no endpoint for its
other products (Earn, staking), so they are not read.

The key is bound to the machine's IPv4 address. MEXC's requests go through their own session, built like
KuCoin's and OKX's (`backend.sources.ipv4`, ADR 0008): sockets bound to `0.0.0.0` so that urllib3 skips every IPv6
address of the host. No other source's requests are touched.

The key may carry more than read permission (MEXC reports `canTrade` and `canWithdraw` for it), so the module
itself cannot do more: it only ever calls `requests.Session.get`, and only for the paths in
`READ_ONLY_PATHS`; any other path raises before a request is made. Tests send a whole sync through the session
and fail on any request that is not a GET to one of those paths, or whose path names an order, a transfer or
a withdrawal.

MEXC has no balance history, so no balance in the past is rebuilt: the app's record of MEXC starts the day it
was first read, and the stretch before is stored as a gap (`history_gaps`), which the curve lists as not
counted. Nothing in the past is invented.

A refused key is told apart as `KeyRefused` so the dashboard says "refused the API key": spot answers HTTP 400
with a code (10072 unknown key, 700002 wrong signature, 700006 address not allowed, and the like), the futures
host answers HTTP 200 with `success: false` and code 602. The secret never leaves the process and the key is only in a header; the
signature, which expires with `recvWindow`, is in the spot URL.

## Considered options

- **Read the spot account only**: rejected. The futures account is readable with the same key and would go
  uncounted without a word if it ever held something.
