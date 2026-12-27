# SwissBorg's coins cost what its statement proves, and a Binance withdrawal hands its cost to the deposit it became

## Status

accepted; amends [0022](0022-crypto-page-lists-each-coin-once.md), where Binance and the Bitcoin wallets were the only
places that knew a coin's cost

## Context & decision

The coins held outside Binance showed "Cost unknown" on the Crypto page, so no profit. SwissBorg keeps the fullest
record of them. Its stored statement (ADR 0020) holds every movement since its first day at SwissBorg: time, operation,
coin, change and balance. It does not keep SwissBorg's note or its fiat value. SwissBorg's coins now have a cost worked
out from that statement (`backend.place_cost`), at average cost, as Binance's coins do (`backend.coins`).

**Known and unknown kept apart.** Each coin holds a quantity whose cost is known, a quantity whose cost is not, and the
known cost. Whatever leaves takes the same share of both quantities and of the cost. A coin bought with one that was
half costed is half costed too. What the statement does not prove stays unknown, never guessed. A coin costed in part
keeps the page's "Cost known for X of Y", and the profit is of that part only (ADR 0022).

**A trade is a Sell row directly followed by its Buy row, in the same second, of another coin.** Time alone does not
pair them: several trades can share one second. SwissBorg's statement writes each trade as its Sell row followed by its
Buy row, so a Sell sits directly before a Buy of another coin in the same second. The order can be checked against
Binance's hourly prices: in a second with several trades whose coins Binance lists, the two sides of each row-order pair
should be worth about the same at that hour, and more alike than under any other pairing. Month closes cannot tell the
pairs apart, and amounts alone say nothing about which Buy a Sell paid for. A Buy with no Sell right before it (a share
purchase, for one) has no known cost.

**Each operation.**

| Row | Cost |
|---|---|
| Deposit of a currency (CHF, EUR, USD, GBP) | Its amount in CHF, at the ECB rate of its day. A rate that cannot be found: unknown. |
| Deposit of a coin | What the Binance withdrawal it is proven to be took out of Binance's cost (below). Otherwise unknown. |
| Buy | What the Sell in the row before took out, when it is paired. A Buy with no such Sell: unknown. |
| Buy of a currency, paired | Its amount in CHF, at the ECB rate of its day, as a deposit of it. The sold coin's cost leaves, as a sale's does at Binance. |
| Sell | Takes its share out, for the Buy it pairs with. |
| Payouts | Free: a known cost of zero, as Binance's rewards are. |
| Withdrawal | Takes its share out. A fee charged on its own is stored as a Withdrawal too, and takes its share as well. |
| Subscription | Takes its share into the coin's Alpha deals. |
| Redemption with an amount | Brings the deals' cost back in proportion to what was put in. Anything beyond what was put in arrives at no cost. |
| Redemption with no amount | Nothing: it releases coins already bought (ADR 0020). |

Two rules cover the Alpha deals' own trades, which the stored statement keeps with no amount. A Buy paired with a Sell
of no amount (the deal spending money the row no longer gives) has an unknown cost. A Sell paired with a Buy of no
amount (the deal trading back into its coin) hands its cost back to the deals, and the deal's Redemption returns it.
While the deals still hold coins they bought, a Redemption returns the cost in proportion to what was put in. Once the
deals that traded hold none, they are over: the next Redemption brings back every cost left in them, so a deal that lost
shows its loss rather than letting part of the cost vanish. What was put in since the deals last bought is a deal still
waiting to trade, and it stays in the deals, unless the Redemption that ends the others returns at least all of it as
well: then it comes back with its cost. The rows name no deal, so this is the closest the statement allows. Anything a
deal buys, francs included, has no known cost: the money it spent is still counted in the deals.

**A fee takes its cost with it**, as at Binance. A Binance fee never stays behind in what is held: a trading fee's cost
moves into what it bought, and a withdrawal fee's leaves with the withdrawal. A fee charged on its own pays for nothing
that could hold its cost. The stored rows also cannot tell such a fee from a withdrawal (ADR 0023), and one rule fits
both.

**A Binance withdrawal hands its cost to the deposit it became, only when proven and unique** (`backend.handover`).
Every rebuild of Binance's coins stores what each withdrawal took out of Binance's cost (`coin_withdrawals`, ADR 0013).

- By transaction: a deposit whose record names the withdrawal's chain transaction is that withdrawal. A Bitcoin wallet's
  movement is one (the wallet takes the cost, ADR 0013), and so is a deposit at OKX, BloFin or KuCoin. Such a withdrawal
  is never a candidate for another deposit, so its cost cannot arrive twice.
- By coin, amount and time, for a deposit with no transaction (SwissBorg's, CoinEx's): the same coin, and what Binance
  sent less at most its fee (`flows.received_of`, the rule transfers already follow). It must arrive after the
  withdrawal was requested and within six hours. A chain credits a coin in minutes to an hour, and six hours leaves room
  for a slow one. Exactly one candidate on each side makes a match: a deposit two withdrawals could have been, or a
  withdrawal two deposits could have been, matches nothing.
- The deposit takes the withdrawal's cost, fee included, and its costed share. When part of what left was not in
  Binance's history, that part arrives with no known cost.

**Rebuilt where Binance's is.** The costs are stored per place and coin (`place_coin_costs`), replaced whole on each
rebuild, and read by `GET /crypto/holdings` without recomputing; a coin no market prices keeps its cost on its line,
with no worth to set against it, as at Binance. The daily sync rebuilds them right after Binance's coins, since a
hand-over reads what that rebuild stored. `python -m backend.history` does the same, and so does every SwissBorg import,
before its past: the costs need nothing of the past, so an import whose past cannot be rebuilt still leaves them
matching the new statement. A failed rebuild keeps the last costs and fails neither the sync nor the import. No balance,
holding or snapshot changes.

**Left for later.** OKX, KuCoin and CoinEx keep an unknown cost for now. Their stored rows could prove part of it (OKX's
and KuCoin's deposits name Binance's transactions, and their trades are paired by order or trade id). CoinEx's deposits
can be matched only where exactly one Binance withdrawal could have been each of them. Bitget, MEXC, Bybit and BloFin
wait for exports. A SwissBorg withdrawal hands its cost to no other place, and a share bought with a withdrawal for
investment has no known cost.

## Considered options

- **Pair a Sell and a Buy by time alone**: rejected. One second can hold many trades.
- **Pair them by the value at that hour**: rejected as the rule, kept as the check. The stored rows have no fiat value,
  and a coin Binance does not list has no hourly price.
- **Ask for the statement's notes and fiat values to be stored, and re-import**: not needed. The row order proves the
  pairs, and no other rule needs a note.
- **Keep a fee's cost in the coin, as a cost of holding**: rejected. The stored rows cannot tell a fee from a
  withdrawal, so a real withdrawal would leave its cost behind. A Binance fee also never stays in what is held.
- **Match a deposit to the withdrawal of the closest amount**, as returns do (ADR 0023): rejected for a cost. A deposit
  of 50.00 that a withdrawal of 50.00 and one of 50.03 could both have been would take the first one's cost by amount
  alone. That pick moves only a valuation day in a return, but it moves a measured cost here.
- **Value an unproven deposit at its month close**, as Binance's own deposits are: rejected. A cost is never guessed,
  and a guess would look like a measured cost.
