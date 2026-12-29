# The total return counts the moves the owner confirmed, and says what of it is assumed

## Status

accepted; amends [0020](0020-swissborg-from-its-account-statement.md), [0023](0023-return-of-each-account-and-the-total.md)
and [0026](0026-swissborg-coins-cost-from-its-statement.md)

## Context & decision

The total return left out every account whose put in no stored record gives. Those were mostly accounts that had lost
money, so the total read better than the truth. Coins that passed through a wallet nothing reads had the same effect:
they left one account at one value and came back at another, and what they gained or lost on the way was nobody's.

- **SwissBorg's fees are stored as fees.** The statement tells a fee from a withdrawal (a fee charged on its own has no
  gross amount; a withdrawal's fee has its own column), and only the stored rows did not. A fee is now a `Fee` row, a
  withdrawal what was sent, so SwissBorg's put in is known. A statement stored before gives none until it is imported
  again. The coins' costs do not change: a fee and a withdrawal both take their share.
- **Moves the owner confirmed** (`backend.confirmed_moves`) come from a JSON file outside the repository, like the
  crypto places. A move adds a deposit or a withdrawal no record holds, and links to its other side like any other. One a
  record already holds is not added, so importing the real record later does not count it twice.
- **Values the owner confirmed** give a stored move the francs it really was: a P2P purchase whose record has only its
  coins, a coin no market prices. A value never adds a move.
- **A closed account counts.** An account with moves and no holding is worth nothing and is listed last, folded. Its gain
  or loss is in the total, so a round trip through a wallet no longer disappears.
- **What is assumed is said.** An account's `assumed` sentence shows when it is opened, and the total names every account
  that has one. A wallet assumed to be the owner's is a place of its own with a name that says so, never merged into a
  confirmed one.
- **A card payment is what the card paid.** Binance's export gives the money after the card's fee; where the API records
  the purchase, its amount with the fee counts.

## Considered options

- **Francs in, less francs out, for the total only**: rejected. It gives the same total, but the accounts would no longer
  add up to it.
- **Counting coins sent to an unconfirmed wallet as money taken out**: rejected where the file names that wallet. Nothing
  shows the money came back, and counting it as taken out would hide a loss. The page says it is assumed.
- **An importer for each closed exchange**: not now. A handful of moves does not need one, and the file yields to it later.
