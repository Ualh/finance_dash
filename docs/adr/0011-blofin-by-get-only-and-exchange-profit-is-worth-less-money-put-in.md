# BloFin is read by GET only with its whole history, and an exchange's profit is its worth less the money put in

## Status

accepted

## Context & decision

**The reader.** BloFin was not a place at all, though it holds money. `backend.sources.blofin` reads it with the
key, secret and passphrase in `.env`. Every request is a GET signed with the hex HMAC-SHA256 of
`path + method + timestamp + nonce + body`, written as base64 text, in the headers `ACCESS-KEY`, `ACCESS-SIGN`,
`ACCESS-TIMESTAMP`, `ACCESS-NONCE` and `ACCESS-PASSPHRASE`. The futures account (`/api/v1/account/balance`, each
coin at BloFin's own USD value) and the spot, funding, earn and copy-trading accounts
(`/api/v1/asset/balances?accountType=...`, valued at BloFin's public tickers, `binance.usd_price` rules) are stored
as holdings of the source `blofin`, one line per account and coin. Like the other exchange readers, `_get` is the
only function that sends a request, and it refuses any path outside `READ_ENDPOINTS` before sending; a test sends a
whole sync through the transport adapter and fails on any other method or on a path naming an order, a transfer or a
withdrawal (the history listings `deposit-history` and `withdrawal-history` are reads and are told apart by name).
BloFin's requests go through the IPv4 session of ADR 0008, since an exchange key may be bound to the machine's
address. BloFin answers HTTP 200 with a code for a refused key (401, 152401, 152408, 152409): it is told apart as
`KeyRefused`. BloFin has no balance history, so its past starts at the first reading and the stretch before is a gap
(ADRs 0006 to 0010).

**The history.** BloFin serves its whole life through the same key: deposits, withdrawals, closed positions, fills
(each with its realised profit and fee) and funding fees. `backend.history.blofin` stores them in `history_records`,
keyed by BloFin's own ids, so a second reading never duplicates a row. The four listings are read newest first with
`after` as the cursor (`engine.CursorDataset`); funding fees need `begin` and `end` and are read in 7-day windows
from a week before the first deposit, splitting any window that returns a full page. The docs say funding fees reach
back seven days; in practice they reach the first trade. A failed read never fails the balances.

**Money put in.** A place's profit is its worth less the money put in, as IBKR's is (`backend.stocks`): a deposit is
never profit. `backend.flows` reads each place's stored deposits and withdrawals (BloFin; OKX, whose
`asset/deposit-history` and `asset/withdrawal-history` are read the same way by `backend.history.okx`) and values
each at its day's CHF value: a stablecoin at one USD through the ECB rate, any other coin at its Binance month close,
as Binance's deposits are. A flow no rate reaches makes the put in, and with it the profit, **unknown, never zero**;
the flows without a price are named. When only withdrawals lack a price the profit is at least what the priced flows
give, and the API says so (`profit_at_least_chf`): a token withdrawn from an exchange that no Binance market prices makes that
exchange's put in unknown. A flow whose price source cannot be reached is unknown the same way, and is named apart
(`unanswered`, beside `unpriced`), since a later load can price it; the figures that do not need it still show.

**One franc counted once.** A withdrawal from Binance that an exchange credited is money out at Binance and money in
at the exchange. `flows.link_transfers` pairs them (same coin, amount within the withdrawal fee, within a day) and tags
each side with the other as its counterparty. Per place the transfer is money in like any other, so the exchange's
profit is right. A figure for the places as a whole counts only flows without a counterparty (`flows.external`,
`external_put_in_chf`), so a Binance-to-exchange transfer is in neither Binance's cost (a withdrawal takes its share
of cost out, `backend.coins`) nor twice in a total. Binance's own fiat deposits and card buys stay Binance's.

**The explanation.** What BloFin's trading made, the realised profit and loss of its fills, the fees they paid and the
funding fees, is shown only as explanation beside the profit, with the remainder that none of them explains (coins
still held that moved in price, tokens withdrawn). They are already inside worth less put in, so adding them to the
profit, or to `coin_pnl`, would count each loss twice.

## Considered options

- **Add the realised profit and loss, fees and funding to the profit**: rejected, for the reason above.
- **Count an unpriced token as zero so BloFin's profit shows**: rejected. Zero would overstate what was put in or
  taken out. The floor says what is known.
- **Take the realised profit and loss from closed positions**: rejected. BloFin serves them only from December 2024
  and their profit already includes the position fees; the fills reach the first trade.
- **Read BloFin's history from an export file**: rejected. The read-only key serves all of it.
- **Rebuild past balances of BloFin or OKX from the flows**: out of scope; the balance in the past is still unknown.
