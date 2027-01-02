# The accounts read from a file are priced again by every sync, and stay as old as their import

## Status

accepted; amends [0014](0014-coinex-from-its-balance-history-export.md), [0020](0020-swissborg-from-its-account-statement.md)
and [0012](0012-capital-com-from-its-statement-files.md)

## Context & decision

An account read from a file kept the value of its import day until the next import, while every other coin was priced each
morning: one coin had two prices on one page, and the total, the curve and the returns drifted as the market moved.

Every sync now values these accounts again (`backend.repricing`), from the ledger the import stored:

- **Today only.** The holdings get today's prices, by the import's own rules (Binance, then CoinGecko for a proven coin,
  the ECB's USD/CHF rate), and the day's snapshot follows. No past day, cost or movement is read from a file or rebuilt.
  Capital.com, which holds dollars, is valued at today's rate.
- **No price, no change.** A coin no source prices that day keeps its last value and the day of it, never a zero, and the
  account's note names it with that day. When Binance does not answer at all, the whole account keeps its values.
- **Two dates.** What an account holds is only known to its last import, so that stays its date (`/freshness`, the page,
  the 35-day reminder), read from the stored ledger. A holding's `last_updated` is the day of its price, and the account's note
  gives both days when they differ. Valuing the stored statement by hand (`--stored`) leaves the import's date too.
- **Not a source.** An imported account is not in the sync's result: pricing it well must not hide that every source failed,
  which is what makes the timer try again. A failure is in the app log, and the account's note shows the older price day.

## Considered options

- **Run `--stored` every morning**: rejected. It rebuilds the past and the costs, which a new price does not change, and asks
  CoinGecko for a year of history.
- **Make them automatic sources**: rejected. They would look freshly read every morning, and the reminder to export again
  would never come.
