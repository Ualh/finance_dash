# The Crypto page lists each coin once, over every place that holds it, with the cost known of it

## Status

accepted; amended by ADR 0026: SwissBorg's coins have the cost its statement proves, and a Binance withdrawal hands its
cost to the deposit it is proven to have become

## Context & decision

The Crypto page listed Binance's coins, then the Bitcoin wallets, then the exchanges with stored flows. A coin held at
three places showed three times, or not at all where the place had no section, so the page could not say what each coin
is worth or made. It now opens on one list of coins, each once, and a switch shows the same page by coin, by exchange or
by wallet (`backend.crypto_holdings`, `GET /crypto/holdings`).

- **The list adds up to the headline.** It is built from the holdings the crypto headline sums: every shown source whose
  class is crypto. A source that gives only a total (Capital.com, a whole-account line such as "Bitget Futures", a
  holding typed by hand) is one line saying so, never split by guess and never dropped. Binance gives its coins apart
  from its wallet totals; what the totals hold beyond the coins (a wallet not read coin by coin, a coin no market
  prices, a valuation of another moment) is one Binance line not split by coin. A coin a ledger holds but no market
  prices appears with its quantity and no worth.
- **A ticker is not an identity.** Lines merge into one coin only when they are the same coin:
  - a coin in `SAME_COIN_EVERYWHERE` (BTC, ETH, SOL, AVAX, DOGE, USDT, USDC): the native coin of its own chain, or its
    issuer's dollar token, listed under that ticker by every exchange the app reads. On the owner's data Bitget's own
    market priced its SOL and AVAX within a quarter of a percent of Binance's price;
  - a coin an exported account (CoinEx, SwissBorg) values at Binance's price for its ticker: the total already counts it
    as Binance's coin. One it values at CoinGecko's price is the coin of that proven id (ADR 0021), not of the ticker;
  - Binance's own tickers are already one per coin (`assets.binance_asset`: an Earn position `LDSOL` is SOL, a renamed
    ticker is its new one).

  Otherwise one ticker at two places stays two coins, and each names the other place, so the owner sees why. A staked
  or forked version (BETH, ETHW) is its own coin. A coin joins the set only once proven the same way.
- **The cost of a merged coin is the cost known of it.** Binance knows a coin's cost unless most of it is not in its
  history (`backend.coins`); a Bitcoin wallet knows the cost of the part Binance sent it (`backend.wallet_cost`);
  SwissBorg knows the cost of the part its statement proves (`backend.place_cost`, ADR 0026); no other place knows a
  coin's cost. When the cost is known for all of the coin, the page gives its change in percent.
  When it is known for part of it, the page gives the profit of that part in CHF, labelled with that part's quantity,
  and never a percentage over the whole. With no known cost it says so.
- **A move between the owner's places is neither a gain nor a cost.** A Binance withdrawal to a wallet, or to a
  SwissBorg deposit it is proven to be, hands the cost it took out of Binance to where it arrived, its fee included, so
  the known cost stays what was paid. A move nothing proves (or to an exchange that keeps no cost) takes its cost out of
  Binance and brings none: those coins are outside the known part, so no gain is made of them.
- **The owner picks the order of the coins.** Largest worth first unless the owner picks profit in CHF or in percent,
  either way, or name (`orderCoins` in `frontend/src/lib/coins.ts`). In a profit order each coin shows the profit it is
  ordered by, of the part whose cost is known: in percent that is a percentage over that part, labelled `Part`, never
  over the whole. A coin without that profit (no known cost, no price, or in percent a cost of nothing) comes after
  every coin with one, never counted as zero. Small coins stay folded except where the order measures them, so a
  large loss on a coin now worth little can still be found; the folded line and the lines not split by coin stay last.
  The order is kept in the browser, as the switch is.
- **The switch is the owner's.** It stays at `/crypto` and the choice is kept in the browser, so it survives a reload.

## Considered options

- **Merge by ticker**: rejected. One ticker can be two coins, and a wrong merge puts one coin's price on another.
- **Prove identity at run time by comparing prices**: rejected. Statement accounts are valued on their import's day,
  so a fair price gap could split a coin. A proven list does not change with the market.
- **One percentage for the merged coin, counting unknown costs as zero**: rejected. Coins with no known cost would show
  as pure profit.
- **A route per view (`/crypto/exchanges`)**: rejected. The owner keeps one address.
