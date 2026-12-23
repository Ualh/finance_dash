# CoinGecko prices a held coin Binance does not list, under an id proven for its source

## Status

accepted. Replaces one point of [0014](0014-coinex-from-its-balance-history-export.md): the rejection of a price
aggregator.

## Context & decision

ADR 0014 priced every coin from Binance only, and left a coin Binance has no price for at zero. SwissBorg joined with
coins (its own BORG, ATH, CARV, a gold token) that count as zero for that reason. The owner has chosen CoinGecko as a
second source, for the exported accounts (`backend.exported_account`: CoinEx, SwissBorg).

- **Binance first.** CoinGecko is asked only for a held coin Binance has no price for, in one GET for all of them
  (`sources.coingecko`).
- **Keyless, GET only, ids and currency only.** No account, no key. A request carries coin ids and `vs_currencies=usd`
  (or `vs_currency`, `days`, `interval` for the history) and no amount, account, name or identifying header. Keyless
  access is about 5 calls a minute shared by everyone behind an address and its history reaches back 365 days
  ([docs](https://docs.coingecko.com/docs/keyless-public-api)), so requests are paced 13 seconds apart. CoinGecko
  asks for attribution where its data is shown: the page's note says the coins count at CoinGecko's price.
- **A ticker is not an identity.** Many coins share one ticker on CoinGecko, and the wrong one puts a false amount in
  the total. `sources.coingecko.IDS` maps (source, ticker) to a CoinGecko id, and an entry is added only once proven: the
  CHF value the source's own statement gives for a trade matched CoinGecko's price that day, or the project's own site
  or contract as CoinGecko lists it matched what the source says. A coin with no entry is not asked for, and stays at
  zero and named on the page. NFT claims and share holdings stay unpriced.
- **When CoinGecko does not answer, the import still finishes.** A coin the answer lacks, or every coin when there is no
  answer, keeps the last price read (`fx_rates`, source `coingecko-spot`) and the page says so with its day; a coin
  never priced is named as not counted. A failure never turns a priced coin into zero without saying so. If the
  history cannot be read, the past is left as it was ("not rebuilt"), as for any other missing price.
- **The past** counts such a coin at CoinGecko's month end (`history.reconstruct.GeckoPrices`) for the months its free
  history covers, about one year; the months before leave the coin out, and the page's note says so. Month ends are
  stored (`fx_rates`, base `coingecko:<id>`) and the history is read again at most once a month per coin.
  Recorded daily snapshots are never rewritten.
- **Valuing again without the file.** `python -m backend.swissborg --stored` values the stored statement again at today's
  prices and rebuilds the past, so a change in the map or in CoinGecko's answers does not need a new export.

## Considered options

- **Keep Binance only** (ADR 0014): the owner chose to count these coins instead.
- **Match by ticker**: rejected; a wrong coin puts a false amount in the total (SwissBorg's MXNA matches only an
  unrelated coin, and CoinEx's ASTRO, CROWN and HOPPY each match many).
- **A paid or demo key for older history**: rejected for now; keyless covers the year that matters, and older months
  stay without these coins.
