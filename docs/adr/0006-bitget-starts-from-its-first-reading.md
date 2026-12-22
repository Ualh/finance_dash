# Bitget's balance is read from its API, and its past starts at the first reading

## Status

accepted; amended by ADR 0019: a recorded account statement and deposit move the start of Bitget's past back to the
deposit's day, said to be worked out

## Context & decision

Bitget was a place (`backend.crypto_places`, key `bitget`) held unmeasured, listed as not connected.
A read-only key (key, secret and passphrase, in `.env`) is now enough to read it: `backend.sources.bitget`
signs each request (HMAC-SHA256 over timestamp, method and path, base64) and asks
`/api/v2/account/all-account-balance` for every account the key sees. Spot and Funding are read coin by
coin and valued at Bitget's public tickers with the price rules the Binance coins use
(`binance.usd_price`: stablecoins at 1 USD, then the ECB's USD rate); every other account (futures,
earn, bots, margin) is one line at Bitget's own USDT valuation, so a wallet kind the app does not model
is still counted. The lines are stored as holdings of the source `bitget`, in the crypto class, and
replace the previous ones on each sync. An exchange place leaves the Overview's not-connected list
once its source (named like the place key) has a stored reading.

Bitget serves its account bills and fills for the last 90 days only (older windows are refused), and
the deposit and withdrawal lists answer empty for old windows without saying whether nothing happened or
nothing is kept. No balance in the past can be shown to be right from them, so none is rebuilt: the
app's record of Bitget starts the day it was first read, and the stretch before is stored as a gap
(`history_gaps`), which the curve lists as not counted. Nothing in the past is invented.

A refused key (Bitget answers HTTP 400 with a code such as 40037, not 401) is told apart as
`KeyRefused` so the dashboard says "refused the API key". The key, secret and passphrase are only
in headers, never in a URL, the log or the stored rows.

## Considered options

- **Rebuild from the 90 days Bitget serves**: rejected. Walking back from today across a window that
  starts mid-life ends at an unknown balance, not a known one.
- **One line per account only, as for Binance's wallets**: rejected for Spot and Funding, where the
  coins are what the owner holds; kept for the accounts whose contents the app does not read.
- **A zero reading shows as not connected**: rejected. An account read and found empty stores one zero
  Spot line, so "no reader exists" is never said of a key that works.
