# A month that has ended is asked for once

## Status

accepted. Refines 0002, which keeps prices in `fx_rates`.

## Context & decision

`MarketPrices` (`backend/history/reconstruct.py`) prices a coin on a day at its Binance month close. Binance's monthly
klines give every close of a coin in one request, and the closes of the months that have ended are kept in `fx_rates`
as `coin/USD` under the month's last day. A movement is priced on its own day, so when the day itself is not kept, the
lookup reads the month's last day: any day of a month that has ended finds that month's close. Otherwise a movement in
the middle of a month would find nothing, and each load of `/returns` would ask Binance for the klines of every coin,
one request per coin.

- **A month that has ended is asked for once.** Its close is read from `fx_rates` for any day of it. Binance is asked
  only for a month that ended after the last request, and the answer, which holds the whole history, is kept.
- **A month that is still open has no close, and none is kept.** Its price can still change, so a movement this month
  is unknown until the month ends. When the kept closes already show that, Binance is not asked.
- **A coin before its first kept close has none.** One request reads the whole history, so a month before the first
  close kept is one Binance has no close for.
- **A coin Binance has no pair for is asked once a month.** An answer that it is not a pair (a fiat currency, a token
  Binance does not list) is kept as a `binance-no-pair` row of the month in the same table, as the CoinGecko history
  read is (`coingecko-history-read`). Such a coin can only gain closes for months that end after the month of the row,
  so the row stays true for its month and is read again the next.
- **A source that cannot be reached is asked once per load.** A load that fails to read a coin's klines or the ECB's
  rates keeps the failure for the rest of that load, so a second account with the same coin does not ask again. The
  failure is not stored: the next load asks again.

## Considered options

- **A table or a column for when each coin was last read**: rejected. It would also tell a delisted coin from a month
  not read yet, but the existing table serves every other case and the decision is for no new table.
- **Remember a failure across loads**: rejected. A source that is down for a moment would leave movements unknown after
  it is back.

## Consequences

- A second load makes no price request while no month has ended since the last one, and `/returns` takes what its
  other work takes. The first load of a month asks once for each coin with a movement in a month that just ended,
  and once for each coin Binance has no pair for.
- The closes served are the ones the requests returned, and a month that is open is not priced.
- A coin Binance delisted has no close for the months after its last, and that cannot be told from a month not read
  yet: it is asked at each load that needs one of those months.
- A movement whose month close is kept is priced when Binance does not answer.
