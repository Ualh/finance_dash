# Crypto

The Crypto page (`/crypto`) shows all the crypto the app counts as one figure under `All crypto accounts`, then the same crypto seen three ways behind a `Coins` / `Exchanges` / `Wallets` switch. `Coins` lists each coin once, over every exchange and wallet that holds it, largest first unless another order is picked, with its worth and what it made against the cost known of it; a tap shows where it is held. `Exchanges` lists each exchange with its worth, what was put in where that is stored, and the coins it holds. `Wallets` lists each Bitcoin wallet with its worth and the cost of the bitcoin an exchange sent it. The view chosen and the coin order are remembered in the browser.

## Sub-features

- `cry-empty` says `No coins yet: they appear after the next sync.` under `CHF 0` while no crypto is read.
- `cry-switch` has `group "Show by"` with `button "Coins"`, `button "Exchanges"` and `button "Wallets"`, exactly one pressed; a reload keeps the choice.
- `cry-coins` lists each coin once (`Bitcoin 0.054 BTC · 2 places`), `Known cost … · …` above the list, and an account only known by its total as its own row (`Unified: only their total`), so the list adds up to the headline.
- `cry-coin-sort` has `combobox "Sort coins"` above the coin list: `Largest worth` (the default), `Highest profit, CHF`, `Lowest profit, CHF`, `Highest profit, %`, `Lowest profit, %` and `Name`. In a profit order each coin's change shows the profit it is ordered by (`+CHF 30`, `+300%`, `Part +14%`); the coins without that profit (no known cost, no price; in percent also a cost of nothing) come after the others, largest worth first; a coin worth under CHF 1 leaves `Small coins` for its own row when the order measures it (in CHF, a profit or loss of at least CHF 1; in percent, any known percent); `Small coins` and the rows not split by coin stay last in every order. A reload keeps the order (`finance-dash:crypto-coin-order`).
- `cry-coin-detail` opens a coin: `Cost known for … of … BTC`, one line per place it is held, and for Binance's part `At Binance` with its profit-and-loss line or `Too little history for a line yet.`
- `cry-swissborg-cost` gives SwissBorg's coins the cost its stored statement proves: a coin bought with francs reads `Cost CHF …` at SwissBorg, one deposited from Binance carries the cost that withdrawal took out, and a coin deposited from where no record says keeps that part out (`Cost known for 1.1 of 3.1 SOL`, and `Cost CHF 100 of 1.1 SOL` on its SwissBorg line). The SwissBorg exchange reads `Known cost …`.
- `cry-exchanges` lists each exchange; one with stored deposits reads `Put in … · since …` with its gain, and opens to `Put in … · Worth …` and `Deposited … · Withdrawn …`; a footer says how much `came from outside your accounts`.
- `cry-wallets` lists each Bitcoin wallet with `… BTC · Cost …` or `Cost unknown`.
- `cry-nav` opens the page from the Net worth page and the Overview.

## How to get to it (user POV)

- Open `/crypto` (a reload does the same).
- On the Overview, choose `link "Binance ›"` in Assets.
- On `/net-worth`, choose the `Binance` source row, or choose `button "Crypto …%"` and then `link "Coins ›"`.

## Driving it with control.sh

Preconditions:

- Baseline instance, 390 px wide, then `$S seed $RUN`: it writes invented Binance coins (BTC, ETH, DOGE), a Bybit total, a Bitcoin wallet, an IBKR stock, a BloFin account with one USDT deposit. Say in the proof that the rows are seeded.
- For the BloFin put-in (`cry-exchanges`), launch with `FD_VERIFY_ALLOW_FX=1`: pricing the deposit asks the public FX service.
- Never press `Sync now` on a seeded instance: the seeded wallet makes the sync ask the Bitcoin explorer (blocked, logged as an error in `sync_log`).

- **Fresh state.** Before seeding, `$S browser $RUN open "$($S url $RUN)/crypto"`: `heading "Crypto"`, `"CHF 0"`, `"All crypto accounts"`, `button "Coins"` pressed and `"No coins yet: they appear after the next sync."`.
- **Coins.** After seeding, reload. The headline equals `crypto_chf` in `$S api $RUN GET /crypto/holdings`; the rows are `DisclosureTriangle "Bitcoin …"`, `"Ethereum …"`, `"Dogecoin …"` and a `"Bybit"` row `"Unified: only their total"`. The worth of the rows adds up to the headline.
- **Coin order.** After seeding, give more coins an invented cost and add two small coins, through the app's repository as `seed` does (run from the repo root; `$S sql` is read-only):

  ```bash
  .venv/bin/python - "$($S doctor $RUN | sed -n 's/.*database is the scratch file //p')" <<'PY'
  import sys; sys.path.insert(0, ".")
  from backend.database import SQLiteRepository
  repo = SQLiteRepository(sys.argv[1])
  repo.replace_coin_balances([{"asset": "BTC", "quantity": 0.004, "value_chf": 320.0},
                              {"asset": "ETH", "quantity": 0.2, "value_chf": 539.4},
                              {"asset": "DOGE", "quantity": 300.0, "value_chf": 40.0},
                              {"asset": "SOL", "quantity": 0.003, "value_chf": 0.4},
                              {"asset": "PEPE", "quantity": 20000.0, "value_chf": 0.2}])
  repo.replace_coin_history([{"asset": a, "quantity": q, "cost_chf": c, "flows": {"bought": q}} for a, q, c in
                             [("BTC", 0.004, 280.0), ("ETH", 0.2, 600.0), ("DOGE", 300.0, 10.0), ("SOL", 0.003, 150.0)]])
  repo.close()
  PY
  ```

  Their worth still adds up to the seeded Binance total. Reload. `Largest worth`: Bitcoin, Ethereum, Dogecoin, `Small coins` (`SOL, PEPE`), then the rows not split by coin (BloFin, Bybit). Pick each order with `$S browser $RUN fill "$($S ref $RUN 'combobox "Sort coins"')" "Lowest profit, CHF"` (the option's label): `Highest profit, CHF` reads Bitcoin (`Part +CHF 40`), Dogecoin (`+CHF 30`), Ethereum (`−CHF 61`), Solana (`−CHF 150`), then `Small coins` (`PEPE`) and the rows not split by coin; `Lowest profit, CHF` the reverse of those four; `Highest profit, %` Dogecoin (`+300%`), Bitcoin (`Part +14%`), Ethereum (`−10%`), Solana (`−100%`); `Lowest profit, %` its reverse; `Name` Bitcoin, Dogecoin, Ethereum, then `Small coins` with SOL again, and the changes read as under `Largest worth`. Reload: the order picked is still selected, and `$S browser $RUN eval "() => localStorage.getItem('finance-dash:crypto-coin-order')"` prints its key (`profit_chf_low`). Screenshot the default and each profit order at 390 px.
- **A coin.** Click it with `$S browser $RUN click "$($S ref $RUN 'DisclosureTriangle "Bitcoin')"`: the name of a row holds its amounts, so match only its first word. The detail lists `Cost known for 0.004 of 0.054 BTC`, a line each for `Demo hardware wallet` and `Binance`, and `At Binance` with `Too little history for a line yet.`
- **SwissBorg's cost.** After seeding, store an invented SwissBorg statement, its holdings and one Binance withdrawal it received, through the app's repository as `seed` does, then rebuild the costs as the daily sync does after Binance's (no network: every currency is CHF, the hand-over reads stored rows only):

  ```bash
  .venv/bin/python - "$($S doctor $RUN | sed -n 's/.*database is the scratch file //p')" <<'PY'
  import json, sys; sys.path.insert(0, ".")
  from decimal import Decimal
  from backend.database import SQLiteRepository
  from backend.history import swissborg
  from backend.history.balances import Entry
  from backend.place_cost import rebuild_place_costs
  repo = SQLiteRepository(sys.argv[1])
  rows = [("2025-01-02 08:00:00", "Deposit", "CHF", "500"), ("2025-01-03 09:00:00", "Sell", "CHF", "-200"),
          ("2025-01-03 09:00:00", "Buy", "BTC", "0.003"), ("2025-01-04 08:00:00", "Deposit", "SOL", "2"),
          ("2025-01-05 09:00:00", "Sell", "CHF", "-100"), ("2025-01-05 09:00:00", "Buy", "SOL", "1"),
          ("2025-01-10 10:05:00", "Deposit", "ETH", "0.1"), ("2025-02-01 08:00:00", "Payouts", "SOL", "0.1")]
  held, entries = {}, []
  for at, kind, coin, change in rows:
      held[coin] = held.get(coin, Decimal(0)) + Decimal(change)
      entries.append(Entry(at, "Wallet", kind, coin, Decimal(change), held[coin]))
  swissborg.store(repo, entries)
  line = lambda coin, quantity, chf: {"label": f"SwissBorg Wallet {coin}", "asset_class": "crypto", "value_chf": chf,
                                      "native_amount": quantity, "native_currency": coin}
  repo.replace_source_holdings("swissborg", "statement", [line("BTC", 0.003, 270.0), line("SOL", 3.1, 465.0),
                                                          line("ETH", 0.1, 270.0), line("CHF", 200.0, 200.0)])
  repo.save_history_batch("binance", "withdrawals", [{"record_id": "demo-withdrawal", "occurred_at": "2025-01-10T10:00:00+00:00",
      "payload": json.dumps({"id": "demo-withdrawal", "coin": "ETH", "amount": "0.1", "transactionFee": "0.001",
                             "status": 6, "txId": "demo-tx", "address": "0xmadeupdemo"})}])
  repo.replace_coin_history([{"asset": "BTC", "quantity": 0.004, "cost_chf": 280.0, "flows": {"bought": 0.004}}],
                            withdrawals=[{"withdrawal_id": "demo-withdrawal", "quantity": 0.101, "cost_chf": 250.0}])
  print(rebuild_place_costs(repo))
  repo.close()
  PY
  ```

  It prints `place costs: SwissBorg 4 of 4 coins with a known cost`. Reload. The headline grows by the SwissBorg worth, CHF 1'205. Open `DisclosureTriangle "Solana`: `Cost known for 1.1 of 3.1 SOL: Cost CHF 100 · Worth CHF 165`, +CHF 65, and the line `SwissBorg · 3.1 SOL · CHF 465 · Cost CHF 100 of 1.1 SOL`. Open `DisclosureTriangle "Ethereum`: `Cost known for 0.1 of 0.3 ETH: Cost CHF 250 · Worth CHF 270` (the seeded Binance ETH has no cost), and the line `SwissBorg · 0.1 ETH · CHF 270 · Cost CHF 250`. Open `DisclosureTriangle "Bitcoin`: `Cost known for 0.007 of 0.057 BTC: Cost CHF 480 · Worth CHF 590`. Choose `button "Exchanges"`: `SwissBorg` reads `Known cost CHF 750` (its CHF 200 of francs included). Read back `$S api $RUN GET /crypto/holdings` and `$S sql $RUN "select * from place_coin_costs"`. Screenshot each open coin and the Exchanges view at 390 px.
- **Exchanges.** Choose `button "Exchanges"`: `BloFin`, `Binance`, `Bybit` rows. Open `BloFin`: `Put in`, `Worth`, `Deposited`, `Withdrawn`, matching `$S api $RUN GET /crypto/places/profit`.
- **Wallets.** Choose `button "Wallets"`: `DisclosureTriangle "Demo hardware wallet …"` with `Cost unknown`.
- **Choice kept.** Reload `/crypto` while `Wallets` is chosen: it is still pressed. `$S browser $RUN eval "() => localStorage.getItem('finance-dash:crypto-view')"` prints `wallets`.
- **Entry from Net worth.** Open `/net-worth`, choose `button "Crypto"` (its name ends in the share, so use `ref` with `button "Crypto`), then `link "Coins ›"`: `/crypto` opens.
- **Proof.** Screenshots of the three views at 390 px (viewport shots; a full-page shot draws the fixed tab bar in the middle), one with a coin open, plus the `/crypto/holdings` read-back.

## Gotchas

- A coin's profit-and-loss line, and a place's `What the trading made`, need month-end rows only an account sync or an exchange export writes. Report them as not verified: no user path creates them in a fresh instance.
- Rows are `DisclosureTriangle`s whose accessible name carries the amounts: never pass an amount to `ref`, and match on the first word only.
- Without `FD_VERIFY_ALLOW_FX=1` the BloFin deposit cannot be priced: its put-in reads unknown, and its details say a price source did not answer and name the deposit.
- The coin icons come from the app's own bundle; nothing is fetched for them.
