# CoinEx is read from its balance history export, and a coin no price reaches counts as zero

## Status

accepted. The rejection of a price aggregator below is replaced by [0021](0021-coingecko-prices-coins-binance-does-not-list.md),
and the value carried unchanged between two imports by [0029](0029-imported-accounts-are-priced-by-every-sync.md): the
coins are still the last import's.

## Context & decision

CoinEx was a place (`backend.crypto_places`, key `coinex`) held unmeasured, listed as not connected. CoinEx's
API turns this machine's requests away (even its public market prices answer 503), so no key can read it. The
owner exported CoinEx's balance history instead: one spreadsheet
whose rows are `Time`, `Account`, `Operation`, `Coin`, `Asset change` and `Balance`, newest first, from the first
deposit on.

`python -m backend.coinex <file.xlsx>` imports it (`backend.coinex`, `backend.history.coinex`):

- **Checked before stored.** Each row's balance must follow from the coin's previous balance and the row's change
  (CoinEx's own rounding, a unit in the eighth decimal, is allowed), and no balance may be below zero. A file that
  fails is refused whole, so an export with rows missing never becomes a wrong balance.
- **Replaced whole.** The rows are kept in `history_records` (source `coinex`, dataset `balance_history`), and an
  import replaces the stored export entirely, as it replaces the holdings. An export taken after CoinEx was
  emptied brings it to zero; nothing from an earlier export lingers. Between two imports the daily snapshot carries
  the last import's figure, and those recorded days are never rewritten, so money moved out of CoinEx counts there
  too until the next import.
- **Today.** Each coin held after the last row is a holding of the source `coinex` (`source_type` `statement`, as Capital.com's),
  valued at Binance's latest price with the rules of `binance.usd_price` (stablecoins at 1 USD), then the ECB's
  USD/CHF rate; a coin Binance has no price for is not counted. The import records today's snapshot, so CoinEx joins the curve from that day.
- **The past.** Each month-end before the import is rebuilt from the export (`coinex_reconstruction`): every coin's
  balance by then, valued at Binance's month close like the Binance coins. When the export starts with coins
  already held, the stretch before its first row is a gap.
- **A coin Binance has no price for counts as zero**, today and in the past, and the page says so: the Overview lists every
  coin CoinEx holds with its amount, and CoinEx's note names the coins not counted. Freshness lists CoinEx as
  a `statement` source, stale after 35 days like any figure, with "export again and import it" as what to do.

Small coins bought on CoinEx (meme coins, coins of small chains) are often not on Binance, nor on the other
exchanges the app reads. Their
value is left out rather than guessed: the export is what CoinEx held, and the note is what the app could not
value.

## Considered options

- **Wait for a key**: rejected. CoinEx refuses this machine, and the account will close.
- **Type CoinEx in by hand on the Update page**: rejected. One CHF figure loses the coins and the past, and the
  stale reminder would ask for a figure the owner cannot read anywhere once CoinEx is gone.
- **Price small coins from a price aggregator (CoinGecko)**: rejected. It is one more service told which coins the
  owner holds, its ids must be matched to CoinEx's tickers by hand, and its free history reaches back one year only.
  A coin's value comes only from Binance, whose prices the app already reads for every coin.
- **Append each export's new rows to the stored ones**: rejected. An export has no row ids, so rows could not be
  matched without guessing. Replacing the whole export is exact; one that starts late leaves a gap before its
  first row instead of a made-up balance.
