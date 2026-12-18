# A Bitcoin wallet costs what the Binance withdrawals that filled it took out of Binance

## Status

accepted

## Context & decision

A Bitcoin wallet is read from the chain (ADR 0005) and counted at its worth, but it had no cost, so it added
nothing to a profit. Its coins came, for the most part, from Binance withdrawals, and Binance's coins are already
kept at average cost (`backend.coins`): a withdrawal takes its share of the cost out, its fee included. That cost
was dropped as it left. It is now handed to the wallet the coins reached.

**What a withdrawal took.** The coin rebuild every sync runs walks the Binance ledger once more and stores, per
withdrawal (Binance's id), the CHF it took out of Binance's cost and the quantity of what left that cost was for
(`coin_withdrawals`, replaced with `coin_history`). When more left than the history saw arrive, the ledger values
the excess at its month close for a swap, so the coin it became keeps a cost; a withdrawal has no such coin, and
that month-close figure never was Binance's cost, so it is not handed on: the excess arrives in the wallet
without a cost. Binance's own costs come out the same as before.

**Where it landed.** A Binance BTC withdrawal hands its cost to a wallet when its address is one of the wallet's
Bitcoin addresses and the wallet's confirmed movements hold its transaction id (`backend.wallet_cost`). Both
must hold: the address says whose it is, the transaction says it arrived. Several withdrawals in one transaction
are summed; a movement larger than what Binance sent in it brings the excess in as from elsewhere.

**What is left out.** Bitcoin that reached the wallet any other way, and bitcoin Binance sent that was not in its
history, have no known cost. They are named apart and left out of the profit, never costed at a guess. The wallet
keeps average cost as Binance does: coins sent on take their share of each kind of coin and of the cost. The
profit is the costed coins' share of the wallet's worth less their cost. A wallet no Binance withdrawal reached has no cost and no profit, never zero.

**Read, not recomputed.** `GET /crypto/wallets` only reads stored rows. Replaying the ledger on request fetched
Binance month closes over the network and took seconds.

## Considered options

- **Match by address alone**: rejected. A withdrawal whose transaction the chain does not show in the wallet
  (not mined, or a wrong address recorded) would bring a cost without its coins.
- **Match by transaction alone**: rejected. One Binance transaction can pay several addresses; only the one the
  withdrawal names is the owner's by that withdrawal.
- **Cost the bitcoin with no recorded cost at its month close**: rejected by the owner's intent: a guess would
  look like a measured cost. That includes the part of a withdrawal that was not in Binance's history, though the
  ledger's `take` returns a month-close figure for it.
- **Replay the Binance ledger on each request**: rejected, for the network fetches above.
