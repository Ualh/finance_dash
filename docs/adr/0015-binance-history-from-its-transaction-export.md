# Binance's past is rebuilt from its Transaction History export, and undated Earn rewards are marked, not guessed

## Status

accepted

## Context & decision

The Binance curve was rebuilt from what the read-only API serves (ADR 0002). The API leaves out part of the past:
rewards before April 2023, trades on pairs Binance delisted, recurring card buys, P2P, Binance Pay and USD-M futures.
Replaying forward from the empty account went short in 2023 and 2024; walking back from the first daily snapshot
carried every coin with no record back to 2022, as if it had always been held.

The owner downloaded Binance's Transaction History export: one CSV (or its parts) whose rows are `User ID`, `Time`,
`Account`, `Operation`, `Coin`, `Change` and `Remark`, every movement of every wallet from the day the account
opened, its times in the offset the file name gives. `python -m backend.binance_export <file.csv>` imports it
(`backend.binance_export`, `backend.history.binance_export`):

- **Checked before stored.** It must have the export's columns, readable times and changes, one account id, and
  reach back to the first movement the API recorded; else nothing is stored. The account id and the remarks are not
  kept.
- **Replaced whole**, in `history_records` (source `binance`, dataset `transaction_history`). The export has no row
  ids, so rows are numbered, as CoinEx's (ADR 0014).
- **The export is the activity up to its last day**; the API's records count only for the days after it, so nothing
  is counted twice. The API's own record of the same movement is seconds apart from the export's, so the cut is by
  day: an export covers whole days up to its last row.
- **Forward first.** The export starts from the empty account, so with it the forward replay is used wherever it
  holds up before the first daily snapshot. A shortfall it still leaves ends in a gap, as before.
- **Moves inside the account change nothing held**: transfers between Spot, Funding and futures, and putting coins
  into and taking them out of Simple Earn and staking.
- **Earn rewards with no row are marked, not guessed.** Simple Earn credits some rewards inside the position. They
  show only when a redemption takes out more than ever went in (stablecoins pooled, as Binance swapped them inside
  Earn). That excess counts from the redemption. Each month-end from when the position was last opened from empty up
  to the redemption may be missing it; where it is worth more than a dollar that month, the stretch is stored as a
  `history_gaps` row of kind `partly_unexplained`. Unlike a gap (kind `unknown`), its months keep the account's
  value; the curve lists the stretch and the tooltip names it.

The coins page, its costs and passive income still read the API's records: their categories (bought, rewards,
withdrawn) are the API's datasets.

## Considered options

- **Add only the rows that explain the shortfall** to the API's records: rejected. The export and the API record the
  same movement at different times and under different names, so matching rows one by one is guesswork; using the
  export for the days it covers is exact.
- **Spread undated Earn rewards over the months the position was open**: rejected (as in ADR 0002): a made-up
  number on the curve reads as fact. The counted amount is what the rows prove; the mark says how much more there may
  have been.
- **Leave months with undated rewards out, as a gap**: rejected. Their value is known to within the mark's amount,
  a small part of it; a gap would drop the whole account from those months.
