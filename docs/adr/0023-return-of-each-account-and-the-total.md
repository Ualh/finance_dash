# The return of each account and of the total: the gain against the money put in, only where the put in is known

## Status

accepted; amended by [0030](0030-a-yearly-rate-beside-each-return.md): a yearly rate stands beside each return

## Context & decision

The app knew what was put into IBKR (Stocks page), into the exchanges with stored flows (Crypto page) and into
Capital.com (Trading page), each on its own page, and no return for Binance, the wallets or the whole. The Overview
shows the return of each account and of the total (`backend.returns`, `GET /returns`).

- **One method.** An account's put in is its deposits less its withdrawals, each at its own day's value in CHF; its
  gain is its value now less the put in; its return is the gain divided by the put in, over the whole time held,
  and the page says so in one sentence. More taken out than put in gives a gain and no percent.
- **One owner per kind of record.** IBKR's put in stays `backend.stocks` (its base currency at the ECB rate of the
  day). Every other account whose deposits and withdrawals are all stored reads them in `backend.flows`, priced by
  `flows.put_in` (a stablecoin at 1 USD, another coin at its Binance month close, through the ECB's USD/CHF rate of the
  day): the exchange places, KuCoin (its ledger, proven whole by ADR 0017), CoinEx (its exported
  balance history), Binance (its Transaction History export, the API's records after its last day) and the Bitcoin
  wallets (their confirmed movements). Binance's API alone is not enough: it leaves out recurring card buys and P2P.
- **Not known is said, never guessed.** An account no record gives the put in of shows "put in: not known" and why,
  with no gain, no percent and no zero: SwissBorg, whose stored statement keeps a fee and a withdrawal under the same
  type, so the one cannot be told from the other; Bitget (one deposit known), MEXC (a statement with no movement),
  Bybit (nothing stored); a bank account, whose money in is income; a holding typed by hand. A movement no price
  reaches makes its account's put in not known, and names its coin; so does a movement this month, whose Binance
  month close is not known until the month ends.
- **The total counts only what is known.** It sums the put in, value and gain of the accounts whose put in is known,
  and says how many accounts and how much of the value they are, naming the others. A value without its put in never
  enters the percent.
- **A transfer between the owner's accounts.** It leaves one account and enters the other at its value that day, so in
  the total's sum it is neither put in nor gain. One to or from an account left out is money out of or into the counted
  accounts, which it is. A transfer is matched by the transaction both sides record (a Binance withdrawal and the wallet
  movement it became), else by coin, amount within the fee and day within one, and only when one place could have
  received it: which of two did is never chosen. The deposit is valued on the day the withdrawal left, so a move
  across a month end counts the same on both sides and leaves nothing behind in the total. The export's deposits and withdrawals
  take their transaction from the API's record of them (same coin, same amount, within a day); a withdrawal in the
  export includes its fee, which that record gives. The total says how many moves it matched between counted accounts, how many with one left out,
  and how many deposits and withdrawals match none: those count as money from or to outside.

## Considered options

- **A yearly rate in place of the return**: rejected; the owner asked for the gain against the money put in. The
  time-weighted kind needs the value at every movement; the money-weighted kind does not, and ADR 0030 shows it beside
  the return.
- **Counting SwissBorg's withdrawals with its fees**: rejected. A periodic fee read as a withdrawal is money taken out
  rather than lost, so the gain would be too high by every fee. Importing the statement again with its notes kept
  would tell them apart.
- **Valuing a wallet's put in at what the coins cost at Binance** (`backend.wallet_cost`): rejected for the return. The
  cost is Binance's average cost, carried with the coins; the put in is what arrived, at its value that day. Binance's
  side counts the same value as taken out, so the gain made at Binance stays Binance's and the total counts it once.
