# Crypto.com is read from its app export, and hands what was paid there to the Binance deposits it became

## Status

accepted; amends [0023](0023-return-of-each-account-and-the-total.md) and the cost of a Binance deposit in `backend.coins`

## Context & decision

Coins bought in the Crypto.com app and sent on to Binance were counted as Binance deposits at their market value: the
francs paid, with the app's margin and the withdrawal fee, appeared nowhere. The app exports its crypto wallet as a CSV.

- **An exported account** (`backend.exported_account`), like CoinEx and SwissBorg: the export is stored whole, replaces
  the one before, values what is still held and gives the account its past.
- **Only what is understood.** Purchases paid in CHF and withdrawals are read. Any other kind of row refuses the file
  with its row number. No row gives a balance, so an export that starts late takes a coin below zero and is refused.
- **Matched by chain transaction only.** A withdrawal and the Binance deposit that records the same transaction and coin
  are one transfer. The deposit costs what the withdrawal took out of Crypto.com's average cost, fee included; any other
  deposit keeps its month close.
- **Money from outside is the francs paid.** The transfer has a counterparty on both sides, so it is not counted a second
  time. The export gives a withdrawal with its fee inside: what Binance recorded is what was sent, the rest is the fee.
- **A confirmed empty place does not go stale.** An account whose place is `empty` and whose worth is zero is not asked
  for again after 35 days.

## Considered options

- **Typing the francs paid onto the deposits**: rejected. It has no record behind it and could count twice.
- **Matching by amount and day**: not needed, as both sides give the transaction.
