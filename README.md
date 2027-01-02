# finance_dash

Local-first personal finance dashboard. Sync Binance, Bitget, Bybit, KuCoin, OKX, MEXC, BloFin, Wise and IBKR (plus
Capital.com from its statement files, CoinEx from its exported balance history, SwissBorg from its account statement and any holding typed by hand) into a single SQLite database, then view everything
through a clean React dashboard.

## Architecture

```
┌────────────────────┐     ┌──────────────────────────────┐
│  React + Vite      │────▶│  FastAPI backend             │
│  (frontend/)       │HTTP │  (backend/)                  │
│                    │     │                              │
│  Dev :5173         │     │  GET  /dashboard             │
│  Prod: served by   │     │  GET  /freshness             │
│        FastAPI     │     │  POST /sync/all              │
│                    │     │  POST /holdings/neon/upload  │
│                    │     │  POST /holdings/finpension   │
│                    │     │  POST /holdings              │
│                    │     │  GET  /holdings              │
│                    │     │  PUT  /holdings/:id          │
│                    │     │  POST /cash-withdrawals      │
│                    │     │  GET  /cash-withdrawals      │
│                    │     │  DEL  /cash-withdrawals/:id  │
│                    │     │  GET/POST /fixed-costs       │
│                    │     │  PUT/DEL  /fixed-costs/:id   │
│                    │     │  GET  /settings/:key         │
│                    │     │  PUT  /settings/:key         │
└────────────────────┘     │  GET  /health                │
                           └──────────┬───────────────────┘
                                      │
                           ┌──────────▼───────────────────┐
                           │  SQLite (finance_dash.db)     │
                           │  holdings, nw_snapshots,      │
                           │  neon_uploads,                │
                           │  neon_transactions,           │
                           │  wise_transactions,           │
                           │  cash_withdrawals, fx_rates,  │
                           │  sync_log, settings,          │
                           │  history_records,             │
                           │  history_cursors,             │
                           │  history_gaps                 │
                           └──────────────────────────────┘
```

The dashboard is one screen: net worth, the change since the end of last month,
the month-by-month curve from the earliest month any account can be rebuilt for to today (on a
time axis, so months without a snapshot keep their width; rebuilt months are dashed and months
nothing is known for leave a hole), each source with the date its figure is valid for
(orange when older than 35 days), and what was spent in each of this month and last month that
a bank feeds.

## Data sources

| Source | Type | How it works |
|--------|------|-------------|
| **Binance** | Automatic | Read-only API key. Every wallet (Spot, Funding, Earn, …) is valued through `GET /sapi/v1/asset/wallet/balance`, one line per wallet. |
| **Bitget** | Automatic | Read-only API key (key, secret and passphrase). `GET /api/v2/account/all-account-balance` lists every account the key sees (spot, funding, futures, earn, bots, margin), each valued by Bitget. Spot and Funding are read coin by coin and valued at Bitget's public ticker prices (stablecoins at 1 USD, then the ECB's USD/CHF rate), one line per coin; every other account is one line at Bitget's own valuation. A coin no Bitget pair prices is left out and named in the app log. Its past is counted from an account statement and its first deposit (see [Bitget's statement](#bitgets-statement)). |
| **Bybit** | Automatic | API key and secret. Only GET requests are sent, to a fixed list of read endpoints (a test fails if the client ever sends another method or reaches an order, transfer or withdrawal endpoint), so a key that also has trading or transfer permissions is still only read. The unified account (`/v5/account/wallet-balance`, each coin at its equity), the funding account (`/v5/asset/transfer/query-account-coins-balance`) earn positions (`/v5/earn/position`, flexible and on-chain) and every account of each sub-account (`/v5/user/query-sub-members`, then `/v5/asset/asset-overview` with the sub-account's `memberId`, as lines named `Bybit <sub-account> Funding <coin>`) are read coin by coin and valued at Bybit's public spot prices (stablecoins at 1 USD, then the ECB's USD/CHF rate), one line per coin. A coin no Bybit pair prices is left out and named in the app log. |
| **KuCoin** | Automatic | Read-only API key (key, secret and passphrase), requested over IPv4 only because the key is bound to the machine's IPv4 address. `GET /api/v1/accounts` lists every coin held in the Spot-side accounts (main, trade, margin, high-frequency) and the futures account is read per settlement coin (USDT, USDC, XBT); each coin is valued at KuCoin's public ticker prices (stablecoins at 1 USD, then the ECB's USD/CHF rate), one line per account and coin. A coin no KuCoin pair prices is left out and named in the app log. Only GET requests to a fixed list of read paths are ever sent (a test fails if any KuCoin module sends another method). Isolated margin and Earn are not read. Its past is rebuilt from its ledger (see [KuCoin's ledger](#kucoins-ledger)). |
| **OKX** | Automatic | API key (key, secret and passphrase), requested over IPv4 only because the key is bound to the machine's IPv4 address. Only GET requests are sent, to a fixed list of read endpoints, with one exception: the request asking OKX to prepare a quarter's file of trading bills (`POST /api/v5/account/bills-history-archive`, its year and quarter only), sent by the OKX history command alone. A test fails if the client ever sends any other method or request, or reaches an order, transfer or withdrawal endpoint, so a key that also has trade or withdraw permission is still only read. The trading account (`/api/v5/account/balance`, each coin at OKX's own USD value), the funding account (`/api/v5/asset/balances`), Simple Earn flexible savings (`/api/v5/finance/savings/balance`) and active staking and DeFi orders (`/api/v5/finance/staking-defi/orders-active`) are read coin by coin; whatever OKX gives no USD value is valued at OKX's public spot prices (stablecoins at 1 USD), then the ECB's USD/CHF rate, one line per account and coin. A coin no OKX pair prices is left out and named in the app log, and so is any part of the account that OKX's own valuation puts above zero while nothing was read there (for instance its legacy Classic account). |
| **MEXC** | Automatic | API key and secret, requested over IPv4 only because the key is bound to the machine's IPv4 address. Only GET requests to four read paths are sent (a test fails if the client ever sends another method or reaches an order, transfer or withdrawal endpoint), so a key that also has trading or withdrawal permissions is still only read. `GET /api/v3/account` lists every coin in the spot account, free or in an order, and `GET /api/v1/private/account/assets` the futures account's equity per coin; each coin is valued at MEXC's public spot prices (stablecoins at 1 USD, then the ECB's USD/CHF rate), one line per account and coin. A coin no MEXC pair prices is left out and named in the app log. The fourth path, `GET /api/v3/klines` (public, no key), gives the monthly closes that value MEXC's past once a Spot Statement is imported. MEXC's Earn and staking products have no endpoint and are not read. |
| **BloFin** | Automatic | API key, secret and passphrase. Only GET requests are sent, to a fixed list of read endpoints (a test fails if the client ever sends another method or reaches an order, transfer or withdrawal endpoint), so a key that also has trading or withdrawal permissions is still only read. The futures account (`/api/v1/account/balance`, each coin at BloFin's own USD value) and the spot, funding, earn and copy-trading accounts (`/api/v1/asset/balances`, valued at BloFin's public tickers, stablecoins at 1 USD, then the ECB's USD/CHF rate) are read coin by coin, one line per account and coin. A coin no BloFin pair prices is left out and named in the app log. Its whole history (deposits, withdrawals, closed positions, fills, funding fees) is stored too, and the Crypto page shows what was put in, what BloFin is worth and the difference. |
| **Wise** | Automatic | Personal API token. Balances only count in net worth; Wise statements are not available through the API (SCA). The activity feed and sent transfers can be kept with the history backfill. |
| **IBKR** | Automatic | Flex Web Service token + Activity Flex Query; the account's net asset value, each stock, and its whole history since the account opened (see the Stocks page). |
| **CoinEx** | Statement file | No key: CoinEx turns this machine's API calls away. Its balance history export (an `.xlsx` of every change to each coin's balance) is imported by hand (below); each coin held at its end is valued at Binance's latest price (stablecoins at 1 USD, then the ECB's USD/CHF rate), one line per account and coin. A coin Binance has no price for is listed on the Overview with its amount and counts as zero. |
| **SwissBorg** | Statement file | No key: SwissBorg has no API. The account statement its mobile app exports (Excel) is imported by hand (below); each coin held at its end is valued like CoinEx's, at Binance's latest price, one line per coin. BORG, SwissBorg's own coin, has no Binance price, so it is listed and counts as zero, like every coin only SwissBorg lists. |
| **Bitcoin wallets** | Automatic | No key. The Bitcoin addresses of each open wallet place (below), read from the public mempool.space API: what the chain confirmed they received less what they spent, valued in CHF at Binance's public BTC price. One line per wallet, with the BTC amount. |
| **Capital.com** | Statement file | No key: any key Capital.com makes can trade. The owner downloads a statement (its funds, trades and orders history, as CSV) and it is loaded by hand (below). Its worth is the account's last balance, in its currency at today's rate. |
| **Cash withdrawals** | Manual | Amount, date and an optional note on the Update page. |
| **Other holdings** | Manual | Any account in any currency (converted to CHF) from the Update page. |

Automatic sources are synced only when their credentials are in `.env`,
including the very first time (no existing row is needed). The Bitcoin wallets need no credentials:
they are synced when an open wallet place has a Bitcoin address.

### Hidden sources (Neon, Finpension)

Neon and Finpension have no API for individuals, so the dashboard shows
neither: they are left out of the total, the source rows, the curve, "since last
month", spending, `GET /holdings` and `GET /freshness`, and the Update and
Settings pages have no field for them. Their stored rows are kept, and the
upload and recompute endpoints in the diagram still store data without showing it.
They return by leaving `HIDDEN_SOURCES` (`backend/database.py`) once they arrive
automatically. A recorded day counts on the curve only when it holds a shown
source's snapshot.

### Spending and cash

A month's spending is shown only when a bank feeds it, that is when it has a
stored statement line from a shown source. Today only stored Wise statement lines
can, and Wise no longer provides them (see below), so a month without any has no
spending line at all rather than CHF 0.

Spending for a fed month = stored Wise debits (except conversions and moves
between your own balances) + cash withdrawals that have no matching bank line. A
cash withdrawal and an ATM debit of the same amount within 3 days are the same
money and are counted once, whether the bank data arrives before or after the
cash is recorded. Cash records never change net worth: the bank balance already
fell when the cash left it, and cash in hand is treated as spent.

### Past data (history backfill)

The sync reads today's balances, and for IBKR its history too (below). To also keep the past
that Binance and Wise still serve, run the backfill by hand, on the machine that holds `.env`
and the database:

```bash
.venv/bin/python -m backend.history                  # every configured source
.venv/bin/python -m backend.history --source binance # or --source wise, --source ibkr
.venv/bin/python -m backend.history --since 2021-01-01
```

It is not part of `POST /sync/all`: the first run walks back to 2017 (Binance) and
2011 (Wise) in small, rate-limited batches and takes about half an hour, mostly the
Binance fiat endpoints (one call every 15 s). Stop it whenever you like; the next run
resumes from the last saved batch, and later runs only re-read the last few days.
Re-running never stores a row twice. `--restart` ignores the saved positions and
re-reads everything (still without duplicates). It prints one line per dataset and
exits 1 if any dataset failed; the others still run.

Rows are kept as the provider sent them in `history_records` (one row per source,
dataset and record id), with the resume position of each dataset in
`history_cursors`. Every run ends by rebuilding the reconstructed past from them (below).

| Source | What is read | How far back |
|--------|--------------|--------------|
| Binance | Daily Spot snapshots, crypto deposits and withdrawals, fiat deposits and withdrawals, card/fiat buys and sells, Convert trades, rewards (Earn interest, staking, airdrops, token swaps), dust conversions, Auto-Invest buys, settled Dual Investments, Spot trades | Snapshots: the last 30 days only (Binance keeps one month). Rewards: as far back as Binance still serves them. Everything else: back to July 2017, in windows under each endpoint's limit (90 days, 30 days for Convert, rewards and Auto-Invest) |
| Wise | Activity feed (card payments, transfers, deposits, …) and sent transfers | Back to 2011 |
| IBKR | The Flex report's daily net asset value, cash transactions (deposits, withdrawals, dividends, fees), trades, daily closes of each stock (Prior Period Positions) and transfers | Back to the day the account opened, a year per request (IBKR's limit is 366 days). Every IBKR sync reads it too: the first walks back to the opening (about a minute), later ones read the days since the last, less a week |

What stays out of reach:

- **Wise statements** (`balance-statements`): they need SCA request signing, which
  Wise no longer supports for personal tokens (PSD2). They are never requested, and
  the backfill does not try to get around it. If Wise ever answers 403 (an SCA
  challenge) on the activity feed or transfer list, that dataset is marked `refused`
  and skipped. Wise activity amounts are display text (`"150 JPY"`), so they do not
  feed Spending.
- **Binance snapshots older than a month**: Binance deletes them. Run the backfill
  at least once a month to keep the daily series unbroken.
- **Binance trades on delisted pairs**: trades are read per pair, and only pairs
  still listed (whose two assets appear in your history or balances) can be asked for.
  The trade pass records how many pairs it read in the `binance.trades` cursor, so
  "no trade on any pair" is told apart from "never ran".
- **Bitget's past**: Bitget serves account bills and fills for the last 90 days only, so no
  balance can be rebuilt from them. Bitget has no backfill: the app's record of it starts the
  day it is first read, and the net-worth page lists "Bitget until <that month>" under the curve
  as not counted (see `docs/adr/0006-bitget-starts-from-its-first-reading.md`). A recorded account statement and
  deposit move that back to the deposit's day, worked out and said so (see [Bitget's statement](#bitgets-statement) and
  `docs/adr/0019-bitget-past-from-a-statement-and-a-deposit-worked-out.md`).
- **Bybit's past**: Bybit has no endpoint for past balances, so the app's record of it
  starts the day it is first read, and the net-worth page lists "Bybit until <that month>" under the curve
  as not counted (see `docs/adr/0007-bybit-starts-from-its-first-reading.md`).
- **KuCoin's past**: rebuilt from KuCoin's ledger once it is walked (see [KuCoin's ledger](#kucoins-ledger)); until
  then, the net-worth page lists "KuCoin until <that month>" under the curve as not counted (see
  `docs/adr/0008-kucoin-over-ipv4-by-get-only.md` and `docs/adr/0017-kucoin-past-from-its-ledger-walked-day-by-day.md`).
- **OKX's past**: rebuilt from OKX's bills once they are loaded (see [OKX's bills](#okxs-bills)); until then, the
  net-worth page lists "OKX until <that month>" under the curve as not counted (see
  `docs/adr/0009-okx-over-ipv4-by-get-only.md` and `docs/adr/0016-okx-past-from-its-bills-with-one-request-for-a-file.md`).
- **MEXC's past**: MEXC gives no balance history, so the app's record of it starts the day it is first
  read, and the net-worth page lists "MEXC until <that month>" under the curve as not counted. A Spot Statement with
  no movement moves that back to the statement's first day (see [MEXC's Spot Statement](#mexcs-spot-statement),
  `docs/adr/0010-mexc-over-ipv4-by-get-only.md` and `docs/adr/0018-mexc-past-from-a-spot-statement-with-no-movement.md`).
- **BloFin's past**: BloFin gives no balance history, so the app's record of it starts the day it is first read,
  and the net-worth page lists "BloFin until <that month>" under the curve as not counted (see
  `docs/adr/0011-blofin-by-get-only-and-exchange-profit-is-worth-less-money-put-in.md`).
- **Old Binance rewards**: Binance does not serve its oldest ones. A coin held
  that the stored history does not explain shows as "Not in history" on the Crypto page.

### Reconstructed past (the curve before the first snapshot)

The app records a snapshot only from the day a source is connected. For the months before,
each account's month-end value is rebuilt from the stored activity and stored in
`nw_snapshots` with `reconstructed = 1`, next to the recorded rows and never over them. The
curve adds a rebuilt value only for a source that month's recorded snapshot did not cover,
draws rebuilt months dashed, and names in the tooltip the accounts a month leaves out.

| Account | How it is rebuilt | Where it cannot be |
|---------|-------------------|--------------------|
| Neon (hidden: rebuilt, not drawn) | Anchor + transactions up to each month-end, the live balance's rule; before the anchor, the anchor less the stored transactions in between | Before the first stored statement |
| Binance | Walked backward from the earliest stored daily balance snapshot, undoing every stored flow; before that, replayed forward from the empty account at its first activity. With an imported Transaction History export, every row of it up to its last day, then the API's records, replayed forward from the empty account wherever that holds up, before the earliest snapshot. Valued at each asset's monthly close on Binance (USDT pair), fiat at the ECB rate, and USD at the ECB USD/CHF rate (Frankfurter), cached in `fx_rates` | Where neither walk holds up: an asset would be short by more than a dollar, so some activity is missing (the oldest rewards, trades on delisted pairs, without the export) |
| Wise | Activity feed replayed forward from zero, per currency, a day at a time, valued at the ECB rate | From the first day a balance would go below zero, or a payment the feed does not split by balance, until the first sync: the feed does not say which transfers were paid from the balance |
| IBKR | The account's value as IBKR reported it on the last business day of each month, in CHF. Every IBKR sync rebuilds it | Never: IBKR reports every day since the account opened |
| Bitget | With a recorded statement: the Spot and Funding coins the app read when it was recorded, in the same quantities, at each month-end from the day of the one known deposit until the first recorded snapshot, valued at Bitget's own monthly close of each coin (in a month Bitget has none, at Binance's close; with neither, left out and named) and the ECB USD/CHF rate, and listed under the curve as partly unexplained: worked out, not recorded. Recording it and every Bitget sync rebuild it. Otherwise not rebuilt: Bitget keeps 90 days of activity | Before the deposit's day; with no statement, everywhere before the first recorded snapshot: stored as a gap, listed under the curve |
| Bybit | Not rebuilt: Bybit offers no past balances | Everywhere before the first recorded snapshot: stored as a gap, listed under the curve |
| KuCoin | Each coin's balance in each account at each month-end, replayed from the empty account through KuCoin's walked ledger, from the month of its first row, valued at KuCoin's close of each coin on the last day it traded that month (in a month KuCoin has none, at Binance's close; with neither, left out and named) and the ECB USD/CHF rate. Walking the ledger and every KuCoin sync rebuild it | Everywhere before the first recorded snapshot until the ledger is walked and its replay equals what KuCoin holds; after, from the day after it was walked until the first recorded snapshot |
| OKX | Each coin's balance in the funding and trading accounts and in each isolated margin position at each month-end, as OKX's loaded bills give it, plus what is in Simple Earn and staking, from the month of the first bill, valued at OKX's own month-end index of each coin in USD (in a month OKX has none, at Binance's close) and the ECB USD/CHF rate; a coin renamed 1:1 (TON, now GRAM) keeps its balance. Loading the bills and every OKX sync rebuild it | Everywhere before the first recorded snapshot until the bills are loaded; after, from the day after they were read until the first recorded snapshot, and before the first bill when that bill starts from coins already held |
| MEXC | With an imported Spot Statement that has no movement: the coins the app reads, in the same quantities, at each month-end from the statement's first day until the first recorded snapshot, valued at MEXC's own monthly close of each coin (in a month MEXC has none, at Binance's close; with neither, left out and named) and the ECB USD/CHF rate. Importing the statement and every MEXC sync rebuild it. Otherwise not rebuilt: MEXC gives no balance history | Before the statement's first day, and from its last day until the first recorded snapshot when that is later; with no statement, everywhere before the first recorded snapshot: stored as a gap, listed under the curve |
| BloFin | Not rebuilt: BloFin gives no balance history | Everywhere before the first recorded snapshot: stored as a gap, listed under the curve |
| CoinEx | Each coin's balance at each month-end as the imported export gives it, from the month of its first row, valued at Binance's monthly close like the Binance coins; a coin Binance has no close for counts as zero that month. Every import rebuilds it | Before the export's first row, when that row starts from coins already held |
| SwissBorg | Each coin's balance at each month-end as the imported account statement adds it up, from the month of its first row, valued like CoinEx's. Every import rebuilds it | Never: a statement is only imported when it starts from the account's first day |
| Bitcoin wallets | The coins the chain confirmed in each open wallet up to each month-end, from the month the first ones arrived, valued at Binance's monthly BTCUSDT close and the ECB USD/CHF rate like the Binance coins. Every wallet sync rebuilds it | Never: the explorer lists every confirmed transaction |
| Capital.com | The balance its ledger (the statement's funds history) gives after the last movement by each month-end, from the month of the first, at the ECB rate of the account's currency; a deal still open at a month-end is not in it. Loading a statement rebuilds it | Never: the ledger starts from the empty account |

A stretch that cannot be rebuilt is stored in `history_gaps` (`kind` `unknown`), listed under the curve
("Not counted: …") and left out of the months it covers; a month no account is known for is a
hole in the curve; hovering a gap's name under the curve says why. A stretch that is rebuilt but
not wholly explained (`kind` `partly_unexplained`: Earn rewards the Binance export or OKX's bills show but
do not date, worth more than a dollar that month) is counted, listed under the curve ("Partly unexplained: …")
and named in the tooltip of each month it covers. Coins and currencies no
market quotes are left out of the value and named in the output.
Rewards Binance no longer serves are not in the activity, so the backward walk counts them a
little early.

### Crypto page

`/crypto` (tap Binance on the dashboard) opens on the whole of the crypto (`crypto_chf` in
`GET /crypto/holdings`, the dashboard's crypto class: Binance, the wallets and the other exchanges). A switch under it
shows the same crypto by **Coins**, **Exchanges** or **Wallets**; the page stays at `/crypto` and the browser keeps the
choice, so a reload opens on it.

**Coins** lists every coin held, once, over every exchange and wallet that holds it, largest first: what it is worth
and what it made. Coins worth under CHF 1, and coins no market prices, fold into one line. Under the coins, each source
that gives only a total (Capital.com, a whole Bitget account such as Futures, a holding typed by hand) is one line, and
so is what Binance's wallet totals hold beyond its coins, so the coins and those lines add up to the total (a
difference no larger than rounding each coin to a centime can make is not a line). A tap on a
coin shows each place holding it with its quantity, worth and the cost known there, and Binance's part over time and
how it got there. Lines merge only when they are the same coin ([ADR 0022](docs/adr/0022-crypto-page-lists-each-coin-once.md)):
one ticker at two places with no proof of one coin stays two lines, each naming the other place.

A **Sort coins** menu above the list orders the coins by largest worth (the default), by profit in CHF or in percent,
highest or lowest first, or by name, and the browser keeps the choice. In a profit order each coin shows the profit it
is ordered by, of the part whose cost is known ("Part +14%"); coins without that profit (no known cost, no price, or in
percent a cost of nothing) come after the others, largest worth first. A coin worth under CHF 1 gets its own line in a
profit order that measures it (a profit or loss of at least CHF 1, or any percent), so a large loss on a coin now worth
little is not hidden. The folded line and the lines not split by coin stay last in every order.

A coin's change is in percent when its whole cost is known, and in CHF for the part with a known cost otherwise ("Part
+CHF 40"), never a percentage over the whole. Binance knows its coins' cost from its history (below); a Bitcoin wallet
knows the cost of the bitcoin Binance sent it (below); SwissBorg knows the cost its statement proves (below); no other
place keeps a coin's cost. Binance's cost is the average cost of the CHF that went in: a card buy at what it cost, a
coin deposit at its month close, a swap passes its cost on, rewards are free. A coin mostly missing from Binance's
history has no cost there. What Binance holds comes from every sync (Spot and Earn, at the latest price); the story and
the cost come from the history, rebuilt with the reconstructed past, so run the backfill to bring them up to date.

The rebuild needs no credentials, only Binance's public klines and Frankfurter. It runs at the
end of every backfill; to run it alone (for instance after deploying a change to it):

```bash
.venv/bin/python -m backend.history --reconstruct-only
```

It prints one line per account (months rebuilt, gaps, coins without a price) and replaces the
previous reconstruction in one transaction; if it cannot fetch a price or the USD/CHF rate, it
keeps the previous one and exits 1.

SwissBorg's cost comes from its stored statement, at average cost (`backend.place_cost`, ADR 0026). A coin bought with
francs costs the francs, a trade (a Sell row directly followed by its Buy, in the same second) hands its cost on, francs
a sale brings in cost their amount, payouts are free, and a withdrawal or a fee takes its share out. A coin deposited
from Binance carries what Binance's withdrawal took out of its cost, but only when exactly one withdrawal could have
been that deposit and that deposit the only one it could have become. Any other deposited coin has no known cost: the
page names that part ("Cost known for X of Y"). Every sync rebuilds these costs right after Binance's, and every
SwissBorg import rebuilds them too.

**Wallets** lists each Bitcoin wallet that has been read (`GET /crypto/wallets`): what it is
worth, what its bitcoin cost and the profit. The cost is the one Binance's own cost already takes out with each
withdrawal (fee included, at average cost): a BTC withdrawal whose address is one of the wallet's and whose
transaction the wallet's confirmed movements hold brings that cost into the wallet, so it is counted once. A cost
is never guessed. Bitcoin that reached the wallet any other way, and bitcoin Binance sent that was not in its
history (its cost there is unknown), are named and left out of the profit, which is what the costed bitcoin is
worth now less what it cost. Coins the wallet sent on take their share of the cost. Each rebuild of the
coins stores what every withdrawal took, so after deploying a change to it run `--reconstruct-only` (or wait for
the next sync) before the wallet shows a cost.

**Exchanges** lists every exchange holding crypto, with its coins. For each exchange whose deposits and withdrawals
are stored (BloFin, OKX, and Capital.com, marked as a trading account) it shows, as the Stocks page shows the IBKR account, what was **put in** (deposits less withdrawals, each at its
day's CHF value: a stablecoin at 1 USD through the ECB rate, any other coin at its Binance month close), what the
exchange is worth now, and the difference, its profit. A flow no rate reaches makes what was put in unknown, never
zero, and the page names it; a withdrawn token no market prices makes the put in unknown, and the page then shows the least the profit
can be. When a price source (the ECB rates from Frankfurter, Binance's closes) cannot be reached and the price is not
saved yet, the page still shows every figure it can work out, says which are unknown, and names the movements left
without a price; the next load asks again. A transfer from Binance that an exchange credited (same coin, same
amount within the fee, within a day, and no other place that could have received it; valued on the day it left)
counts in that exchange's put in and is said to have come from your other
accounts, but the money from outside all of them counts it once (`GET /crypto/places/profit`,
`external_put_in_chf`). Under BloFin's and Capital.com's profit, the page lists what their trading made: realised profit
and loss, trading fees, funding fees and what none of them explains (coins still held, tokens withdrawn, exchange
rates). They are already inside the profit and never added to it.
BloFin's history is read at every sync; to read it alone: `.venv/bin/python -m backend.history --source blofin`
(the first run walks its funding fees a week at a time, so it takes a minute or two).

### Binance Transaction History export

Binance's API does not serve all of its past: no rewards before April 2023, no trades on delisted pairs, no
recurring card buys, P2P, Binance Pay or futures. The Transaction History export lists them all. On binance.com:
Orders, Transaction History, Export, all accounts and types, from the day the account opened (Binance splits a
long export into parts; give every part at once). The file holds what a person owns, so keep it outside the
repository and import it on the machine that holds the database:

```bash
.venv/bin/python -m backend.binance_export "Binance-Transaction-History-<date>(UTC+1)-part1-of1.csv"
```

The times inside are in the offset the file name gives; for a renamed file add `--utc-offset +01:00`. Nothing is
stored when a file is not such an export, mixes Binance accounts, or starts after the first movement the API
recorded. Otherwise the export replaces the one imported before, whole, in `history_records` (source `binance`,
dataset `transaction_history`: time, wallet, operation, coin and change; not the account id nor the remarks), and
Binance's past is rebuilt from it: every row up to its last day, the API's records after it. Moves between the
account's own wallets, and into and out of Simple Earn and staking, change where a coin is, not what is held.
Simple Earn credits some rewards inside the position with no row: a redemption that takes out more than went in
counts the rest from that day, and the months before it, back to when the position was opened, are marked partly
unexplained while those rewards may be worth more than a dollar. The command prints how many rows it stored, which
coins Earn overpaid, and the rebuild's line; it exits 1 when nothing was stored or the past could not be rebuilt
(prices unreachable: `.venv/bin/python -m backend.history --reconstruct-only` rebuilds it later). See
`docs/adr/0015-binance-history-from-its-transaction-export.md`.

### OKX's bills

OKX keeps every change to each coin's balance as a bill, with the balance after it: the funding account's since
February 2021 and the trading account's last three months by GET, and each earlier quarter of the trading account as a
file OKX prepares only when asked. Load them once, on the machine that holds the database:

```bash
.venv/bin/python -m backend.okx_history
```

It reads the funding bills and asks OKX for the file of each ended quarter since the first one. That request is the one
the app sends OKX that is not a GET. It waits up to three hours for the files (`--wait-minutes` changes that; OKX says
two hours), downloads and stores them, reads the trading bills of the current quarter, and checks that each balance
follows from the one before. Then it rebuilds OKX's past. Every request to OKX is printed with its method and path; a
file's link, which is signed, is printed by its host only. Every bill is stored once under OKX's own id, in
`history_records` (source `okx`, datasets `funding_bills` and `trading_bills`).

Run it again if it stops: a quarter stored is not read again, and one already asked for is not asked for again (OKX
takes 12 requests for files a day). It exits 1 if:

- the files are not ready in time;
- a bill is missing;
- the funding bills move coins into a product the rebuild cannot follow (it names the bill types);
- prices are unreachable.

Coins in Simple Earn and on-chain staking count as held. Months in which interest paid inside Earn, with no bill of
its own, may be worth more than a dollar are marked partly unexplained. See
`docs/adr/0016-okx-past-from-its-bills-with-one-request-for-a-file.md`.

### KuCoin's ledger

KuCoin lists every change to a coin's balance in its main, trade and margin accounts in its ledger, one day per
request, but no longer gives the balance after each change. Walk it once, on the machine that holds the database:

```bash
.venv/bin/python -m backend.kucoin_history
```

It walks the ledger from 1 January 2024 (`--since YYYY-MM-DD` walks again from another day) to now, about 1,100 GET
requests and a few minutes, and stores every row once under KuCoin's own id in `history_records` (source `kucoin`,
dataset `ledgers`). Then it reads what each account holds, as the sync does, and replays the rows from the empty
account: the two must be equal for every account and coin, but for a difference worth less than a cent (KuCoin
rounds dust). Only then does it rebuild KuCoin's past. Every request to
KuCoin is printed with its method, path and query, which carry no key.

Run it again if it stops: a day walked is not walked again, and a row is stored once. It exits 1 if:

- the walk stopped (KuCoin unreachable or refusing);
- the replay does not give what KuCoin holds, or takes a coin below zero on the way (it names each account and coin,
  and the past is not counted until a run's check holds again): a row is missing, the account is older than the walk,
  or the futures or high-frequency account holds something;
- prices are unreachable.

KuCoin documents a one-year limit on its ledger that it did not enforce in December 2026; once stored, a row is kept.
See `docs/adr/0017-kucoin-past-from-its-ledger-walked-day-by-day.md`.

### MEXC's Spot Statement

MEXC's API serves 90 days of history, so its past comes from the Spot Statement it exports (Wallets, Spot, Spot
Statement, Export, for the whole period it offers). The period is in the file's name only
(`Spot-Spot_Statement-<first day>-<last day>.xlsx`), so keep the name. Sync MEXC first (the import counts the coins of
its spot account as the last sync read them), then import the statement on the machine that holds the database:

```bash
.venv/bin/python -m backend.mexc_history 'Spot-Spot_Statement-2024-10-01-2026-06-30.xlsx'
```

A statement with no movement row proves that nothing entered or left the spot account over its period, so the coins
read now were held, in the same quantities, from its first day to its last. The command stores the statement and
rebuilds MEXC's past from it: each month-end from the statement's first day until the app first recorded MEXC counts
those coins at MEXC's own monthly close (`GET /api/v3/klines`, public, no key; GET requests only). The time before the
statement's first day stays "not counted", with its date as the reason. It prints the coins held and the rebuild; a coin
with no price in a month is named and left out of that month. Run it again after a later export: it replaces the
statement stored.

It refuses, and stores nothing, a statement with any movement row (replaying rows is not done), a file with other
headings, a period it cannot read from the name, and a MEXC the app has not read yet. It exits 1 too when prices are
unreachable: the statement is then stored and `python -m backend.history --reconstruct-only` rebuilds the past. See
`docs/adr/0018-mexc-past-from-a-spot-statement-with-no-movement.md`.

### Bitget's statement

Bitget's API serves 90 days of history and the exports it offers can hold no transaction, so its past comes from two
facts: the one deposit the app knows of (the Bitget place's credited transfer, its description starting with the day,
`YYYY-MM-DD`) and an account statement's report date and total value in USD, read off the PDF. Sync Bitget first (the
command counts the Spot and Funding coins as the last sync read them), then record the statement on the machine that
holds the database:

```bash
.venv/bin/python -m backend.bitget_history <report date YYYY-MM-DD> <total value in USD>
```

It refuses, and stores nothing, unless the coins read now were worth the total on the report date (check 2) and the
deposit on its day or the next (check 3), each within the range from the sum of the coins' lowest to the sum of their
highest daily price on Binance (public candles). The failure names the check. It refuses too a Bitget the app has not
read, a deposit that is not exactly one, in a dollar coin and dated, and a report date before it.

When both hold, the deposit is read as spent on those coins at once and left untouched since: each month-end from the
deposit's day until the app first recorded Bitget counts those coins at Bitget's own monthly close
(`GET /api/v2/spot/market/history-candles`, public, no key; GET requests only). That is worked out, not recorded: the
page lists the stretch under the curve as partly unexplained, with a sentence saying so. The time before the deposit
stays "not counted". The coins are kept as they were when the statement was recorded; later coins do not change the
past, but recording again replaces them with the coins read then. A coin with no price in a month is named and left out of that month. It exits 1 too when prices are unreachable:
the statement is then stored and `python -m backend.history --reconstruct-only` rebuilds the past. See
`docs/adr/0019-bitget-past-from-a-statement-and-a-deposit-worked-out.md`.

### Capital.com statements

Capital.com has no read-only API key, so its history comes from a statement the owner downloads (on capital.com:
LIVE, Statements, New statement, from the first deposit until today). The export is three CSV files; load them on the
machine that holds the database:

```bash
.venv/bin/python -m backend.capital_com funds_history.csv leveraged_trades_history.csv leveraged_orders_history.csv
```

Every row is stored in `history_records` under Capital.com's own id (source `capital_com`, datasets `funds`, `trades`,
`orders`) and flagged as trading (`trading = 1`), so loading a file again, or a later statement that overlaps, never
counts a row twice. The funds history is the account's ledger: a processed deposit or withdrawal is money put in or
taken out; every other processed movement is what the trading made (a closed deal, a correction, a dividend
adjustment, an overnight swap, a rebate). Nothing is stored when a file is not a Capital.com statement, a movement's
type is not known, or the ledger does not start from an empty account with each movement explaining its balance.
The command then sets Capital.com's worth (the last balance), records today's snapshot, rebuilds its past and prints
what was stored, what was put in and taken out, what the trading made by type, and what was not counted (a declined
deposit). The orders history is kept, not read. The figure goes stale after 35 days like any other: load a newer
statement then.

### Trading page

`/trading` (tap Capital.com on the Overview or the dashboard, or *Trading analytics* under it on the Crypto page) shows
each trading account, a source whose stored records are flagged as trading, from those records alone (`GET /trading/accounts`):
nothing is fetched and no exchange rate is needed, so its amounts are in the account's own currency, as its statement
gives them. For Capital.com:

- **Put in against the result.** What was put in (deposits less withdrawals) beside what is left, and the result of the
  trading (every other movement of the ledger), also as a share of what was put in.
- **Where the result came from.** The result split into trades (closed deals), fees (rebates; a deal's spread is inside
  its own result), swaps and funding (overnight swaps) and other (corrections, dividend adjustments), with the
  movements in each.
- **Result over time.** The result added up month by month, from the first movement's month to the last's.
- **Deals and instruments.** From the trades history: the closes of one deal (its `Trade Id`) are one deal, won when its
  result is above zero and lost when below, before the overnight swaps charged on it. The page gives the win rate, the biggest win and loss, the deals Capital.com
  closed itself, and for each instrument its deals, win rate, best and worst deal, swaps and dividends. A row whose
  amount is not a number is left out and counted, and the page says when the trades history does not add up to the
  ledger's deal closes.

A trading account no reader understands yet is listed by name with no figures.

### Crypto places (wallets and exchange accounts besides Binance)

The owner's self-custody wallets and other exchange accounts are stored as **places**, from a JSON
file the owner keeps outside the repository (addresses tie a person to their coins, and the
repository is public). Load it on the machine that holds the database, then read it back:

```bash
.venv/bin/python -m backend.crypto_places places.json   # replaces the stored set; nothing is stored if any place is invalid
curl localhost:8001/crypto/places
```

Each place has a `key`, a `kind` (`wallet` or `exchange`), a `name`, an `access` (`open`, or `lost`
for a wallet that can no longer be opened), a `holding` and optional `note`, `addresses`
(`chain`, `address`) and `credits` (a `transfer` sent to the place, its `coin`, `amount`, and whether
the place `credited` it). `holding` is `held_unmeasured` for money known to be there with no
reader to measure it (never counted as zero), `empty` for a confirmed zero, and `negligible` for a place
that was checked and holds next to nothing: it is not counted, and the Overview does not list it. A place is part of net
worth only once a reader measures it. The one reader so far is the Bitcoin wallets' (every daily
sync): for each open `wallet` it asks mempool.space for the confirmed balance of each address whose
`chain` is `bitcoin`, so that service sees those addresses; they are never written to the app log.
The wallet then shows among the assets, with its BTC amount, and leaves "not connected". If the
explorer cannot be reached, the last reading stays with its date, the sync is reported as failed and
tried again; a wallet never read stays "not connected". Unconfirmed transactions are not counted.
The same sync reads each address's confirmed transactions and keeps, per transaction, what it added
to the wallet and the day its block was mined (never an address), so the net-worth curve, the crypto
class and "change since last month" carry the wallet from when its coins arrived rather than from the
first reading.

### CoinEx (from its exported balance history)

CoinEx's API turns this machine away, so CoinEx is read from the balance history it exports, from the first day
on: one sheet with the columns `Time`, `Account`,
`Operation`, `Coin`, `Asset change` and `Balance`. The file holds what a person owns, so keep it outside the
repository and import it on the machine that holds the database:

```bash
.venv/bin/python -m backend.coinex coinex_balance_history.xlsx
```

It prints how many rows it imported, the coins it counted and their CHF value, the coins Binance has no price for, and how
the past was rebuilt. Each balance must follow from the one before it, so an export with rows missing is refused and
nothing is stored. An import replaces the export imported before, whole: after emptying CoinEx, export again
and import that file, and CoinEx drops to zero. The import records today's snapshot and rebuilds CoinEx's past from
the export (it needs Binance's public prices and Frankfurter; if they cannot be reached the holdings are still stored,
the command exits 1 and `.venv/bin/python -m backend.history --reconstruct-only` rebuilds the past later).

On the Overview CoinEx is an asset that lists every coin it holds, and its note names the coins that count as zero
because Binance has no price for them (today, and in every month of the past). Its coins are the import's: money moved
out of CoinEx counts there until CoinEx is exported and imported again, and those days keep it (a recorded snapshot is
never rewritten). It turns orange 35 days after the import, as a reminder to export again. See
`docs/adr/0014-coinex-from-its-balance-history-export.md`.

**Every sync prices the accounts read from a file again** (CoinEx, Crypto.com, SwissBorg, and Capital.com's dollars at
today's rate), from what their last import stored and without the file. Only today's value changes: the past, the costs
and the money put in stay as they were. A coin no source prices that day keeps its last value, and the account's note
gives the day of that price. The date beside the account stays the import's, and its note says when the prices are newer
than the coins. See `docs/adr/0029-imported-accounts-are-priced-by-every-sync.md`.

### Crypto.com (from its app export)

Crypto.com is read from the CSV its phone app exports: Accounts › History › Export, "Crypto Wallet", **from the account's
first day** on. Keep the file outside the repository and import it on the machine that holds the database:

```bash
.venv/bin/python -m backend.crypto_com crypto_transactions_record.csv
```

It reads purchases paid in CHF and withdrawals, and refuses the file, naming the row, at any other kind. A withdrawal and
the Binance deposit with the same chain transaction are one transfer: the deposit then costs what was paid at Crypto.com,
and the money put in is the francs paid, counted once. An import replaces the export imported before, whole. See
`docs/adr/0027-crypto-com-from-its-app-export.md`.

### SwissBorg (from its account statement)

SwissBorg has no API, so SwissBorg is read from the account statement its mobile app exports: Profile › Account
Statement, format "Excel File", **from the account's first day** on. Keep the file outside the repository
and import it on the machine that holds the database:

```bash
.venv/bin/python -m backend.swissborg swissborg_statement.xlsx
```

No row of the statement gives a balance, so each coin's balance is its rows added up from the account's first day. A
statement that starts later is refused, and nothing is stored: the command names the coins its rows take below zero
and asks for a statement from the first day. A row the reader cannot explain (an unknown type, a sign that does not
fit, an Alpha redemption it cannot match) is refused the same way, with its row number. Alpha deals are written twice
in the statement, and the reader counts them once (`backend/history/swissborg.py` says how). Shares bought through
SwissBorg are listed as held, with no price.

An import replaces the statement imported before, whole, and works like CoinEx's: it prints what it counted, records
today's snapshot and rebuilds SwissBorg's past. A coin SwissBorg names differently from Binance (HYPERLIQUID is HYPE,
BITTENSOR is TAO, ETHENA is ENA) is read under Binance's ticker. A coin Binance has no price for counts at CoinGecko's
when it was proven to be that coin (BORG, ATH, CARV and DGLD, `docs/adr/0021-coingecko-prices-coins-binance-does-not-list.md`);
any other is listed on the Overview with its amount and counts as zero.

Every sync prices the stored coins again (see CoinEx above). To do it by hand and rebuild the past and the costs as an
import does, without the file:

```bash
.venv/bin/python -m backend.swissborg --stored
```

To check a statement against the end balances of the app's PDF Summary for the same period, write them in a JSON
file outside the repository (`{"BTC": "0.5", "BORG": "120"}`, under SwissBorg's names) and run:

```bash
.venv/bin/python -m backend.swissborg swissborg_statement.xlsx --check end_balances.json
```

It stores nothing, prints each coin whose rows add up to something else, and exits 1 when any does. See
`docs/adr/0020-swissborg-from-its-account-statement.md`.

### Monthly fixed costs

The costs on the Overview page are stored in the database and edited on the page, so a new cost
needs no code change. The first list comes from a JSON file the owner keeps outside the repository
(what a person pays each month is theirs, and the repository is public). Load it once on the
machine that holds the database:

```bash
.venv/bin/python -m backend.fixed_costs costs.json   # [{"name": "Phone", "per_month_chf": 50}, ...]
```

It stores the file only while no cost is stored, so running it again never undoes an edit, and
nothing is stored if any cost is invalid (a name is needed, and an amount above zero).

### Stocks page

`/stocks` (tap IBKR on the dashboard, or *Stocks* in the stock view; its data is `GET /stocks/holdings`,
since a page and an API route never share a path) shows the IBKR account the
way the Crypto page shows coins. At the top: what the account is worth, what was **put in**
(money deposited less money taken out, each in CHF at its day's rate) and the difference, with
that difference drawn month by month since the account opened. A deposit raises the worth and
what was put in alike, so it never reads as profit. Below: every stock (whatever IBKR calls it: share, ETF, ADR), largest first, with
its logo, its worth, its cost (the average cost of its buys in CHF, commission included, at each trade's
rate; a sale takes its share out), and, on a tap, its own profit-and-loss line (each month end
priced at IBKR's last close that month) and its full name. Cash not invested is a line of its
own. When the trades explain less than is held (shares transferred in, a split), the
difference is "Not in history", as for coins; with any share transfer stored, what was put in
is unknown and the account has no line.

The logos are files on this machine, in the git-ignored `data/stock_logos/`. Fill it once, and again whenever
newer logos are wanted; the running app picks them up without a restart:

```bash
.venv/bin/python -m backend.stock_logos
```

It downloads the same files whatever you hold (a whole set of US-listed companies, and a fixed list of Swiss
companies and fund issuers), so no website learns what is in the account, and nothing you hold is in this
repository. A fund shows its issuer's mark. A stock with no logo shows its first letter; to give it one, name a
file of the set in `data/stock_logos.json` (`{"<ticker>": "<file name without its ending>"}`). The logos are
trademarks of their companies and the set states no licence, so do not commit them.

An account whose base currency is not the franc needs the ECB rate of each day (Frankfurter), saved once
known. When it is not saved yet and the rate website cannot be reached, or answers without rates, the page
still answers: the worth and the cash show, what was put in and what each stock cost read unknown (never zero, never
a guessed rate), a line shows the months whose rate is saved, and the page says a price source did not answer;
the next load asks again. A rate the website answered that it does not publish is not blamed on it.

### Overview page (the main view)

`/` opens on the money laid out the Rich Dad Poor Dad way: an asset puts money in your pocket, a
liability takes it out. The headline sets **passive income per month** against the **monthly costs
you entered** and shows how much of them the income covers, and the monthly gap (while no cost is
entered, it falls back to **spending last month**, as measured). Below it the book's two statements:

An **income statement** (what comes in and what goes out each month):

- **Income**: each source whose income is known, with what it paid, as a monthly average over the
  last twelve full months it was read, and the total (a floor, said so, while any source's income
  is unknown).
- **Expenses**: the monthly costs you entered (each line and their total: *Edit costs* adds,
  changes and deletes a line, always in CHF), and last month's measured spending (bank lines and
  cash, not split into recurring and one-off, and not added to the total). Entered costs are what
  you typed, not spending the app measured, and the page says so.

A **balance sheet** (what you own and what you owe today):

- **Assets**: every shown source with its value and what it paid, as a monthly average over the
  last twelve full months it was read: Binance Earn and staking rewards (valued at their month's
  close), Wise interest (only months with a stored statement line), IBKR dividends and interest
  less withholding tax. A holding typed in by hand has no known income.
- **Liabilities**: real debts only, each a negative holding. The monthly costs are expenses.

A figure the data cannot back is shown as *Unknown*, never zero. While any asset's income is unknown
or a holding is not connected, passive income reads "At least …" and the coverage "At least …%".
Holdings no reader covers are named "Not connected" rows (Interactive Brokers until its key is set,
Frankly pillar 3a and UBS fund until a hand-typed holding carries their name, and any wallet or
exchange account under *Crypto places* whose `holding` is `held_unmeasured`), so the totals never look complete when
they are not. The page reads `GET /overview` (`?currency=USD` converts every amount); the
net-worth curve and sources moved to `/net-worth`, and the page needs no new data source.

**Returns** (under the balance sheet, from `GET /returns`, which takes `?currency=` too): the return over every
account whose money put in is known first, then one line per account; a tap opens what its return is made of. An
account's **put in** is its deposits less its withdrawals, each at its own day's value in CHF (IBKR's at the ECB rate of
its day; a stablecoin at 1 USD and any other coin at its Binance month close, through the ECB's USD/CHF rate of the
day), its **gain** is its value now less what was put in, and its **return** the gain divided by the put in, over the
whole time held. More taken out than put in gives a gain and no percent. Under each return, and under the total's, stands
its **yearly rate**: the one steady rate that would have turned the same deposits and withdrawals, each from its own day,
into the value now (the money-weighted rate, a spreadsheet's XIRR), so accounts held for different times compare. It
tells how the past went and is no forecast. Where the money was in for less than a year, or no single rate fits, the page says so
instead (ADR 0030). The put in is known for
IBKR, for every exchange whose deposits and withdrawals are stored (OKX, BloFin, Capital.com, KuCoin, CoinEx), for
Binance once its Transaction History export is imported, for Crypto.com and SwissBorg from their imported files, for the
Bitcoin wallets (each confirmed movement at its day's value), and for any account whose moves you confirmed (below).
Every other account says "put in: not known" and why (Bitget, MEXC and Bybit store no full record of deposits and
withdrawals; a bank account's money in is income; a holding typed by hand has no movements), and is left out of the total, which says how many accounts
and how much of the value it covers. A move between two of your accounts is out of one and into the other, so in the
total it is neither put in nor gain (ADR 0023).

**Moves you confirmed** fill in what no record holds: the deposits of an exchange that serves no old history, a closed
exchange, a wallet coins passed through. Keep them in a JSON file outside the repository and load it on the machine that
holds the database:

```bash
.venv/bin/python -m backend.confirmed_moves moves.json   # replaces the stored set; nothing is stored if any row is invalid
```

It holds `accounts` (`key`, `name`, and an optional `assumed` sentence the page shows), `moves` (`account`, `day`,
`coin`, a signed `amount`, optional `transaction` and `value_chf`) and `values` (a stored move and the `value_chf` it
really was). A move a record already holds is not counted twice. An account with moves and no holding is listed under
"Closed or emptied", worth nothing, its gain or loss in the total. The total names every account with something assumed
(ADR 0028).

### Getting the keys

- **OKX**: create an API key in OKX's API management with only the *Read* permission (no trading, no
  withdrawals), a passphrase of your choice, and bind it to the server's IPv4 address (OKX refuses a key from
  an address outside its whitelist; the app connects to OKX over IPv4 for that reason). Put `OKX_API_KEY`,
  `OKX_API_SECRET` and `OKX_API_PASSPHRASE` in `.env`. A key OKX refuses shows as "refused the API key" on the
  dashboard.

- **KuCoin**: create an API key in KuCoin's API management with only the *General* permission (no
  trading, no transfer, no withdrawals), a passphrase of your choice, and bind it to the server's IPv4
  address (KuCoin accepts a key from a bound address only; the app connects to KuCoin over IPv4 for that
  reason). Put `KUCOIN_API_KEY`, `KUCOIN_API_SECRET` and `KUCOIN_API_PASSPHRASE` in `.env`. A key KuCoin
  refuses shows as "refused the API key" on the dashboard.

- **BloFin**: create an API key in BloFin's API management with only the *Read* permission (no trading, no
  transfers, no withdrawals) and a passphrase of your choice. Put `BLOFIN_API_KEY`, `BLOFIN_API_SECRET` and
  `BLOFIN_API_PASSPHRASE` in `.env`. A key BloFin refuses shows as "refused the API key" on the dashboard. BloFin
  keys expire (90 days by default): create a new one then.

- **MEXC**: create an API key in MEXC's API management with only the read permissions (no trading, no
  withdrawals) and bind it to the server's IPv4 address (the app connects to MEXC over IPv4 for that reason).
  Put `MEXC_API_KEY` and `MEXC_API_SECRET` in `.env`. A key MEXC refuses shows as "refused the API key" on the
  dashboard.

- **Bitget**: create an API key in Bitget's API key settings with only the *Read-only* permission (no
  trading, no withdrawals), and bind it to the server's IP. Put `BITGET_API_KEY`, `BITGET_API_SECRET` and
  `BITGET_API_PASSPHRASE` (the passphrase chosen when creating the key) in `.env`. A key Bitget
  refuses shows as "refused the API key" on the dashboard.

- **Bybit**: API Management → Create New Key → System-generated API Keys, give it *Read-Only* (no
  trading, no transfers, no withdrawals) and bind it to the server's IP. Put `BYBIT_API_KEY` and
  `BYBIT_API_SECRET` in `.env`. A key with more permissions still works: the app sends only reads.
  Make the key on the main account, not a sub-account: the app reads every sub-account through it.

- **Binance**: API Management → Create API → tick only *Enable Reading* (no
  trading, no withdrawals) and restrict it to the server's IP. Put
  `BINANCE_API_KEY` / `BINANCE_API_SECRET` in `.env`.
- **Wise**: Settings → API tokens → Add new token, *Read only*. Put it in
  `WISE_API_TOKEN`. Only balances sync: Wise no longer supports request signing
  (SCA) on personal accounts (PSD2), so its statement endpoint is unusable and is
  not requested. This is expected, not a sync error; the dashboard says so under
  the Wise row.
- **IBKR**: Client Portal → Performance & Reports → Flex Queries. Create an
  Activity Flex Query (XML; any period, each request names its own days) with the
  sections *Net Asset Value (NAV) in Base*, *Open Positions*, *Trades*, *Prior
  Period Positions*, *Cash Transactions* (at least *Deposits & Withdrawals*) and
  *Transfers*; note its Query ID. Then in *Flex Web Service Configuration* enable
  the service and generate a token (optionally IP-restricted). The token only reads
  reports. Put them in `IBKR_FLEX_TOKEN` / `IBKR_FLEX_QUERY_ID`.

## Prerequisites

- Python 3.11+
- Node.js 22.18+ (the frontend unit tests use Node's built-in TypeScript support)
- A Tailscale network (for mobile / remote access)
- `curl` on the server

## Quick start (development)

### 1. Backend

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Optional: copy and fill in the keys of the sources you use
cp .env.example .env

python main.py
```

The dev API is now at `http://127.0.0.1:8000`; visit `/docs` for Swagger UI.

### 2. Frontend (development mode)

```bash
cd frontend
npm install
npm run dev
```

The Vite dev server starts at `http://127.0.0.1:5173` and calls the dev API at
`http://127.0.0.1:8000`.

### 3. Verify

```bash
curl http://127.0.0.1:8000/health
# {"status":"ok"}
```

## Production deployment

The live app runs on **stella** as one process on **port 8001**: FastAPI serves
the API and the built frontend (`index.html` is served with `Cache-Control: no-cache`, so an
ordinary reload shows a new build). It runs from the checkout at
`~/Projects/finance_dash` on `main`, with its virtualenv in `.venv`, under the
systemd user unit `finance-dash.service` (uvicorn on `0.0.0.0:8001`, `.env`
loaded as an optional `EnvironmentFile`, restarted on failure).

### Deploying a change

```bash
cd ~/Projects/finance_dash
git pull
(cd frontend && npm ci && npm run build)   # frontend/dist is not committed
systemctl --user restart finance-dash.service
```

Run `.venv/bin/pip install -r requirements.txt` before the restart when
`requirements.txt` changed, and restart after any `.env` change. When the change touches
the reconstructed past (`backend/history/reconstruct.py`), rebuild it after the restart:
`.venv/bin/python -m backend.history --reconstruct-only`. Leave
`VITE_API_BASE_URL` unset (or empty) for the build so the page calls the host
it was loaded from. Check the service with
`systemctl --user status finance-dash.service` and
`journalctl --user -u finance-dash.service`.

### First install

```bash
cp deploy/systemd/finance-dash.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now finance-dash.service
```

### Daily sync and backup

Two user timers, installed and enabled on stella (with lingering on, so they run
while nobody is logged in):

| Unit | What it does |
|------|--------------|
| `finance-dash-sync.timer` | 06:00 daily (catches up after downtime): `POST /sync/all` syncs every configured source (Binance, Bitget, Bybit, KuCoin, OKX, MEXC, BloFin, Wise, IBKR, the Bitcoin wallets), prices the accounts read from a file again (Capital.com, CoinEx, Crypto.com, SwissBorg) and writes the day's snapshot. When every source fails (the endpoint answers 502) or the app is down, the service tries again every hour, up to 5 times |
| `finance-dash-backup.timer` | 06:30 daily: `python -m backend.backup`, a consistent SQLite copy in `~/backups/finance_dash/`, last 30 kept |

To install them on a new machine: copy `deploy/systemd/finance-dash-*.service`
and `finance-dash-*.timer` to `~/.config/systemd/user/`, run
`systemctl --user daemon-reload`, then
`systemctl --user enable --now finance-dash-sync.timer finance-dash-backup.timer`.
Without `loginctl enable-linger $USER`, user timers only run while you are
logged in. The sync button on the dashboard runs the same sync on demand.

The dashboard's sync line shows when the last sync that worked ran. When the
latest sync of a source failed, it reads "Sync failed, figures from 9 Dec" (or
"Wise sync failed, …" when only some failed) with a plain reason such as "could
not connect (no network?)". The raw error is written only to the app log
(`journalctl --user -u finance-dash.service`), since it can carry a signed
request URL.

Some mornings IBKR has not finished the day's statement at 06:00 (its error 1004). The sync asks for it again up to
three times, half a minute apart. If it is still not finished, the account keeps its last value and date, and the
reason reads "did not have its statement ready yet"; the next sync, or the sync button later that day, reads it.

Exchange rates come from Frankfurter (the ECB's) and each is saved. When it does not answer, the last
saved rate counts and the page says "Old exchange rate". When a currency has no saved rate either, no
rate is guessed: a source holding that currency keeps all its last values and its sync fails with "found no
exchange rate for one of its currencies" while the others go on, a holding typed in that currency is not
saved, and a page asked for in that currency says which rate is missing.

### Access via Tailscale (mobile / remote)

From the phone, open `http://<tailscale-ip>:8001`. The port must not be exposed
to the public internet; only Tailscale peers should reach it.

## Freshness

`GET /freshness` lists how old each shown source's figure is:

```json
{
  "stale_after_days": 35,
  "stale": ["wise"],
  "actions": ["Check the Wise sync (keys in .env, sync log)"],
  "sources": [{"source": "wise", "label": "Wise", "kind": "automatic",
               "as_of": "2026-10-01", "age_days": 40, "stale": true,
               "action": "Check the Wise sync (keys in .env, sync log)"}]
}
```

Configured automatic sources are listed even before their first sync, and every
holding typed by hand or loaded from a statement (`kind` `statement`: Capital.com, CoinEx, Crypto.com and SwissBorg, dated from their last import) is listed. A source is stale when its figure is more than
35 days old (automatic sources count from their last good sync). An empty
`stale` list means nothing needs attention.

Every change (sync, manual value) rewrites today's snapshot, so the curve and
"since last month" move with it. "Since last month" compares only the accounts that had a value at
the end of last month: an account with no value then (read for the first time since, or unknown on
that day) is left out of the change and named under it ("Without Bitget and MEXC: no figure on 30 Nov"),
so it never reads as new money. An account emptied since then counts as zero now.

## Configuration

| Environment variable | Required | Default | Description |
|---------------------|----------|---------|-------------|
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | For Binance | — | Read-only Binance key |
| `BITGET_API_KEY` / `BITGET_API_SECRET` / `BITGET_API_PASSPHRASE` | For Bitget | — | Read-only Bitget key, its secret and its passphrase |
| `BYBIT_API_KEY` / `BYBIT_API_SECRET` | For Bybit | — | Bybit key and its secret (read-only recommended) |
| `KUCOIN_API_KEY` / `KUCOIN_API_SECRET` / `KUCOIN_API_PASSPHRASE` | For KuCoin | — | Read-only KuCoin key, its secret and its passphrase |
| `OKX_API_KEY` / `OKX_API_SECRET` / `OKX_API_PASSPHRASE` | For OKX | — | OKX key, its secret and its passphrase (read-only recommended) |
| `MEXC_API_KEY` / `MEXC_API_SECRET` | For MEXC | — | MEXC key (read-only recommended) and its secret |
| `BLOFIN_API_KEY` / `BLOFIN_API_SECRET` / `BLOFIN_API_PASSPHRASE` | For BloFin | — | Read-only BloFin key, its secret and its passphrase |
| `WISE_API_TOKEN` | For Wise | — | Wise personal token (read only) |
| `WISE_PROFILE_ID` | No | personal profile | Wise profile to read |
| `IBKR_FLEX_TOKEN` / `IBKR_FLEX_QUERY_ID` | For IBKR | — | Flex Web Service token and Activity Flex Query id |
| `FINANCE_DASH_DB_FILE` | No | `./finance_dash.db` | Path to SQLite database file |
| `FINANCE_DASH_BACKUP_DIR` | No | `~/backups/finance_dash` | Backup destination |
| `FINANCE_DASH_BACKUP_KEEP` | No | `30` | Daily backups kept |
| `VITE_API_BASE_URL` | No | same origin (prod), `http://127.0.0.1:8000` (dev) | API base URL baked into the frontend build |

## Project structure

```
finance_dash/
├── backend/             # FastAPI app
│   ├── api.py           # Routes
│   ├── config.py        # App configuration
│   ├── database.py      # SQLite repository
│   ├── csv_source/      # Neon CSV parser (hidden source)
│   ├── fx/              # FX rate service
│   ├── sources/         # Binance, Bitget, Bybit, KuCoin, OKX, MEXC, BloFin, Wise, IBKR adapters and the Bitcoin wallets reader
│   ├── coinex/          # CoinEx from its balance history export (python -m backend.coinex <file>)
│   ├── crypto_com/      # Crypto.com from its app export (python -m backend.crypto_com <file>)
│   ├── swissborg/       # SwissBorg from its account statement (python -m backend.swissborg <file>)
│   ├── exported_account.py # What CoinEx, Crypto.com and SwissBorg share: an account imported from a ledger file
│   ├── sync/            # Sync engine (automatic sources)
│   ├── repricing.py     # The accounts read from a file, priced again by every sync
│   ├── history/         # Past-data backfill and reconstructed past (python -m backend.history)
│   ├── snapshots.py     # Daily snapshots + monthly curve
│   ├── capital_com.py   # Load a Capital.com statement (python -m backend.capital_com)
│   ├── binance_export.py # Import Binance's Transaction History export (python -m backend.binance_export)
│   ├── okx_history.py   # Load OKX's bills and rebuild its past (python -m backend.okx_history)
│   ├── kucoin_history.py # Walk KuCoin's ledger and rebuild its past (python -m backend.kucoin_history)
│   ├── mexc_history.py  # Import MEXC's Spot Statement and rebuild its past (python -m backend.mexc_history)
│   ├── stocks.py        # Stocks page: IBKR account, money put in, each stock
│   ├── stock_logos.py   # The stocks' logos: download once, find each one (python -m backend.stock_logos)
│   ├── flows.py         # Money put into each account: deposits and withdrawals, transfers between accounts
│   ├── confirmed_moves.py # Load the moves the owner confirmed that no record holds (python -m backend.confirmed_moves)
│   ├── returns.py       # Overview page: the return and the yearly rate of each account and of the total
│   ├── yearly_rate.py   # The one yearly rate at which dated deposits and withdrawals grow to the value now
│   ├── income.py        # Passive income per source: Binance rewards, Wise interest, IBKR dividends
│   ├── overview.py      # Overview page: income statement and balance sheet, passive income against costs
│   ├── freshness.py     # Per-source age and stale list
│   ├── spending.py      # Monthly spending, cash matched once
│   ├── backup.py        # Daily SQLite backup
│   └── tests/           # Pytest test suite
├── frontend/            # React + Vite app
│   └── src/
│       ├── api/         # API client
│       ├── components/  # Shared UI components
│       ├── context/     # Theme + currency providers
│       ├── hooks/       # Custom React hooks
│       ├── lib/         # Shared types
│       └── pages/       # Overview, Net worth, Crypto, Stocks, Update, Settings
├── deploy/systemd/      # User units: app, daily sync, daily backup
├── docs/
│   └── v1_plan.md       # PRD v1 scope reference
├── main.py              # Uvicorn launcher
└── requirements.txt     # Python dependencies
```

## Testing

```bash
python -m pytest -q          # backend
(cd frontend && npm test)    # frontend unit tests (node:test)
```

No test reaches a real account: every source is exercised against mocked
responses shaped after the official API docs.

## License

MIT
