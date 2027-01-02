# finance_dash

A local-first, privacy-first net-worth dashboard. This glossary fixes the
vocabulary used across the backend, frontend, and data sources so the same word
always means the same thing.

## Language

### Neon (CSV source, hidden)

Neon is a **Hidden source** (below): these terms describe its stored data.

**Anchor**:
A one-time *starting balance* (amount + date) the user sets for a CSV source.
The current balance is always derived as `Anchor + sum of Transactions on or
after the anchor date`. Conceptually set **once**; it stays editable in Settings
but any change triggers a "this recomputes your whole balance — are you sure?"
confirmation, since it should rarely change after the first save.
_Avoid_: opening balance, seed, baseline.

**Transaction**:
A single dated movement parsed from a Neon CSV row (`date` + signed `amount`).
Transactions are persisted and deduplicated so that re-uploading a file or
uploading overlapping monthly exports never double-counts.
_Avoid_: entry, line, movement.

**Space**:
A higher-interest savings pocket *inside* the same Neon account. It is still the
same money, so its Transactions are **merged into the single Neon balance** — no
separate line. The `Spaces` CSV column only keeps pocket moves out of Spending. The Neon balance =
`Anchor + sum of all Transactions on or after the anchor date`.
_Avoid_: pot, sub-account, separate holding.

### Holdings & net worth

**Holding**:
A single stored valued line (e.g. a Wise currency balance, a Binance wallet, a hand-typed
fund); it counts on the dashboard unless its source is hidden. `value_chf` is signed; negative = liability.

**Asset class**:
What kind of money an account is: cash, crypto, stock, ETF, pension, real estate, loan or other.
An account counts whole under one class: its holdings' class, or the largest part's when they
differ. The dashboard can show one class on its own: its total, curve and accounts. Each
snapshot row stores its account's class; a row from before that counts under the class now.
_Avoid_: category, type (in the UI).

**Liquidity bucket**:
A runtime classification of each Holding into **Disponible** (available),
**Investi** (invested), or **Bloqué** (locked), derived from `asset_class`.
Never persisted.

**Hidden source**:
A source that cannot arrive automatically (Neon, Finpension). Its stored rows are kept, but it is
neither counted nor shown.
_Avoid_: deleted, archived, removed source.

### History

**Recorded snapshot**:
An account's value on a day, written by the app itself whenever something changes (upload,
manual value, sync). Ground truth; never replaced.

**Reconstructed point**:
An account's month-end value rebuilt from stored past activity, for months before the app
recorded that account. Stored flagged `reconstructed`; drawn dashed on the curve.
_Avoid_: estimate, backfilled snapshot.

**Gap**:
A stretch of days an account's value cannot be rebuilt for, because the stored activity cannot
explain it. Listed under the curve; the months it covers leave that account out, and a month
every account misses is a hole in the curve.
_Avoid_: missing data, hole (for the stretch itself).

**Partly unexplained**:
A stretch of months an account's value is rebuilt and counted for, but not wholly explained: part of
it may be missing, worth more than a dollar. Binance's and OKX's: Simple Earn rewards the Binance export or
OKX's bills show (a redemption took out more than went in) but do not date, counted from the redemption. Listed under
the curve and named on each month it covers, so the counted amount does not read as all of it.
_Avoid_: estimate, approximate.

### Crypto

**Coin**:
One crypto asset, whatever place, wallet or ticker it shows under: at Binance an Earn position (`LDSOL`) is SOL and
a renamed ticker (`RNDR`) is its new one (`RENDER`). Lines at two places are one coin only when proven the same coin
(ADR 0022), never by their ticker alone; a staked or forked version (BETH, ETHW) is a coin of its own.

**Cost**:
What the coins held took in CHF, at average cost: money in at its value that day, passed on
through every swap, taken out in proportion by withdrawals and sales. Rewards are free.
A Bitcoin wallet's coins cost what the Binance withdrawals that brought them took out of Binance's cost (fee
included). Bitcoin that reached it any other way, or that Binance sent while it was *Not in history*, has no
cost and is left out of the wallet's profit.
A coin Crypto.com sent to Binance costs what was paid for it there, when both record the same chain transaction.
A SwissBorg coin costs what its stored statement proves: francs at their amount, a trade (a Sell row and the Buy in the
row after it) passing its cost on, francs a sale brings in at their amount, payouts free. A coin deposited there costs
what a Binance withdrawal took out when that withdrawal is proven to be the deposit, and has no known cost otherwise.
Part of a coin can have a known cost and the rest none; the profit is of that part only.
_Avoid_: price paid, basis (in the UI).

**Not in history**:
What a coin holds now that no stored record explains (Binance does not serve its oldest
rewards). A coin mostly not in history has no Cost.
_Avoid_: missing, unknown balance.

**Place**:
A self-custody wallet or an exchange account other than Binance that the owner confirmed as
theirs. Its holding is *held, unmeasured* (known to hold something, no reader yet: never zero),
*empty*, or *negligible* (checked, next to nothing: neither counted nor listed as not connected).
A wallet the owner can no longer open has access *lost*. Not counted in net worth
until a reader measures it: an exchange account is read through its read-only key (Bitget, Bybit, KuCoin, OKX, MEXC and BloFin, each its own
source named by the place's key) or, for CoinEx, Crypto.com and SwissBorg, from the ledger file it exports (its coins stay the
last import's, and every sync prices them), and an open wallet's Bitcoin addresses are read from a public block explorer
(confirmed received less spent), valued in CHF and kept with the time of the reading, which stands
until the next one succeeds. Its confirmed transactions give the wallet's past: the net-worth history
carries it from the month its coins arrived.
On the Crypto page, Binance and any other account counted under crypto (Capital.com, a holding typed by hand) are
places too: what holds a coin, whose coins merge into one line per coin.
_Avoid_: account (it is also a source's holdings), address (a wallet has several).

### Stocks

**Stock**:
One IBKR position, whatever IBKR calls it (share, ETF, ADR): its ticker, how many shares, what
they cost at average cost in CHF, from the trades IBKR reports. Shares no trade explains are
"Not in history", as for a **Coin**.
_Avoid_: holding, position (in the UI).

**Put in**:
The money deposited into the IBKR account less the money taken out, each in CHF at its day's
rate. The account's profit is its worth less what was put in, so a deposit is never profit; on
the account's profit-and-loss line, what was put in stands where a coin's **Cost** stands. Shares
transferred in from elsewhere make it unknown.
An exchange *Place* with stored deposits and withdrawals (BloFin, OKX, Capital.com) has a put in too, worked the same way:
a stablecoin or a US dollar at one USD, any other coin at its Binance month close. A flow no rate reaches makes it unknown,
never zero. A transfer between two of the owner's places (a Binance withdrawal an exchange credited) is money
in for that exchange but not money from outside: a figure for all the places counts it once.
What an exchange's trading made (realised profit and loss, trading fees, funding fees) is explanation shown
beside its profit, never added to it.
On the Trading page, a **Trading account**'s put in is its deposits less withdrawals in the account's own currency, as
its statement gives them, with no rate.
Any other account whose deposits and withdrawals are all stored has a put in worked the same way: KuCoin and CoinEx,
Crypto.com (the francs its purchases took),
Binance from its Transaction History export, a Bitcoin wallet from its confirmed movements.
_Avoid_: invested, contributions.

**Gain** and **Return** (of an account):
The gain is the account's value now less its **Put in**; the return is the gain divided by the put in, over the whole
time held; its **Yearly rate** stands beside it. More taken out than put in gives a gain and no return. An account whose put in is not
known has neither, and says why. The **total return** is over the accounts whose put in is known only, saying how many
and how much of the value they are: a move between two of them is neither put in nor gain.
_Avoid_: yield, performance, ROI.

**Yearly rate** (of an account, or of the total):
The single rate a year at which the dated deposits and withdrawals behind the **Put in** grow to the value now (the
money-weighted rate). It tells how the past went and is no forecast. There is none, and the page says why, where the put in
is not known, where the money was in for less than a year, and where no single rate fits. An account emptied by its last
withdrawal is followed to that day, not to today.
_Avoid_: annual return, annualised performance, expected return, interest.

**Confirmed move**:
A deposit or withdrawal no stored record holds, that the owner confirmed (or the francs a stored one really was), kept in
a file outside the repository. It counts in **Put in** like a stored one, once.
_Avoid_: manual transaction, correction.

**Closed account**:
An account with confirmed moves and no holding: a closed exchange, a wallet coins passed through. Worth nothing; what it
gained or lost is in the total return.

**Assumed** (of an account's return):
What is taken as true and not proven, in the owner's words, shown with the account and named under the total.
_Avoid_: estimate.

**Trading**:
A stored record flagged as trading (`history_records.trading`), so a page can pick trading out from the rest. Every
record of a **Trading account** is.

**Trading account**:
An account kept for trading rather than holding: Capital.com, whose leveraged deals (CFDs) left it with what its
statement's ledger shows. Its realised losses and gains are inside its profit (worth less put in), like any exchange's.
OKX's trading account (its unified account, beside its funding account) is not one: it holds coins like any
exchange's.
_Avoid_: broker (IBKR is one too), CFD account.

**Result** (of trading):
Everything a **Trading account**'s trading made, in its own currency: its ledger's movements other than money put in or
taken out. Put in plus the result is what is left. The Trading page splits it into trades, fees, swaps and funding, and
other items.
_Avoid_: profit (that is worth less put in, in CHF), PnL.

**Deal**:
One position of a **Trading account**, opened and closed in one or more closes (Capital.com's `Trade Id`). It is won when
its summed result is above zero, lost when below, and even at zero, before the overnight swaps charged on it.
_Avoid_: trade (a ledger movement type).

**Statement**:
The files an account's provider lets the owner download when it has no read-only key (Capital.com), or no history
through the key (MEXC's Spot Statement, which counts its past only when it holds no movement; Bitget's account
statement, of which only the report date and the total are typed in, and which counts its past only beside the one
known deposit): loaded by hand,
stored by the provider's own ids, refused whole when its ledger does not hold together.

### Overview

**Passive income**:
What assets paid in a month, as the monthly average over the last twelve full months a source was
read in full (the month its record starts in is left out): Binance rewards (Earn interest, staking, airdrops, at their month's close), Wise interest,
IBKR dividends and interest less withholding tax. Rewards of a coin no price reaches are left out
and said so. It is a floor ("at least") while any asset's income is unknown or a holding is not
read, and unknown, never zero, while no income is read at all.
_Avoid_: yield, earnings.

**Not connected**:
A holding the owner has that no reader covers yet (Interactive Brokers before its key, Frankly
pillar 3a, the UBS fund, a *Place* held unmeasured). Listed by name so totals never look complete
(the badge, the section and the footer all say "not connected");
a hand-typed holding whose name carries the word ends it, and so does a reading of a *Place* (a wallet's balance, an exchange's source holdings).
_Avoid_: missing, empty.

**Asset** (on the Overview):
A shown source whose total is not negative, listed with its value and the income it paid. Not the
same as an *Asset class*.

**Debt**:
A shown source whose total is negative, the only kind of *Liability* the Overview lists. What it costs
each month is not known.
_Avoid_: loan (that is an asset class).

**Income statement** and **Balance sheet** (on the Overview):
The two statements the page is drawn as. The income statement sets passive income per source (Income)
against the *Fixed costs* (Expenses); the balance sheet lists the *Assets* and the *Debts* (Liabilities)
as they stand today.

**Fixed cost**:
A monthly cost the owner typed in (a name and CHF per month), edited on the Overview. Their total is
what passive income is set against, and it is entered, not measured: the page says so. They are the
Overview's Expenses, not Liabilities. While none is stored, the Overview falls back to last month's
*Spending*.
_Avoid_: recurring cost, budget.

### Freshness & spending

**Stale**:
A source whose figure is more than 35 days old (automatic sources: their last good sync; an account read from a file:
its last import, however new its prices). Shown
in orange and listed by `GET /freshness`.

**Spending**:
Money that left a shown bank source for the outside world in a calendar month, plus Cash
withdrawals with no matching bank line. A month no bank feeds has no Spending figure.
_Avoid_: expenses, outflows.

**Cash withdrawal**:
Cash taken out (amount, date, optional note). It is Spending in its month and is
counted once with the matching ATM debit. It never changes net worth.

## Example dialogue

> **Dev:** When the May CSV says `600.00 … Spaces=yes`, does that add to the Neon balance?
> **Expert:** Yes — a *Space* is just a higher-interest pocket of the same
> account. Same money. Merge it straight into the one Neon balance; ignore the
> Spaces column.
> **Dev:** And if you upload June next month?
> **Expert:** Just add it. I set the *Anchor* once back in May; I never want to
> touch it again. The balance should stay correct on its own forever.
