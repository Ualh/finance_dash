# KuCoin's balance is read from its API, over IPv4, by GET only, and its past starts at the first reading

## Status

accepted; amended by ADR 0017: KuCoin's past is rebuilt from its ledger, walked one day per request and proven whole
against what KuCoin holds

## Context & decision

KuCoin was a place (`backend.crypto_places`, key `kucoin`) held unmeasured, listed as not connected. A key
(key, secret and passphrase, in `.env`) is now enough to read it: `backend.sources.kucoin` signs each request
(key version 2: HMAC-SHA256 over timestamp, method, path and query, base64, and the passphrase signed the same
way with the secret) and lists every coin held in the Spot-side accounts (`/api/v1/accounts`: main, trade,
margin, high-frequency) and in the futures account (`/api/v1/account-overview` on the futures host, once per
settlement coin: USDT, USDC and XBT, which is Bitcoin). Each coin is valued at KuCoin's public tickers with the
price rules the Binance coins use (`binance.usd_price`), one line per account and coin, stored as holdings of
the source `kucoin` in the crypto class and replacing the previous ones on each sync. Isolated margin and Earn
are not read: margin trading is not enabled on the key's account and Earn holds nothing. A wallet kind the app
does not name is still counted: an account type it does not know shows under the type's own name.

The key is bound to the machine's IPv4 address, but the machine reaches KuCoin over IPv6 by default, with an
address that changes daily, and KuCoin refuses the key from it. KuCoin's requests go through their own
session (`IPv4Adapter`, in `backend.sources.ipv4`), whose sockets are bound to `0.0.0.0` so that urllib3 skips every IPv6 address of the
host. No other source's requests are touched, and a process-wide switch of the resolver is avoided for that
reason.

The key may carry more than read permission, so the module itself cannot do more: it only ever calls
`requests.Session.get`, and only for the paths in `READ_ONLY_PATHS`; any other path raises before a request is
made. Tests send a whole sync through the session and fail on any request that is not a GET to one of those
paths, or whose path names an order, a transfer or a withdrawal.

KuCoin serves its ledger (`/api/v1/accounts/ledgers`) one day per request and has no balance history, so no
balance in the past is rebuilt: the app's record of KuCoin starts the day it was first read, and the stretch
before is stored as a gap (`history_gaps`), which the curve lists as not counted. Nothing in the past is
invented.

A refused key (KuCoin answers HTTP 400 or 401 with a code such as 400003, or 400006 for an address it does
not allow) is told apart as `KeyRefused` so the dashboard says "refused the API key". The key, secret and
passphrase are only in headers, never in a URL, the log or the stored rows.

## Considered options

- **Force IPv4 for the whole process** (a patched resolver): rejected. It would change every other source's
  connections for the sake of one key.
- **Rebuild from the ledger**: rejected. One day per request means thousands of calls to cover an account's
  life, each coin then needs its own past price, and a stretch the ledger misses would end at an unknown
  balance, not a known one.
- **Read the futures account for USDT only**: rejected. A futures account is settled per coin, and Bitcoin
  futures would go uncounted without a word.
