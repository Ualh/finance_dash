# SwissBorg is read from its account statement, added up from the account's first day

## Status

accepted

## Context & decision

SwissBorg was a place (`backend.crypto_places`, key `swissborg`) held unmeasured, listed as not connected. SwissBorg
has no API for its customers. Its mobile app exports an account statement in Excel: a few lines about the account,
then one row per movement with its time (local and UTC), type, currency, gross amount, fee and net amount, each also
in a fiat currency, and a note. No row gives a balance.

`python -m backend.swissborg <file.xlsx>` imports it (`backend.swissborg`, `backend.history.swissborg`). It is an
exported account, like CoinEx (`backend.exported_account`, shared by both): stored whole, replacing the statement
before; each coin held at its end valued at Binance's latest price and the ECB's USD/CHF rate; a coin Binance has no
price for is asked of CoinGecko when proven (ADR 0021), else listed and counted as zero; today's snapshot recorded;
the past rebuilt from the same rows.

- **A balance is the sum of the rows, so the statement must start on the account's first day.** When a coin's
  balance falls below zero by the end of a second, the coin was held before the statement starts. The import is then
  refused whole, naming those coins and asking for a statement from the first day, rather than storing balances
  that are too low.
- **Each row type has one rule, and a row that fits none is refused with its row number.** Buy, Payouts and Deposit
  add the net amount; Sell, Subscription and Withdrawal take the gross; a fee charged on its own is a Withdrawal with
  no gross and a negative net, and takes that net.
- **Alpha deals are written twice, and counted once.** A coin bought in a deal arrives with its Buy, and its
  redemptions release it. They add nothing, up to what was bought. A coin put in deals with a Subscription leaves with
  it. The deals' own trades of that coin then appear as ordinary Sell and Buy rows, with the deal's entry fee, and the
  Redemption brings the coin back. The reader leaves out those trades and that fee. It recognises them by their shape:
  a Sell within what the deals left unspent, a Buy from a coin the deals bought, and a redemption whose gross matches
  what was left unspent, what was earned, or both. Anything else is refused.
  The limit: an ordinary Sell of that coin made while a deal still holds unspent money, and that fits within it,
  looks the same as the deal's own trade. It is taken for the deal's. If it was not, a later Redemption no longer
  matches, and the statement is refused rather than stored wrong.
- **A share purchase is paid once.** A "Withdrawal for investment" takes the cash; the later Buy noted "Investment
  into N Shares" of the same amount brings the shares, not the cash. The shares are listed as held, with no price.
- **Coin names.** A coin SwissBorg names differently from Binance is read under Binance's ticker. Each mapping is kept
  only once SwissBorg's own fiat value of a trade matched Binance's price at that hour. Coins without such proof
  stay under SwissBorg's name, with no price. BORG, SwissBorg's own coin, is on none of the exchanges the app reads,
  so it is priced by CoinGecko (ADR 0021).
- **A check, not a second source.** `--check <file.json>` compares the statement with the end balances of the app's PDF
  Summary, kept by the owner outside the repository, and names each coin that differs. It stores nothing.

## Considered options

- **Store a statement that starts late, with a gap before it**, as CoinEx does: rejected. A CoinEx row gives the
  balance after it, so a late start is still right from its first row. A SwissBorg row gives only the change, so every
  balance of a coin held before the start would be wrong from then on.
- **Count every row as written**: rejected. Alpha deals would count their coins twice and push USDC below zero.
- **Price BORG from a price aggregator**: rejected for the reason in ADR 0014, since replaced by [0021](0021-coingecko-prices-coins-binance-does-not-list.md).
- **Read the PDF Summary instead**: rejected. It gives balances at one date only, so it has no past and no row to
  check.
