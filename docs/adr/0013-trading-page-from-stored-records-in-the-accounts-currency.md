# The trading page reads only stored records, in the account's own currency, and a deal is all its closes

## Status

accepted

## Context & decision

The owner wanted a page of its own for trading accounts (Capital.com today): what went in against what the trading made,
what it was made of, over time, and by instrument. Every figure the page needs is already stored by the statement
importer (ADR 0012), flagged as trading, so `backend.trading` reads those records and nothing else: no new source, key
or fetch. A trading place is any source with a record flagged as trading; each one is read by a reader named for it,
and one with no reader is listed by name with no figures rather than guessed at.

**In the account's currency.** The page shows amounts in the account's own currency (USD for Capital.com), not CHF.
The statement gives them so, the owner reads them so, and no exchange rate is then needed, so nothing on the page can
be unknown for a missing rate or drift from the statement by the rate. The CHF view of the same account (put in, worth,
profit at each day's rate) stays on the Crypto page.

**The ledger decides the result; the trades history explains it.** The result and its parts come from the funds history,
the ledger the importer refuses to store unless it holds together. Deals and instruments come from the trades history,
which the importer does not check: a deal is all the closes of one `Trade Id` (a deal closed in parts is one deal, so
its win or loss is its summed `Rpl Converted`, in the account's currency), and each instrument also carries the swaps
and dividends listed for it. A row whose amount is not a number is left out and counted, and the page says when the
deals do not add up to the ledger's deal closes, so a trades history that does not cover the ledger shows instead of
skewing the win rate silently.

## Consequences

- Another trading account needs a reader in `backend.trading.READERS`; until then the page names it without figures.
- The page cannot show anything a statement does not hold: the result of a deal still open is not in it.
