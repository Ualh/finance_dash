# Capital.com comes in from its statement files, its ledger must hold together, and every row is flagged as trading

## Status

accepted

## Context & decision

**No key.** Capital.com cannot make a read-only API key: any key it makes can place trades. A statement file holds the
same history and can do nothing, so the owner downloads one (funds, leveraged trades and leveraged orders history, three
CSV files) and `python -m backend.capital_com FILE...` loads it. `backend.history.capital_com` tells the files apart by
their columns and stores every row whole in `history_records` (source `capital_com`, datasets `funds`, `trades`,
`orders`) under Capital.com's own id (`Id`, `Exec Id`), so a file loaded twice, or a later statement that overlaps the
last, never stores a row twice. The statements are the owner's private data: they stay outside the repository, and the
tests use made-up rows in the same columns.

**The ledger decides.** The funds history is the account's ledger in its own currency: each processed movement's signed
`Amount` moves `Balance`. A processed deposit or withdrawal is a flow (`backend.flows`, so put in and profit are worked
out as for BloFin and OKX, ADR 0011); every other processed type is what the trading made: `TRADE` (a closed deal's
realised profit or loss), `TRADE_CORRECTION`, `CORPORATE_ACTION` (a dividend adjustment on an index position),
`SWAP` (overnight funding) and `REBATE`. A movement that is not processed (a declined deposit) moved no money and is
only reported. Before anything is stored, the stored and the new movements together must start from an empty account,
be in one currency, and each must explain its balance to the cent; a movement of a type not listed is refused. Any
failure stores nothing and names the movement, since a gap in the ledger would make put in, and with it the profit,
wrong without saying so. Capital.com's worth is the ledger's last balance at today's rate; its past is the balance
after the last movement by each month-end (`reconstruct.capital_com_reconstruction`). A deal open at a month-end is
not in that balance; the ledger only holds what was realised.

**Trading.** Every Capital.com row is stored with `history_records.trading = 1`, a column every record has (0 unless
its reader says otherwise), so a page can pick trading out from the rest; a place with trading records is marked
`trading` in `GET /crypto/places/profit` and its line on the Crypto page says "Trading account". Its realised losses
and gains are inside its profit, worth less put in, and are shown beside it by type (`flows.capital_com_explanation`),
never added to it, as BloFin's are. The deals and the ones Capital.com closed out itself come from the trades history.
Capital.com counts under the crypto class, beside the other exchanges whose profit the Crypto page shows; its
dashboard and Overview rows open that page.

## Considered options

- **An API key with a short end date**: rejected by the owner. A key that can trade would sit on the server.
- **Store only the movements the profit needs**: rejected. The trades and orders histories are what a trading
  analysis needs; keeping every row whole costs nothing and the analysis need not ask for the files again.
- **Trust a statement whose ledger has a hole, or that starts after the account opened**: rejected. The put in would
  be short by what is missing and the profit would look better than it was.
- **Flag trading by source in code instead of on each record**: rejected. A flag on the record lets one account hold
  both trading and holding records (an exchange's fills and its deposits), and a page filters on it directly.
