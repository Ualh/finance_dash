"""Reconstructed past: each account's month-end value from before the app recorded it.

The app records a snapshot only from the day a source is connected; before that, only raw
activity exists (the history backfill, Neon CSVs). `rebuild` turns that activity into one value
per account and month-end, stored in `nw_snapshots` flagged `reconstructed`, next to and never
over the recorded snapshots. A stretch an account cannot be rebuilt for is stored as a gap.

How each account is rebuilt:

- Neon: the anchor plus the transactions up to the month-end, the rule of the live balance;
  before the anchor, the anchor minus the stored transactions in between. Before the first
  stored statement nothing is known: a gap.
- Binance: walked backward from the earliest stored daily balance snapshot (per asset), undoing
  deposits, withdrawals, card buys and sells, Convert, Auto-Invest, Dual Investment and Spot
  trades, rewards, dust and token swaps, for as long as that holds up; before that, replayed
  forward from the empty account at its first activity, for as long as that holds up. A walk
  stops holding up when an asset would be short by more than a dollar: activity the API no
  longer serves (the oldest rewards, trades on delisted pairs) is missing there.
  Between the two is a gap. A month-end after the snapshot starts from the latest snapshot
  before it. Valued at each asset's monthly close on Binance (its USDT pair), fiat at the ECB
  rate, and USD at the ECB USD/CHF rate (Frankfurter). Rewards Binance no longer serves are not in
  the activity, so walking backward counts them a little early.
  Once Binance's Transaction History export is imported (`backend.history.binance_export`), its rows
  are the activity up to its last day, and the API's records after that day: the export starts from
  the empty account, so the forward replay is preferred while it holds up. Months in which Earn
  rewards the export shows but does not date may be worth more than a dollar are marked partly
  unexplained: counted, and named under the curve.
- Wise: the activity feed is replayed forward from zero, per currency, while it stays possible.
  The feed does not say whether a sent transfer was paid from the balance or straight from a
  bank, so the first activity that would take a balance below zero, or that the feed does not
  describe fully, ends what can be known: from there to the first recorded snapshot is a gap.
- IBKR: the account's value as IBKR reported it on the last day of each month on or before the
  month-end (`backend.history.ibkr`), from the month the account opened. Deposits are in that value
  as they are in any balance; the Stocks page tells them apart from profit.
- Bitget: the coins the app read when its account statement was recorded (`backend.history.bitget`, recorded by
  `python -m backend.bitget_history`, which checks that they fit the statement's total and the first deposit), held in
  the same quantities at every month-end from the day of that deposit until the app first recorded Bitget, valued at
  Bitget's own month-end close of each coin (`BitgetPrices`; in a month Bitget has none, like the Binance coins). The
  coins are worked out, not recorded, and those months are said to be partly unexplained. Before the deposit the balance
  is a gap, said as such. With no statement recorded, Bitget's API serves only 90 days of activity, so before the app
  first recorded it the balance is a gap.
- Bybit: not rebuilt either, and said as a gap before the app first recorded it: Bybit has no history of
  balances to rebuild one from.
- KuCoin: each coin's balance in each account at each month-end, replayed from the empty account through its ledger
  (`backend.history.kucoin`), from the month of its first row, valued at KuCoin's own month-end close of each coin
  (`KucoinPrices`; in a month KuCoin has none, like the Binance coins). Until the ledger is walked and its replay
  found equal to what KuCoin holds (`python -m backend.kucoin_history`), its balance before the app first recorded it
  is a gap, said as such.
- OKX: each coin's balance in its funding and trading accounts and in its isolated margin positions at each
  month-end, as its bills give it (`backend.history.okx`), plus what is in Simple Earn and staking, from the month of
  its first bill, valued at OKX's own month-end index of each coin in USD (`OkxPrices`; in a month OKX has none, like
  the Binance coins). Months in which Earn rewards the bills show but do not date may be worth more than a dollar are
  marked partly unexplained. Until every bill is stored (`python -m backend.okx_history`), its balance before the app
  first recorded it is a gap, said as such.
- MEXC: the coins the app reads, held in the same quantities at every month-end from the first day of its Spot
  Statement (`backend.history.mexc`, imported by `python -m backend.mexc_history`: a statement with no movement proves
  nothing changed) until the app first recorded it, valued at MEXC's own month-end close of each coin (`MexcPrices`; in
  a month MEXC has none, like the Binance coins). Before the statement's first day, and from its last day until the app
  first recorded MEXC, the balance is a gap, said as such. With no statement it is a gap before the app first
  recorded it.
- BloFin: not rebuilt. BloFin gives no balance history, so before the app first recorded it the balance is a
  gap, said as such.
- CoinEx: each coin's balance at each month-end as its balance history export gives it (`backend.history.coinex`),
  from the month of its first row, valued like the Binance coins, and a coin Binance has no close for at CoinGecko's
  month end when an id was proven for it (`GeckoPrices`; its free history reaches back about a year). A coin no
  month close prices counts as zero there. When the export starts with coins already held, the balance before its first row is a gap.
- SwissBorg: each coin's balance at each month-end as its account statement adds it up (`backend.history.swissborg`),
  from the month of its first row, valued like the Binance coins, and a coin Binance has no close for at CoinGecko's
  month end when an id was proven for it (`GeckoPrices`; its free history reaches back about a year, so earlier months
  leave that coin out). A statement is only stored when it starts from the
  account's first day, so there is no gap before it.
- Bitcoin wallets: the sum of the confirmed movements the chain recorded for them up to each month-end
  (`backend.history.bitcoin`), from the month their first coins arrived, valued at Binance's monthly
  BTCUSDT close and the ECB's USD rate like the Binance coins.
- Capital.com: the balance its own ledger (the funds history of its statement, `backend.history.capital_com`) gives
  after the last movement on or before each month-end, from the month of the first, at the ECB rate of the
  account's currency. A deal still open at a month-end is not in it: the ledger holds what was realised.

Coins and currencies no market quotes are left out of the value and named in the output.
"""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from typing import Callable, Iterable, Optional, Protocol

import requests

from backend.assets import RENAMED, USD_STABLECOINS, binance_asset
from backend.database import LIQUIDITY_BUCKET, PARTLY_UNEXPLAINED, UNKNOWN, SQLiteRepository
from backend.fx.service import FrankfurterClient
from backend.history import binance_export
from backend.history import bitcoin as bitcoin_history
from backend.history import bitget as bitget_history
from backend.history import capital_com as capital_com_history
from backend.history import coinex as coinex_history
from backend.history import crypto_com as crypto_com_history
from backend.history import ibkr as ibkr_history
from backend.history import kucoin as kucoin_history
from backend.history import mexc as mexc_history
from backend.history import okx as okx_history
from backend.history import swissborg as swissborg_history
from backend.history.balances import Entry, held_before_export, held_on
from backend.history.earn import STABLECOINS, UndatedReward
from backend.history.engine import date_to_ms, ms_to_iso
from backend.months import last_day_of_month, month_end, month_ends
from backend.sources import binance as binance_api
from backend.sources import coingecko

logger = logging.getLogger(__name__)

ASSET_CLASS = {"neon": "cash", "wise": "cash", "binance": "crypto", "bitget": "crypto", "bybit": "crypto",
               "kucoin": "crypto", "okx": "crypto", "mexc": "crypto", "blofin": "crypto", "ibkr": "stock", bitcoin_history.SOURCE: "crypto",
               capital_com_history.SOURCE: "crypto", coinex_history.SOURCE: "crypto",
               crypto_com_history.SOURCE: "crypto",
               swissborg_history.SOURCE: "crypto"}
# Quantities this small are rounding left over by the provider, not something held.
DUST = 1e-9
# A balance this far below zero cannot have happened: the activity is incomplete.
OVERDRAWN = -0.005
# Binance: an asset short by more than this (in USD) means activity is missing; less is rounding and fees.
UNEXPLAINED_USD = 1.0

# Quote assets of Binance spot pairs, longest first so "FDUSD" wins over "USD".
TRADE_QUOTES = tuple(sorted({
    "USDT", "BUSD", "FDUSD", "USDC", "TUSD", "DAI", "USD", "BTC", "ETH", "BNB", "TRX", "XRP", "DOGE", "DOT",
    "EUR", "GBP", "TRY", "BRL", "AUD", "JPY", "RUB", "UAH", "ZAR", "NGN", "PLN", "RON", "ARS", "MXN", "COP",
    "CZK", "BIDR", "IDRT",
}, key=len, reverse=True))

# Binance pays a Dual Investment out as a dividend too; the settled position already counts it.
DUAL_INVESTMENT_PAYOUT = "Dual Investment"
TOKEN_SWAP = re.compile(r"^Token swap distribution(?: for (\w+))?$")

WISE_SPENDING = frozenset({"CARD_PAYMENT", "CARD_ORDER", "CASH_WITHDRAWAL", "CARD_CHECK"})
WISE_TRANSFERS = frozenset({"TRANSFER", "BALANCE_DEPOSIT"})
WISE_AMOUNT = re.compile(r"^([+-]?)\s*(\d[\d,]*(?:\.\d+)?)\s+([A-Z]{3})$")

NEON_GAP = "No Neon statement this far back, so its balance is unknown."
WISE_GAP = ("Wise's activity feed does not say which transfers were paid from the balance, so the "
            "balance cannot be followed from here until the first sync.")
BITGET_GAP = ("Bitget serves only the last 90 days of its activity, so its balance before the app first read it "
              "is unknown.")
BITGET_BEFORE_DEPOSIT = "Bitget's first known deposit was on {day}, so its balance before that day is unknown."
BITGET_WORKED_OUT = ("Bitget's balance from {day} is worked out, not recorded: it counts the coins held when its "
                     "statement of {report} was recorded, which fit that statement and its first deposit, but no "
                     "record shows the days between.")
BYBIT_GAP = ("Bybit offers no past balances, so its balance before the app first read "
             "it is unknown.")
KUCOIN_GAP = ("KuCoin's ledger is not loaded (python -m backend.kucoin_history), so its balance before the app first "
              "read it is unknown.")
KUCOIN_AFTER_LEDGER = ("KuCoin's ledger was loaded up to the day before this, so its balance from here until the app "
                       "first read it is unknown.")
OKX_GAP = ("OKX's bills are not loaded (python -m backend.okx_history), so its balance before the app first read it "
           "is unknown.")
OKX_HELD_BEFORE = ("OKX's bills start with coins already held, so its balance before its first bill is unknown.")
OKX_AFTER_BILLS = ("OKX's bills were loaded up to the day before this, so its balance from here until the app first "
                   "read it is unknown.")
OKX_UNDATED = ("OKX's bills show up to CHF {amount:,.0f} of Earn rewards paid inside Earn, with no bill of their own. "
               "They count from the day they were taken out, so these months may be worth up to that much more.")
MEXC_GAP = ("MEXC's API gives no balance history, so its balance before the app first read "
            "it is unknown.")
MEXC_BEFORE_STATEMENT = ("MEXC's Spot Statement starts on {day}, so its balance before that day is unknown.")
MEXC_AFTER_STATEMENT = ("MEXC's Spot Statement ends on {day}, so its balance from the next day until the app first "
                        "read it is unknown.")
BLOFIN_GAP = ("BloFin's API gives no balance history, so its balance before the app first read "
              "it is unknown.")
COINEX_GAP = ("The CoinEx export starts with coins already held, so its balance before its first row is "
              "unknown.")
BINANCE_GAP = ("The stored Binance activity cannot account for the balance here: some activity is missing "
               "(Binance no longer serves its oldest rewards, nor trades on delisted pairs).")
BINANCE_UNDATED = ("Binance's export shows up to CHF {amount:,.0f} of Simple Earn rewards paid inside Earn, with no "
                   "row of their own. They count from the day they were taken out, so these months may be worth up to "
                   "that much more.")


class PriceBook(Protocol):
    def usd_price(self, asset: str, day: date) -> Optional[float]:
        """The asset's USD price at the close of `day`'s month, or None when no market quotes it."""

    def chf_rate(self, currency: str, day: date) -> Optional[float]:
        """CHF per unit of `currency` on `day` (the last rate published by then), or None if unknown."""


class PriceUnavailable(Exception):
    """A rate the reconstruction cannot do without could not be found; nothing is replaced."""


@dataclass(frozen=True)
class Gap:
    source: str
    start: Optional[str]  # first day it covers; None: since the beginning
    end: Optional[str]    # last day it covers; None: still on
    reason: str
    kind: str = UNKNOWN  # UNKNOWN: left out of those days; PARTLY_UNEXPLAINED: counted, not wholly explained


@dataclass
class Reconstruction:
    source: str
    values: dict[str, float] = field(default_factory=dict)  # month-end day -> CHF
    gaps: list[Gap] = field(default_factory=list)
    unpriced: dict[str, int] = field(default_factory=lambda: defaultdict(int))  # asset -> months left out

    def add_gap(self, start: Optional[str], end: Optional[str], reason: str, kind: str = UNKNOWN) -> None:
        """Record a gap, unless it ends before it starts (it fell after the first recorded snapshot)."""
        if start is None or end is None or start <= end:
            self.gaps.append(Gap(self.source, start, end, reason, kind))

    def value(self, day: date, amounts: dict[str, float], price: Callable[[str], Optional[float]]) -> None:
        """Store `day`'s CHF value of `amounts` (asset -> quantity), given each asset's CHF price.

        An asset without a price is left out and counted in `unpriced`.
        """
        total = 0.0
        for asset, qty in amounts.items():
            if abs(qty) < DUST:
                continue
            rate = price(asset)
            if rate is None:
                self.unpriced[asset] += 1
                continue
            total += qty * rate
        self.values[day.isoformat()] = round(total, 2)

    def line(self) -> str:
        if self.values:
            days = sorted(self.values)
            text = f"{self.source}: {len(days)} months reconstructed, {days[0]} to {days[-1]}"
        else:
            text = f"{self.source}: nothing reconstructed"
        for gap in self.gaps:
            named = "partly unexplained" if gap.kind == PARTLY_UNEXPLAINED else "gap"
            text += f"; {named} {gap.start or 'start'} to {gap.end or 'now'}"
        if self.unpriced:
            listed = ", ".join(f"{a} ({n} month{'' if n == 1 else 's'})" for a, n in sorted(self.unpriced.items()))
            text += f"; no market price, left out: {listed}"
        return text


def _day(value: str) -> date:
    return date.fromisoformat(value[:10])


@dataclass(frozen=True)
class Horizon:
    """How far a source is rebuilt: months that have ended, before its first recorded snapshot."""

    first_recorded: Optional[str]
    today: date

    @property
    def stop(self) -> date:
        month_start = self.today.replace(day=1)
        return min(_day(self.first_recorded), month_start) if self.first_recorded else month_start

    @property
    def last_unknown_day(self) -> Optional[str]:
        """Where a gap that runs on until the app recorded the source ends; None: it never did."""
        return (_day(self.first_recorded) - timedelta(days=1)).isoformat() if self.first_recorded else None

    def clip(self, end: str) -> str:
        """A gap's last day, kept before the first recorded snapshot: from there the source is known."""
        return min(end, self.last_unknown_day) if self.last_unknown_day else end


# --- Neon -----------------------------------------------------------------------------------

def neon_reconstruction(transactions: list[dict], anchor_date: Optional[str], anchor_amount: Optional[float],
                        horizon: Horizon) -> Reconstruction:
    """Forward from the anchor like the live balance, and back from it through earlier statements."""
    result = Reconstruction("neon")
    if anchor_date is not None and anchor_amount is not None:
        known_from = min([anchor_date, *(t["date"] for t in transactions[:1])])

        def balance(day: str) -> float:
            since_anchor = sum(t["amount"] for t in transactions if anchor_date <= t["date"] <= day)
            after_day = sum(t["amount"] for t in transactions if day < t["date"] < anchor_date)
            return anchor_amount + since_anchor - after_day

        result.add_gap(None, horizon.clip((_day(known_from) - timedelta(days=1)).isoformat()), NEON_GAP)
    elif transactions:
        known_from = transactions[0]["date"]

        def balance(day: str) -> float:
            return sum(t["amount"] for t in transactions if t["date"] <= day)
    else:
        return result
    for day in month_ends(_day(known_from), horizon.stop):
        result.values[day.isoformat()] = round(balance(day.isoformat()), 2)
    return result


# --- Binance --------------------------------------------------------------------------------

def split_symbol(symbol: str) -> Optional[tuple[str, str]]:
    for quote in TRADE_QUOTES:
        if symbol.endswith(quote) and len(symbol) > len(quote):
            return symbol[: -len(quote)], quote
    return None


def _num(row: dict, key: str) -> float:
    return float(row.get(key) or 0)


def _paid_from_balance(row: dict) -> bool:
    return "balance" in str(row.get("paymentMethod") or "").lower()


def _crypto_deposit(row: dict) -> Optional[dict[str, float]]:
    return {row["coin"]: _num(row, "amount")} if row.get("status") in (1, 6) else None


def _crypto_withdrawal(row: dict) -> Optional[dict[str, float]]:
    # 1 cancelled, 3 rejected, 5 failed; anything else has left the balance, fee included.
    if row.get("status") in (1, 3, 5):
        return None
    return {row["coin"]: -(_num(row, "amount") + _num(row, "transactionFee"))}


def _fiat_deposit(row: dict) -> Optional[dict[str, float]]:
    if row.get("status") != "Successful":
        return None
    return {row["fiatCurrency"]: _num(row, "amount") - _num(row, "totalFee")}


def _fiat_withdrawal(row: dict) -> Optional[dict[str, float]]:
    return {row["fiatCurrency"]: -_num(row, "amount")} if row.get("status") == "Successful" else None


def _card_buy(row: dict) -> Optional[dict[str, float]]:
    """A buy with fiat: from a card the fiat never was in the account; from the cash balance it leaves it."""
    if row.get("status") != "Completed":
        return None
    deltas = {row["cryptoCurrency"]: _num(row, "obtainAmount")}
    if _paid_from_balance(row):
        deltas[row["fiatCurrency"]] = -_num(row, "sourceAmount")
    return deltas


def _card_sell(row: dict) -> Optional[dict[str, float]]:
    if row.get("status") != "Completed":
        return None
    deltas = {row["cryptoCurrency"]: -_num(row, "sourceAmount")}
    if _paid_from_balance(row):
        deltas[row["fiatCurrency"]] = _num(row, "obtainAmount")
    return deltas


def _convert(row: dict) -> Optional[dict[str, float]]:
    if row.get("orderStatus") != "SUCCESS":
        return None
    return {row["fromAsset"]: -_num(row, "fromAmount"), row["toAsset"]: _num(row, "toAmount")}


def _dividend(row: dict) -> Optional[dict[str, float]]:
    """A coin Binance credited without a trade: Earn interest, a staking reward, an airdrop.

    A Dual Investment payout is left out: the settled position (`_dual_investment`) has it.
    A token swap is undone separately, in `binance_events`, since it also takes the old coin.
    """
    if row.get("enInfo") == DUAL_INVESTMENT_PAYOUT:
        return None
    sign = -1 if row.get("direction") == -1 else 1
    return {row["asset"]: sign * _num(row, "amount")}


def _auto_invest(row: dict) -> Optional[dict[str, float]]:
    """A recurring buy: the source coin (fee included) for the target coin."""
    if row.get("transactionStatus") != "SUCCESS":
        return None
    return {row["sourceAsset"]: -_num(row, "sourceAssetAmount"), row["targetAsset"]: _num(row, "targetAssetAmount")}


def _dual_investment(row: dict) -> Optional[dict[str, float]]:
    """A settled Dual Investment: the coin put in, paid back in it or in the other coin."""
    if row.get("purchaseStatus") != "SETTLED":
        return None
    deltas: dict[str, float] = defaultdict(float)
    deltas[row["investCoin"]] -= _num(row, "subscriptionAmount")
    deltas[row["settleAsset"]] += _num(row, "settleAmount")
    return dict(deltas)


def _dust(row: dict) -> Optional[dict[str, float]]:
    """Small balances swapped for BNB: each coin leaves, the BNB left after the charge comes in."""
    deltas: dict[str, float] = defaultdict(float)
    for detail in row.get("userAssetDribbletDetails") or []:
        deltas[detail["fromAsset"]] -= _num(detail, "amount")
        deltas["BNB"] += _num(detail, "transferedAmount")
    return dict(deltas) or None


def _trade(row: dict) -> Optional[dict[str, float]]:
    pair = split_symbol(row["symbol"])
    if pair is None:
        return None
    base, quote = pair
    sign = 1 if row.get("isBuyer") else -1
    deltas = {base: sign * _num(row, "qty"), quote: -sign * _num(row, "quoteQty")}
    fee_asset = row.get("commissionAsset")
    if fee_asset:
        deltas[fee_asset] = deltas.get(fee_asset, 0.0) - _num(row, "commission")
    return deltas


# How a stored record of each dataset moved the account's quantities; None when it did not happen.
BINANCE_FLOWS: dict[str, Callable[[dict], Optional[dict[str, float]]]] = {
    "deposits": _crypto_deposit,
    "withdrawals": _crypto_withdrawal,
    "fiat_deposits": _fiat_deposit,
    "fiat_withdrawals": _fiat_withdrawal,
    "fiat_buys": _card_buy,
    "fiat_sells": _card_sell,
    "converts": _convert,
    "dividends": _dividend,
    "dust": _dust,
    "auto_invest": _auto_invest,
    "dual_investments": _dual_investment,
    "trades": _trade,
}


# A day and asset -> amount: the quantities held at its end (a snapshot), or how a flow changed them.
OnDay = tuple[str, dict[str, float]]


def _merge(into: dict[str, float], deltas: dict[str, float], sign: int = 1) -> None:
    for raw, qty in deltas.items():
        into[binance_asset(raw)] += sign * qty


def swapped_coin(row: dict) -> Optional[str]:
    """The coin a token swap distribution replaced; the new coin itself for a rename; None if not a swap."""
    match = TOKEN_SWAP.match(str(row.get("enInfo") or ""))
    if match is None:
        return None
    if match.group(1):
        return binance_asset(match.group(1))
    return binance_asset(row["asset"])  # "Token swap distribution" alone: RNDR became RENDER


@dataclass(frozen=True)
class Flow:
    """One stored Binance record that moved the account: when, from which dataset, and by how much."""

    at: str  # ISO timestamp
    dataset: str
    row: dict
    deltas: dict[str, float]  # raw asset -> quantity change
    swap: bool = False  # a token swap: the old coin for the new one


def binance_flows(records: dict[str, list[dict]]) -> list[Flow]:
    """Every stored flow, oldest first.

    A token swap distribution credits the new coin but no record takes the old one: the old
    coin's whole balance (replayed from the start) leaves at that moment. When the old coin is
    a former ticker of the new one, it is counted as the new coin already, so nothing moves.
    """
    timed = []
    for dataset, change in BINANCE_FLOWS.items():
        for rec in records.get(dataset, []):
            if not rec.get("occurred_at"):
                continue
            row = json.loads(rec["payload"])
            swap = swapped_coin(row) if dataset == "dividends" else None
            deltas = None if swap is not None else change(row)
            if deltas or swap is not None:
                timed.append((rec["occurred_at"], dataset, row, deltas, swap))
    timed.sort(key=lambda e: e[0])

    held: dict[str, float] = defaultdict(float)
    flows: list[Flow] = []
    for at, dataset, row, deltas, swap in timed:
        if swap is not None:
            new = binance_asset(row["asset"])
            if swap == new:
                continue
            deltas = {new: _num(row, "amount"), swap: -max(held[swap], 0.0)}
        _merge(held, deltas)
        flows.append(Flow(at, dataset, row, deltas, swap is not None))
    return flows


def binance_events(records: dict[str, list[dict]], export: Optional[binance_export.Ledger] = None) -> list[OnDay]:
    """Every stored flow as (day, asset -> quantity change), oldest first.

    With an export, its rows up to its last day, then the API's records of the days after it.
    """
    flows = [(flow.at[:10], flow.deltas) for flow in binance_flows(records)]
    if export is None or export.last_day is None:
        return flows
    return [(at[:10], deltas) for at, deltas in export.changes] + [f for f in flows if f[0] > export.last_day]


def binance_snapshots(records: list[dict]) -> list[OnDay]:
    """Stored daily balance snapshots as (day, asset -> quantity), oldest first."""
    snapshots = []
    for rec in records:
        quantities: dict[str, float] = defaultdict(float)
        for bal in (json.loads(rec["payload"]).get("data") or {}).get("balances") or []:
            quantities[binance_asset(bal["asset"])] += _num(bal, "free") + _num(bal, "locked")
        snapshots.append((rec["occurred_at"][:10], dict(quantities)))
    return sorted(snapshots, key=lambda s: s[0])


def quantities_on(day: str, snapshots: list[OnDay], events: list[OnDay]) -> dict[str, float]:
    """Quantities at the end of `day`: from the latest snapshot by then, else back from the earliest one."""
    earlier = [s for s in snapshots if s[0] <= day]
    base_day, base = earlier[-1] if earlier else snapshots[0]
    quantities: dict[str, float] = defaultdict(float, base)
    for when, deltas in events:
        if base_day < when <= day:
            _merge(quantities, deltas)
        elif day < when <= base_day:
            _merge(quantities, deltas, sign=-1)
    return quantities


def replayed(day: str, events: list[OnDay]) -> dict[str, float]:
    """Quantities at the end of `day`, replaying every flow from an empty account."""
    quantities: dict[str, float] = defaultdict(float)
    for when, deltas in events:
        if when <= day:
            _merge(quantities, deltas)
    return quantities


def _by_day(events: list[OnDay]) -> list[tuple[str, list[dict[str, float]]]]:
    return [(day, [deltas for _, deltas in group]) for day, group in groupby(events, key=lambda e: e[0])]


def _short(quantities: dict[str, float], prices: PriceBook, day: str) -> bool:
    """True when the quantities cannot have been real: an asset is short by more than UNEXPLAINED_USD.

    Stablecoins and USD count as one, since Binance swapped them for each other without a record
    (a USD deposit spent as BUSD, BUSD turned into FDUSD).
    """
    pooled: dict[str, float] = defaultdict(float)
    for asset, qty in quantities.items():
        pooled["USD" if asset in USD_STABLECOINS else asset] += qty
    closing = last_day_of_month(_day(day))
    for asset, qty in pooled.items():
        if qty < 0:
            price = prices.usd_price(asset, closing)
            if price is not None and qty * price < -UNEXPLAINED_USD:
                return True
    return False


def forward_limit(events: list[OnDay], prices: PriceBook) -> Optional[str]:
    """The first day on which replaying from an empty account leaves an asset short, or None."""
    quantities: dict[str, float] = defaultdict(float)
    for day, changes in _by_day(events):
        for deltas in changes:
            _merge(quantities, deltas)
        if _short(quantities, prices, day):
            return day
    return None


def backward_limit(snapshot: OnDay, events: list[OnDay], prices: PriceBook) -> Optional[str]:
    """The earliest day walking back from `snapshot` holds up to; the day before it an asset would be short."""
    base_day, base = snapshot
    quantities: dict[str, float] = defaultdict(float, base)
    for day, changes in reversed(_by_day([e for e in events if e[0] <= base_day])):
        for deltas in changes:
            _merge(quantities, deltas, sign=-1)
        if _short(quantities, prices, (_day(day) - timedelta(days=1)).isoformat()):
            return day
    return None


def undated_usd(undated: list[UndatedReward], day: date, prices: PriceBook) -> float:
    """What the Earn rewards that may have been earned by `day` but count only later are worth then, in USD."""
    key, total = day.isoformat(), 0.0
    for reward in undated:
        if reward.opened[:10] <= key < reward.redeemed[:10]:
            price = 1.0 if reward.coin == STABLECOINS else prices.usd_price(reward.coin, day)
            total += reward.amount * (price or 0.0)
    return total


def _stretches(days: list[str], marked: dict[str, float]) -> list[tuple[str, str, float]]:
    """Runs of consecutive marked days, as (first, last, largest amount)."""
    runs: list[tuple[str, str, float]] = []
    for marked_run, group in groupby(days, key=lambda d: d in marked):
        run = list(group)
        if marked_run:
            runs.append((run[0], run[-1], max(marked[d] for d in run)))
    return runs


def binance_reconstruction(records: dict[str, list[dict]], prices: PriceBook, horizon: Horizon,
                           export: Optional[binance_export.Ledger] = None) -> Reconstruction:
    """Back from the earliest snapshot while that holds up, forward from zero before it, a gap between.

    With an export, forward from zero first, wherever it holds up before the earliest snapshot.
    """
    result = Reconstruction("binance")
    events = binance_events(records, export)
    snapshots = binance_snapshots(records.get("spot_snapshots", []))
    starts = [e[0] for e in events[:1]] + [s[0] for s in snapshots[:1]]
    if not starts:
        return result
    forward_until = forward_limit(events, prices)
    backward_from = backward_limit(snapshots[0], events, prices) if snapshots else None

    days: list[str] = []
    undated: dict[str, float] = {}
    for day in month_ends(_day(min(starts)), horizon.stop):
        key = day.isoformat()
        forward = forward_until is None or key < forward_until
        backward = bool(snapshots) and (backward_from is None or key >= backward_from)
        from_export = export is not None and forward and not (snapshots and key >= snapshots[0][0])
        if from_export:
            quantities = replayed(key, events)
        elif backward:
            quantities = quantities_on(key, snapshots, events)
        elif forward:
            quantities = replayed(key, events)
        else:
            continue
        usd_chf = prices.chf_rate("USD", day)
        if usd_chf is None:
            raise PriceUnavailable(f"no USD/CHF rate for {day}")
        result.value(day, quantities, lambda asset: _in_chf(prices.usd_price(asset, day), usd_chf))
        days.append(key)
        unexplained = undated_usd(export.undated, day, prices) if from_export else 0.0
        if unexplained > UNEXPLAINED_USD:
            undated[key] = unexplained * usd_chf

    for start, end, amount in _stretches(days, undated):
        result.add_gap(start, end, BINANCE_UNDATED.format(amount=amount), PARTLY_UNEXPLAINED)
    if forward_until is not None:
        if not snapshots:
            result.add_gap(forward_until, horizon.last_unknown_day, BINANCE_GAP)
        elif backward_from is not None and forward_until < backward_from:
            gap_end = horizon.clip((_day(backward_from) - timedelta(days=1)).isoformat())
            result.add_gap(forward_until, gap_end, BINANCE_GAP)
    return result


def _in_chf(usd: Optional[float], usd_chf: float) -> Optional[float]:
    return None if usd is None else usd * usd_chf


# --- Wise -----------------------------------------------------------------------------------

def wise_amount(text: Optional[str]) -> Optional[tuple[float, str]]:
    """A feed amount ("<positive>+ 1,000 CHF</positive>", "9,038 MXN") as a signed number and currency."""
    plain = re.sub(r"<[^>]+>", "", text or "").strip()
    match = WISE_AMOUNT.match(plain)
    if not match:
        return None
    sign, number, currency = match.groups()
    value = float(number.replace(",", ""))
    inflow = sign == "+" or "<positive>" in (text or "")
    return (value if inflow else -value), currency


def _wise_change(row: dict) -> Optional[tuple[float, str]]:
    """How a completed activity moved one balance; None when the feed does not say."""
    if row.get("type") not in WISE_SPENDING | WISE_TRANSFERS:
        return None
    primary = wise_amount(row.get("primaryAmount"))
    if primary is None or primary[0] >= 0:
        return primary
    if not row.get("secondaryAmount"):
        return primary
    # Paid in another currency: the secondary amount is what left the balance.
    secondary = wise_amount(row["secondaryAmount"])
    return (-abs(secondary[0]), secondary[1]) if secondary else None


def wise_reconstruction(records: list[dict], prices: PriceBook, horizon: Horizon) -> Reconstruction:
    result = Reconstruction("wise")
    activities = sorted((r for r in records if r.get("occurred_at")), key=lambda r: r["occurred_at"])
    if not activities:
        return result

    balances: dict[str, float] = defaultdict(float)
    timeline: list[tuple[str, dict[str, float]]] = []
    unknown_from: Optional[str] = None
    completed = [(r["occurred_at"][:10], json.loads(r["payload"])) for r in activities]
    # A day is settled as a whole: the feed may list a payment just before the top-up that paid for it.
    for day, group in groupby((a for a in completed if a[1].get("status") == "COMPLETED"), key=lambda a: a[0]):
        changes = [_wise_change(row) for _, row in group]
        if None in changes:
            unknown_from = day
            break
        for amount, currency in changes:
            balances[currency] += amount
        if any(v < OVERDRAWN for v in balances.values()):
            unknown_from = day
            break
        timeline.append((day, dict(balances)))

    stop = horizon.stop
    if unknown_from is not None:
        stop = min(stop, _day(unknown_from))
        result.add_gap(unknown_from, horizon.last_unknown_day, WISE_GAP)
    for day in month_ends(_day(activities[0]["occurred_at"]), stop):
        key = day.isoformat()
        held = next((b for when, b in reversed(timeline) if when <= key), {})
        result.value(day, held, lambda currency: prices.chf_rate(currency, day))
    return result


# --- IBKR -----------------------------------------------------------------------------------

def ibkr_reconstruction(nav: list[ibkr_history.NavDay], prices: PriceBook, horizon: Horizon) -> Reconstruction:
    """Each month-end's value: the last value IBKR reported by then, in CHF at that day's rate."""
    result = Reconstruction("ibkr")
    if not nav:
        return result
    for day in month_ends(_day(nav[0].day), horizon.stop):
        last = ibkr_history.value_on(nav, day.isoformat())
        result.value(day, {last.currency: last.value}, lambda currency: prices.chf_rate(currency, day))
    return result


# --- Bitget ---------------------------------------------------------------------------------

def unrebuildable_reconstruction(source: str, gap: str, read: bool, horizon: Horizon) -> Reconstruction:
    """Nothing before the first recorded snapshot of an account that was read, for an exchange whose API
    keeps too little to rebuild a balance from."""
    result = Reconstruction(source)
    if read:
        result.add_gap(None, horizon.last_unknown_day, gap)
    return result


def long_date(day: str) -> str:
    moment = _day(day)
    return f"{moment.day} {moment:%B %Y}"


def bitget_reconstruction(statement: Optional[bitget_history.Statement], read: bool, prices: PriceBook,
                          horizon: Horizon) -> Reconstruction:
    """Each month-end's coins as the statement was recorded with them, from the day of the deposit they were bought
    with, said to be worked out; a gap when no statement is recorded."""
    if statement is None:
        return unrebuildable_reconstruction(bitget_history.SOURCE, BITGET_GAP, read, horizon)
    result = Reconstruction(bitget_history.SOURCE)
    first_day = _day(statement.start)
    result.add_gap(None, horizon.clip((first_day - timedelta(days=1)).isoformat()),
                   BITGET_BEFORE_DEPOSIT.format(day=long_date(statement.start)))
    result.add_gap(statement.start, horizon.last_unknown_day,
                   BITGET_WORKED_OUT.format(day=long_date(statement.start), report=long_date(statement.report_date)),
                   PARTLY_UNEXPLAINED)
    coins = {coin: float(quantity) for coin, quantity in statement.coins.items()}
    for day in month_ends(first_day, horizon.stop):
        _value_coins(result, coins, day, prices)
    return result


def bybit_reconstruction(read: bool, horizon: Horizon) -> Reconstruction:
    return unrebuildable_reconstruction("bybit", BYBIT_GAP, read, horizon)


def blofin_reconstruction(read: bool, horizon: Horizon) -> Reconstruction:
    return unrebuildable_reconstruction("blofin", BLOFIN_GAP, read, horizon)


# --- MEXC -----------------------------------------------------------------------------------

def mexc_reconstruction(statement: Optional[mexc_history.Statement], read: bool, prices: PriceBook,
                        horizon: Horizon) -> Reconstruction:
    """Each month-end's coins as the statement says they were held, over its period; a gap when none is loaded."""
    if statement is None:
        return unrebuildable_reconstruction(mexc_history.SOURCE, MEXC_GAP, read, horizon)
    result = Reconstruction(mexc_history.SOURCE)
    first_day, last_day = _day(statement.start), _day(statement.end)
    result.add_gap(None, horizon.clip((first_day - timedelta(days=1)).isoformat()),
                   MEXC_BEFORE_STATEMENT.format(day=long_date(statement.start)))
    stop = horizon.stop
    if last_day < stop:
        stop = last_day + timedelta(days=1)
        result.add_gap(stop.isoformat(), horizon.last_unknown_day, MEXC_AFTER_STATEMENT.format(day=long_date(statement.end)))
    coins = {coin: float(quantity) for coin, quantity in statement.coins.items()}
    for day in month_ends(first_day, stop):
        _value_coins(result, coins, day, prices)
    return result


# --- CoinEx ---------------------------------------------------------------------------------

def _exported_reconstruction(source: str, entries: list[Entry], prices: PriceBook, horizon: Horizon,
                             held_before: Optional[str] = None) -> Reconstruction:
    """Each month-end's coins as an exported ledger gives them, from the month of its first row; `held_before` is
    what the gap before that row says when the ledger may start with coins already held."""
    result = Reconstruction(source)
    if not entries:
        return result
    first_day = _day(entries[0].day)
    if held_before and held_before_export(entries):
        result.add_gap(None, horizon.clip((first_day - timedelta(days=1)).isoformat()), held_before)
    for day in month_ends(first_day, horizon.stop):
        _value_held(result, entries, day, prices)
    return result


def coinex_reconstruction(entries: list[Entry], prices: PriceBook, horizon: Horizon) -> Reconstruction:
    """Each month-end's coins as the export gives them, from the month of its first row."""
    return _exported_reconstruction(coinex_history.SOURCE, entries, prices, horizon, COINEX_GAP)


# --- Crypto.com -----------------------------------------------------------------------------

def crypto_com_reconstruction(entries: list[Entry], prices: PriceBook, horizon: Horizon) -> Reconstruction:
    """Each month-end's coins as the app export adds them up, from the month of its first row."""
    return _exported_reconstruction(crypto_com_history.SOURCE, entries, prices, horizon)


# --- SwissBorg ------------------------------------------------------------------------------

def swissborg_reconstruction(entries: list[Entry], prices: PriceBook, horizon: Horizon) -> Reconstruction:
    """Each month-end's coins as the account statement adds them up, from the month of its first row."""
    return _exported_reconstruction(swissborg_history.SOURCE, entries, prices, horizon)


def _value_coins(result: Reconstruction, coins: dict[str, float], day: date, prices: PriceBook) -> float:
    """Store `day`'s value of `coins` (coin -> quantity); returns the day's USD/CHF rate."""
    usd_chf = prices.chf_rate("USD", day)
    if usd_chf is None:
        raise PriceUnavailable(f"no USD/CHF rate for {day}")
    result.value(day, coins, lambda asset: _in_chf(prices.usd_price(asset, day), usd_chf))
    return usd_chf


def _value_held(result: Reconstruction, entries: list[Entry], day: date, prices: PriceBook) -> float:
    """Store `day`'s value of every coin the ledger held then, across its accounts; returns the day's USD/CHF rate."""
    coins: dict[str, float] = defaultdict(float)
    for (_, coin), quantity in held_on(entries, day.isoformat()).items():
        coins[coin] += float(quantity)
    return _value_coins(result, coins, day, prices)


def _value_month_ends(result: Reconstruction, entries: list[Entry], whole_until: str, prices: PriceBook,
                      horizon: Horizon, after_ledger: str) -> list[tuple[str, float]]:
    """Value each month-end the ledger is whole for, from the month of its first row; the days after it was read until
    the first recorded snapshot are a gap. Returns each valued month-end and its USD/CHF rate."""
    stop = horizon.stop
    if _day(whole_until) < stop:
        stop = _day(whole_until)
        result.add_gap((stop + timedelta(days=1)).isoformat(), horizon.last_unknown_day, after_ledger)
    return [(day.isoformat(), _value_held(result, entries, day, prices)) for day in month_ends(_day(entries[0].day), stop)]


# --- OKX ------------------------------------------------------------------------------------

def okx_reconstruction(bills: Optional[okx_history.Ledger], read: bool, prices: PriceBook,
                       horizon: Horizon) -> Reconstruction:
    """Each month-end's coins as the bills give them, from the month of the first; a gap when they are not loaded."""
    if bills is None:
        return unrebuildable_reconstruction(okx_history.SOURCE, OKX_GAP, read, horizon)
    result = Reconstruction(okx_history.SOURCE)
    if held_before_export(bills.entries):
        first_day = _day(bills.entries[0].day)
        result.add_gap(None, horizon.clip((first_day - timedelta(days=1)).isoformat()), OKX_HELD_BEFORE)
    valued = _value_month_ends(result, bills.entries, bills.whole_until, prices, horizon, OKX_AFTER_BILLS)
    undated: dict[str, float] = {}
    for key, usd_chf in valued:
        unexplained = undated_usd(bills.undated, _day(key), prices)
        if unexplained > UNEXPLAINED_USD:
            undated[key] = unexplained * usd_chf
    for start, end, amount in _stretches([key for key, _ in valued], undated):
        result.add_gap(start, end, OKX_UNDATED.format(amount=amount), PARTLY_UNEXPLAINED)
    return result


# --- KuCoin ---------------------------------------------------------------------------------

def kucoin_reconstruction(ledger: Optional[kucoin_history.Ledger], read: bool, prices: PriceBook,
                          horizon: Horizon) -> Reconstruction:
    """Each month-end's coins as the ledger replays them from the empty account, from the month of its first row; a
    gap when it is not loaded."""
    if ledger is None:
        return unrebuildable_reconstruction(kucoin_history.SOURCE, KUCOIN_GAP, read, horizon)
    result = Reconstruction(kucoin_history.SOURCE)
    _value_month_ends(result, ledger.entries, ledger.whole_until, prices, horizon, KUCOIN_AFTER_LEDGER)
    return result


# --- Bitcoin wallets ------------------------------------------------------------------------

def bitcoin_wallets_reconstruction(movements: list[bitcoin_history.Movement], prices: PriceBook,
                                   horizon: Horizon) -> Reconstruction:
    """Each month-end's value of the coins the wallets held, from the month the first ones arrived."""
    result = Reconstruction(bitcoin_history.SOURCE)
    if not movements:
        return result
    for day in month_ends(_day(movements[0].day), horizon.stop):
        usd_chf = prices.chf_rate("USD", day)
        if usd_chf is None:
            raise PriceUnavailable(f"no USD/CHF rate for {day}")
        btc = bitcoin_history.balance_btc_on(movements, day.isoformat())
        result.value(day, {"BTC": btc}, lambda asset: _in_chf(prices.usd_price(asset, day), usd_chf))
    return result


# --- Capital.com ----------------------------------------------------------------------------

def capital_com_reconstruction(ledger: list[capital_com_history.Movement], prices: PriceBook,
                               horizon: Horizon) -> Reconstruction:
    """Each month-end's balance after the ledger's last movement by then, from the month of its first."""
    result = Reconstruction(capital_com_history.SOURCE)
    if not ledger:
        return result
    for day in month_ends(_day(ledger[0].day), horizon.stop):
        last = capital_com_history.balance_on(ledger, day.isoformat())
        rate = prices.chf_rate(last.currency, day)
        if rate is None:
            raise PriceUnavailable(f"no {last.currency}/CHF rate for {day}")
        result.value(day, {last.currency: last.balance}, lambda currency: rate)
    return result


# --- Prices ---------------------------------------------------------------------------------

KLINES_SINCE_MS = date_to_ms("2017-07-01")
NO_BINANCE_PAIR = "binance-no-pair"
FX_SINCE = "2011-01-01"


class MarketPrices:
    """Month closes from Binance's public klines and ECB rates from Frankfurter, cached in `fx_rates`.

    A month that has ended is asked for once: its close is kept under the month's last day, and found there for any day
    of the month. A month still open has no close, and is never kept. A source is asked once per instance, whether it
    answered or not; a failure is remembered for the instance only, never stored.
    """

    def __init__(self, repo: SQLiteRepository, klines: Optional[Callable[[str], list]] = None,
                 fx_series: Optional[Callable[[str, str, str], dict[str, float]]] = None,
                 now: Optional[datetime] = None) -> None:
        self._repo = repo
        self._klines = klines or self._fetch_klines
        self._fx_series = fx_series or (lambda base, start, end: FrankfurterClient().fetch_series(base, "CHF", start, end))
        self._now = now or datetime.now(timezone.utc)
        self._this_month = self._now.strftime("%Y-%m")
        self._answers: dict[tuple[str, str], tuple[Optional[dict], Optional[requests.RequestException]]] = {}

    @staticmethod
    def _fetch_klines(symbol: str) -> list:
        params = {"symbol": symbol, "interval": "1M", "startTime": KLINES_SINCE_MS, "limit": 1000}
        try:
            return binance_api._public_request("/api/v3/klines", params)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 400:  # not a Binance pair
                return []
            raise

    def _asked_once(self, kind: str, name: str, ask: Callable[[], dict]) -> dict:
        """What `ask` answered the first time, or the failure it raised then: a source is not asked again."""
        if (kind, name) not in self._answers:
            try:
                self._answers[kind, name] = (ask(), None)
            except requests.RequestException as exc:
                self._answers[kind, name] = (None, exc)
        answer, failure = self._answers[kind, name]
        if failure is not None:
            raise failure
        return answer

    def _fetch_monthly_closes(self, asset: str) -> dict[str, float]:
        """Every close of finished months Binance has for `asset`, kept in `fx_rates`; none is asked for again this month
        once Binance has answered that it has no pair for it."""
        marker_day = f"{self._this_month}-01"
        if self._repo.get_cached_fx_rate(asset, NO_BINANCE_PAIR, marker_day) is not None:
            return {}
        now_ms = self._now.timestamp() * 1000
        closes: dict[str, float] = {}
        old_names = [old for old, new in RENAMED.items() if new == asset]
        for ticker in [asset, *old_names]:
            for kline in self._klines(f"{ticker}USDT"):
                month = ms_to_iso(int(kline[0]))[:7]
                if int(kline[6]) < now_ms and month not in closes:
                    closes[month] = float(kline[4])
        if closes:
            self._repo.put_fx_rates([(asset, "USD", month_end(m).isoformat(), rate, "binance")
                                     for m, rate in closes.items()])
        else:
            self._repo.put_fx_rate(asset, NO_BINANCE_PAIR, marker_day, 1.0, "binance")
        return closes

    def _monthly_closes(self, asset: str) -> dict[str, float]:
        return self._asked_once("closes", asset, lambda: self._fetch_monthly_closes(asset))

    def _known_to_have_no_close(self, asset: str, month: str) -> bool:
        """Whether the closes kept of `asset` show Binance has none for `month`: it is still open, or it is before the
        coin's first close (one request reads the whole history)."""
        first_day = self._repo.get_first_fx_day(asset, "USD", "binance")
        return first_day is not None and (month < first_day[:7] or month >= self._this_month)

    def usd_price(self, asset: str, day: date) -> Optional[float]:
        if asset in USD_STABLECOINS:
            return 1.0
        cached = self._repo.get_cached_fx_rate(asset, "USD", day.isoformat())
        if cached is not None:
            return cached
        month = day.strftime("%Y-%m")
        if month < self._this_month:
            kept = self._repo.get_cached_fx_rate(asset, "USD", month_end(month).isoformat(), "binance")
            if kept is not None:
                return kept
        if self._known_to_have_no_close(asset, month):
            return None
        closes = self._monthly_closes(asset)
        return closes.get(month) if closes else self._fiat_in_usd(asset, day)

    def _fiat_in_usd(self, currency: str, day: date) -> Optional[float]:
        """A fiat balance on Binance (CHF, EUR, …) at the ECB rate, for currencies no USDT pair quotes."""
        if len(currency) != 3:
            return None
        in_chf, usd_in_chf = self.chf_rate(currency, day), self.chf_rate("USD", day)
        return in_chf / usd_in_chf if in_chf is not None and usd_in_chf else None

    def chf_rate(self, currency: str, day: date) -> Optional[float]:
        if currency == "CHF":
            return 1.0
        cached = self._repo.get_cached_fx_rate(currency, "CHF", day.isoformat())
        if cached is not None:
            return cached
        series = self._asked_once("fx", currency, lambda: self._fx_series(currency, FX_SINCE, self._now.date().isoformat()))
        published = [d for d in series if d <= day.isoformat()]
        if not published:
            return None
        rate = series[max(published)]
        self._repo.put_fx_rates([(currency, "CHF", day.isoformat(), rate, "frankfurter")])
        return rate


def _okx_month_closes(coin: str) -> dict[str, float]:
    from backend.sources import okx as okx_api  # it rebuilds OKX's past with this module, so it is imported late

    return okx_api.get_month_closes(coin)


def _kucoin_month_closes(coin: str) -> dict[str, float]:
    from backend.sources import kucoin as kucoin_api  # it rebuilds KuCoin's past with this module: imported late

    return kucoin_api.get_month_closes(coin)


def _bitget_month_closes(coin: str) -> dict[str, float]:
    from backend.sources import bitget as bitget_api  # it rebuilds Bitget's past with this module: imported late

    return bitget_api.get_month_closes(coin)


def _mexc_month_closes(coin: str) -> dict[str, float]:
    from backend.sources import mexc as mexc_api  # it rebuilds MEXC's past with this module, so it is imported late

    return mexc_api.get_month_closes(coin)


class ExchangePrices:
    """An exchange's own month-end close of each coin in USD, under its ticker and the ones it had before a rename; the
    market's (`MarketPrices`) for a month the exchange has none of it, and for currencies."""

    def __init__(self, market: PriceBook, closes: Callable[[str], dict[str, float]]) -> None:
        self._market, self._closes_of = market, closes
        self._closes: dict[str, dict[str, float]] = {}

    def usd_price(self, asset: str, day: date) -> Optional[float]:
        if asset in USD_STABLECOINS:
            return 1.0
        if asset not in self._closes:
            self._closes[asset] = {}
            for ticker in [asset, *(old for old, new in RENAMED.items() if new == asset)]:
                for month, close in self._closes_of(ticker).items():
                    self._closes[asset].setdefault(month, close)
        close = self._closes[asset].get(day.strftime("%Y-%m"))
        return close if close is not None else self._market.usd_price(asset, day)

    def chf_rate(self, currency: str, day: date) -> Optional[float]:
        return self._market.chf_rate(currency, day)


class GeckoPrices:
    """The market's month close of each coin, and for a coin of `source` it has none of, CoinGecko's month end under the
    id proven for that source, as far back as CoinGecko's free history reaches. Raises when CoinGecko cannot be
    read for a coin that needs it, so the past is left as it was rather than rebuilt without the coin."""

    def __init__(self, repo: SQLiteRepository, source: str, market: PriceBook,
                 gecko: Optional[coingecko.CoinGecko] = None, today: Optional[date] = None) -> None:
        self._repo, self._source, self._market = repo, source, market
        self._gecko = gecko or coingecko.CoinGecko()
        self._today = today or datetime.now(timezone.utc).date()

    def usd_price(self, asset: str, day: date) -> Optional[float]:
        close = self._market.usd_price(asset, day)
        coin = coingecko.coin_id(self._source, asset)
        if close is not None or coin is None:
            return close
        return coingecko.month_end_price(self._repo, coin, day, self._gecko, self._today)

    def chf_rate(self, currency: str, day: date) -> Optional[float]:
        return self._market.chf_rate(currency, day)


class OkxPrices(ExchangePrices):
    """OKX's own month-end index of each coin in USD, which keeps a renamed coin's past under its old ticker."""

    def __init__(self, market: PriceBook, closes: Callable[[str], dict[str, float]] = _okx_month_closes) -> None:
        super().__init__(market, closes)


class KucoinPrices(ExchangePrices):
    """KuCoin's own close of each coin in USDT on the last day it traded in each month, counted as USD as the sync
    counts KuCoin's USDT prices."""

    def __init__(self, market: PriceBook, closes: Callable[[str], dict[str, float]] = _kucoin_month_closes) -> None:
        super().__init__(market, closes)


class BitgetPrices(ExchangePrices):
    """Bitget's own close of each coin in USDT at the end of each month, counted as USD as the sync counts Bitget's
    USDT prices."""

    def __init__(self, market: PriceBook, closes: Callable[[str], dict[str, float]] = _bitget_month_closes) -> None:
        super().__init__(market, closes)


class MexcPrices(ExchangePrices):
    """MEXC's own close of each coin in USDT at the end of each month, counted as USD as the sync counts MEXC's USDT
    prices."""

    def __init__(self, market: PriceBook, closes: Callable[[str], dict[str, float]] = _mexc_month_closes) -> None:
        super().__init__(market, closes)


# --- Rebuild --------------------------------------------------------------------------------

def _points(rebuilt: Reconstruction) -> Iterable[dict]:
    asset_class = ASSET_CLASS[rebuilt.source]
    bucket = LIQUIDITY_BUCKET[asset_class]
    for day, value in rebuilt.values.items():
        buckets = {"available": 0.0, "invested": 0.0, "locked": 0.0, bucket: value}
        yield {"date": day, "source": rebuilt.source, "total_chf": value, "available_chf": buckets["available"],
               "invested_chf": buckets["invested"], "locked_chf": buckets["locked"], "asset_class": asset_class}


def binance_history(repo: SQLiteRepository) -> dict[str, list[dict]]:
    """Every stored Binance dataset the rebuild reads, by name."""
    return {ds: repo.list_history_records("binance", ds) for ds in (*BINANCE_FLOWS, "spot_snapshots")}


def stored_export(repo: SQLiteRepository) -> Optional[binance_export.Ledger]:
    """The imported Transaction History export as a ledger, or None when none is stored."""
    rows = binance_export.stored_rows(repo)
    return binance_export.ledger(rows) if rows else None


def rebuild(repo: SQLiteRepository, prices: Optional[PriceBook] = None, today: Optional[date] = None) -> list[str]:
    """Replace the reconstructed past with one rebuilt from the stored activity. Returns one line per account."""
    today = today or datetime.now(timezone.utc).date()
    given = prices
    prices = prices or MarketPrices(repo)

    def exported_prices(source: str) -> PriceBook:
        return given or GeckoPrices(repo, source, prices, today=today)

    recorded = repo.first_recorded_snapshot_dates()
    horizons = {source: Horizon(recorded.get(source), today) for source in ASSET_CLASS}
    anchor_date, anchor_amount = repo.get_neon_anchor()
    rebuilt = [
        neon_reconstruction(repo.list_neon_transactions(), anchor_date, anchor_amount, horizons["neon"]),
        binance_reconstruction(binance_history(repo), prices, horizons["binance"], stored_export(repo)),
        bitget_reconstruction(bitget_history.stored_statement(repo), "bitget" in repo.list_sources(), BitgetPrices(prices),
                              horizons[bitget_history.SOURCE]),
        bybit_reconstruction("bybit" in repo.list_sources(), horizons["bybit"]),
        kucoin_reconstruction(kucoin_history.stored_ledger(repo), "kucoin" in repo.list_sources(), KucoinPrices(prices),
                              horizons["kucoin"]),
        okx_reconstruction(okx_history.stored_ledger(repo), "okx" in repo.list_sources(), OkxPrices(prices), horizons["okx"]),
        mexc_reconstruction(mexc_history.stored_statement(repo), "mexc" in repo.list_sources(), MexcPrices(prices),
                            horizons[mexc_history.SOURCE]),
        blofin_reconstruction("blofin" in repo.list_sources(), horizons["blofin"]),
        coinex_reconstruction(coinex_history.stored_entries(repo), exported_prices(coinex_history.SOURCE),
                              horizons[coinex_history.SOURCE]),
        crypto_com_reconstruction(crypto_com_history.stored_movements(repo), exported_prices(crypto_com_history.SOURCE),
                                  horizons[crypto_com_history.SOURCE]),
        swissborg_reconstruction(swissborg_history.stored_entries(repo), exported_prices(swissborg_history.SOURCE),
                                 horizons[swissborg_history.SOURCE]),
        wise_reconstruction(repo.list_history_records("wise", "activities"), prices, horizons["wise"]),
        ibkr_reconstruction(ibkr_history.nav_days(ibkr_history.stored(repo, "nav")), prices, horizons["ibkr"]),
        bitcoin_wallets_reconstruction(bitcoin_history.stored_movements(repo), prices, horizons[bitcoin_history.SOURCE]),
        capital_com_reconstruction(capital_com_history.stored_ledger(repo), prices, horizons[capital_com_history.SOURCE]),
    ]
    points = [p for r in rebuilt for p in _points(r)]
    gaps = [asdict(g) for r in rebuilt for g in r.gaps]
    repo.replace_reconstruction(points, gaps)
    return [r.line() for r in rebuilt]


def rebuild_binance(repo: SQLiteRepository, prices: Optional[PriceBook] = None, today: Optional[date] = None) -> str:
    """Replace only Binance's reconstructed past and its gaps. Importing its export runs it."""
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get("binance"), today)
    rebuilt = binance_reconstruction(binance_history(repo), prices or MarketPrices(repo), horizon, stored_export(repo))
    repo.replace_reconstruction(list(_points(rebuilt)), [asdict(g) for g in rebuilt.gaps], source=rebuilt.source)
    return rebuilt.line()


def rebuild_ibkr(repo: SQLiteRepository, prices: Optional[PriceBook] = None, today: Optional[date] = None) -> str:
    """Replace only IBKR's reconstructed past, from its stored daily values. The sync runs it."""
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get("ibkr"), today)
    rebuilt = ibkr_reconstruction(ibkr_history.nav_days(ibkr_history.stored(repo, "nav")),
                                  prices or MarketPrices(repo), horizon)
    repo.replace_reconstruction(list(_points(rebuilt)), [], source=rebuilt.source)
    return rebuilt.line()


def _rebuild_unrebuildable(repo: SQLiteRepository, source: str, gap: str, today: Optional[date]) -> str:
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get(source), today)
    rebuilt = unrebuildable_reconstruction(source, gap, source in repo.list_sources(), horizon)
    repo.replace_reconstruction([], [asdict(g) for g in rebuilt.gaps], source=rebuilt.source)
    return rebuilt.line()


def rebuild_bitget(repo: SQLiteRepository, prices: Optional[PriceBook] = None, today: Optional[date] = None) -> str:
    """Replace only Bitget's reconstructed past, from its stored statement, or its note that the past is unknown when
    none is stored. Recording a statement and the sync run it."""
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get(bitget_history.SOURCE), today)
    rebuilt = bitget_reconstruction(bitget_history.stored_statement(repo), bitget_history.SOURCE in repo.list_sources(),
                                    prices or BitgetPrices(MarketPrices(repo)), horizon)
    repo.replace_reconstruction(list(_points(rebuilt)), [asdict(g) for g in rebuilt.gaps], source=rebuilt.source)
    return rebuilt.line()


def rebuild_bybit(repo: SQLiteRepository, today: Optional[date] = None) -> str:
    """Replace only Bybit's note that its past is unknown. The sync runs it."""
    return _rebuild_unrebuildable(repo, "bybit", BYBIT_GAP, today)


def rebuild_kucoin(repo: SQLiteRepository, prices: Optional[PriceBook] = None, today: Optional[date] = None) -> str:
    """Replace only KuCoin's reconstructed past, from its stored ledger, or its note that the past is unknown when it is
    not loaded. Loading the ledger and the sync run it."""
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get(kucoin_history.SOURCE), today)
    rebuilt = kucoin_reconstruction(kucoin_history.stored_ledger(repo), kucoin_history.SOURCE in repo.list_sources(),
                                    prices or KucoinPrices(MarketPrices(repo)), horizon)
    repo.replace_reconstruction(list(_points(rebuilt)), [asdict(g) for g in rebuilt.gaps], source=rebuilt.source)
    return rebuilt.line()


def rebuild_mexc(repo: SQLiteRepository, prices: Optional[PriceBook] = None, today: Optional[date] = None) -> str:
    """Replace only MEXC's reconstructed past, from its stored statement, or its note that the past is unknown when
    none is stored. Importing a statement and the sync run it."""
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get(mexc_history.SOURCE), today)
    rebuilt = mexc_reconstruction(mexc_history.stored_statement(repo), mexc_history.SOURCE in repo.list_sources(),
                                  prices or MexcPrices(MarketPrices(repo)), horizon)
    repo.replace_reconstruction(list(_points(rebuilt)), [asdict(g) for g in rebuilt.gaps], source=rebuilt.source)
    return rebuilt.line()


def rebuild_blofin(repo: SQLiteRepository, today: Optional[date] = None) -> str:
    """Replace only BloFin's note that its past is unknown. The sync runs it."""
    return _rebuild_unrebuildable(repo, "blofin", BLOFIN_GAP, today)


def rebuild_okx(repo: SQLiteRepository, prices: Optional[PriceBook] = None, today: Optional[date] = None) -> str:
    """Replace only OKX's reconstructed past, from its stored bills, or its note that the past is unknown when they
    are not loaded. Loading the bills and the sync run it."""
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get(okx_history.SOURCE), today)
    rebuilt = okx_reconstruction(okx_history.stored_ledger(repo), okx_history.SOURCE in repo.list_sources(),
                                 prices or OkxPrices(MarketPrices(repo)), horizon)
    repo.replace_reconstruction(list(_points(rebuilt)), [asdict(g) for g in rebuilt.gaps], source=rebuilt.source)
    return rebuilt.line()


def _rebuild_exported(repo: SQLiteRepository, source: str, entries: list[Entry],
                      reconstruction: Callable[[list[Entry], PriceBook, Horizon], Reconstruction],
                      prices: Optional[PriceBook], today: Optional[date]) -> str:
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get(source), today)
    rebuilt = reconstruction(entries, prices or GeckoPrices(repo, source, MarketPrices(repo), today=today), horizon)
    repo.replace_reconstruction(list(_points(rebuilt)), [asdict(g) for g in rebuilt.gaps], source=rebuilt.source)
    return rebuilt.line()


def rebuild_coinex(repo: SQLiteRepository, prices: Optional[PriceBook] = None, today: Optional[date] = None) -> str:
    """Replace only CoinEx's reconstructed past, from its stored export. Importing an export runs it."""
    return _rebuild_exported(repo, coinex_history.SOURCE, coinex_history.stored_entries(repo), coinex_reconstruction,
                             prices, today)


def rebuild_crypto_com(repo: SQLiteRepository, prices: Optional[PriceBook] = None,
                       today: Optional[date] = None) -> str:
    """Replace only Crypto.com's reconstructed past, from its stored export. Importing an export runs it."""
    return _rebuild_exported(repo, crypto_com_history.SOURCE, crypto_com_history.stored_movements(repo),
                             crypto_com_reconstruction, prices, today)


def rebuild_swissborg(repo: SQLiteRepository, prices: Optional[PriceBook] = None,
                      today: Optional[date] = None) -> str:
    """Replace only SwissBorg's reconstructed past, from its stored statement. Importing a statement runs it."""
    return _rebuild_exported(repo, swissborg_history.SOURCE, swissborg_history.stored_entries(repo),
                             swissborg_reconstruction, prices, today)


def rebuild_bitcoin_wallets(repo: SQLiteRepository, prices: Optional[PriceBook] = None,
                            today: Optional[date] = None) -> str:
    """Replace only the wallets' reconstructed past, from their stored movements. The sync runs it."""
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get(bitcoin_history.SOURCE), today)
    rebuilt = bitcoin_wallets_reconstruction(bitcoin_history.stored_movements(repo), prices or MarketPrices(repo), horizon)
    repo.replace_reconstruction(list(_points(rebuilt)), [], source=rebuilt.source)
    return rebuilt.line()


def rebuild_capital_com(repo: SQLiteRepository, prices: Optional[PriceBook] = None,
                        today: Optional[date] = None) -> str:
    """Replace only Capital.com's reconstructed past, from its stored ledger. Loading a statement runs it."""
    today = today or datetime.now(timezone.utc).date()
    horizon = Horizon(repo.first_recorded_snapshot_dates().get(capital_com_history.SOURCE), today)
    rebuilt = capital_com_reconstruction(capital_com_history.stored_ledger(repo), prices or MarketPrices(repo), horizon)
    repo.replace_reconstruction(list(_points(rebuilt)), [], source=rebuilt.source)
    return rebuilt.line()
