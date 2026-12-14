# A wallet's balance is read from a public block explorer, one holding per wallet

## Status

accepted

## Context & decision

The owner's self-custody wallets are stored as places (`backend.crypto_places`) with their
addresses, and a held wallet had no reader, so it stayed in the Overview's "not connected" list.
A Bitcoin wallet's balance is public: the app asks mempool.space's REST API (no account, no key)
for each address of an open wallet and sums what the chain confirmed it received less what it
spent. The sum is valued with the price path the Binance coins use (Binance's public BTCUSDT
price, then the ECB's USD rate) and stored as one holding per wallet in the source
`bitcoin_wallets`, with the time it was read. Being a holding, the wallet counts in net worth, in
the crypto class, in the snapshots and among the Overview's assets without any other code path.

The explorer learns every address it is asked about; that is the price of reading without
keeping a node or an extended public key, and the owner's addresses stay in the database, out of
the repository, the logs and the tests. A failed request is re-raised without its URL for that reason.

The same explorer lists each address's confirmed transactions with the day their block was mined.
The sync stores, per transaction, what it added to the wallet (outputs paid to its addresses less
inputs they spent) and that day, never an address, and rebuilds the wallet's month-end values from
them, valued at Binance's monthly BTCUSDT close and the ECB's USD rate like every other reconstructed
past (`backend.history.reconstruct`). The rebuild stops where the app first recorded the wallet.
A rebuild that fails is logged and keeps the last one; it never fails the sync.

A wallet that cannot be read keeps its last holding and so its date; the sync fails visibly and is
tried again the same day. A wallet never read stays "not connected": it is never shown as zero.

## Considered options

- **Run a Bitcoin node or use an extended public key**: rejected. A node is heavy for one wallet,
  and an extended public key reveals every address, past and future, to whoever holds it.
- **A separate table of readings joined into the totals**: rejected. Every total, curve and class
  view would need to learn about it; a holding is already read by all of them.
- **Count unconfirmed transactions**: rejected. Money that can still be replaced is not yet held.
- **Count the wallet only from its first reading**: rejected. The coins reached the wallet years
  before the app read it, so the curve showed them arriving on the day of the reading, as a jump in
  net worth, in the crypto class and in "change since last month".
