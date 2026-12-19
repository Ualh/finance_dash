"""CoinEx: what it holds, imported from the balance history CoinEx exports.

    python -m backend.coinex coinex_balance_history.xlsx

CoinEx turns this machine's API calls away, so its holdings are read from its export (`backend.history.coinex`).
Importing stores the export whole, replacing the one imported before: an export taken after CoinEx was emptied
brings it to zero. Each coin held after the export's last row is a holding of the source `coinex`, valued at
Binance's latest price (stablecoins at 1 USD), then the ECB's USD/CHF rate. A coin Binance has no price for is held
but not counted: the page names it with its amount. The import then records today's snapshot and rebuilds CoinEx's
past from the export (`history.reconstruct.coinex_reconstruction`), where a coin counts only in the months Binance
has a close for it.

Nothing is stored when the file is not a complete CoinEx export or today's prices cannot be read.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import requests

from backend.assets import USD_STABLECOINS
from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.history import coinex as coinex_history
from backend.history.balances import ROUNDING, Entry, held_on
from backend.history.reconstruct import PriceBook, PriceUnavailable, rebuild_coinex
from backend.snapshots import record_snapshot
from backend.sources import binance

SOURCE = coinex_history.SOURCE
LABEL = "CoinEx"
SOURCE_TYPE = "statement"


@dataclass(frozen=True)
class Imported:
    rows: int
    holdings: list[dict]
    unpriced: list[str]
    past: str  # what the rebuild of the past says, or why it failed
    past_rebuilt: bool

    def lines(self) -> list[str]:
        counted = ", ".join(f"{h['native_amount']:g} {h['native_currency']} (CHF {h['value_chf']:.2f})"
                            for h in self.holdings if h["native_amount"])
        text = [f"{self.rows} rows imported; counted: {counted or 'nothing held'}"]
        if self.unpriced:
            text.append(f"no price on Binance, held but not counted: {', '.join(self.unpriced)}")
        return [*text, f"past: {self.past}"]


def _account(name: str) -> str:
    """CoinEx's account name as the page shows it: "Spot Account" is "Spot"."""
    return name.removesuffix(" Account")


def _held_now(entries: list[Entry]) -> dict[tuple[str, str], float]:
    """(account, coin) -> quantity, for every coin held after the export's last row."""
    return {key: float(quantity) for key, quantity in sorted(held_on(entries).items())
            if quantity > ROUNDING}


def _holding(label: str, value_chf: float, amount: float, coin: str) -> dict:
    return {"label": label, "asset_class": "crypto", "value_chf": round(value_chf, 2),
            "native_amount": amount, "native_currency": coin}


def _nothing_held() -> dict:
    """The line that keeps an emptied CoinEx shown, at zero, rather than gone from the page."""
    return _holding(f"{LABEL} Spot", 0.0, 0.0, "USDT")


def _valued(held: dict[tuple[str, str], float], usd_to_chf: float,
            tickers: dict[str, float]) -> tuple[list[dict], list[str]]:
    """A line for each coin Binance prices, and the coins it has no price for."""
    lines, unpriced = [], []
    for (account, coin), quantity in held.items():
        usd = binance.usd_price(coin, tickers)
        if usd is None:
            unpriced.append(coin)
        else:
            lines.append(_holding(f"{LABEL} {_account(account)} {coin}", quantity * usd * usd_to_chf, quantity, coin))
    return lines, sorted(set(unpriced))


def import_export(repo: SQLiteRepository, path: Path, fx_client: Optional[FrankfurterClient] = None,
                  tickers: Callable[[], dict[str, float]] = binance.latest_tickers,
                  prices: Optional[PriceBook] = None) -> Imported:
    """Store the export at `path` as everything CoinEx holds, value it and rebuild its past.

    Raises before storing anything when the file is refused (ValueError, OSError) or Binance cannot be reached.
    """
    entries = coinex_history.read_export(path)
    held = _held_now(entries)
    latest = tickers() if any(coin not in USD_STABLECOINS for _, coin in held) else {}
    usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
    holdings, unpriced = _valued(held, usd_to_chf, latest)

    coinex_history.store(repo, entries)
    repo.replace_source_holdings(SOURCE, SOURCE_TYPE, holdings or [_nothing_held()])
    record_snapshot(repo)
    try:
        return Imported(len(entries), holdings, unpriced, rebuild_coinex(repo, prices), past_rebuilt=True)
    except (PriceUnavailable, requests.RequestException) as exc:  # the holdings are stored; only the past waits
        past = f"not rebuilt ({exc}); run python -m backend.history --reconstruct-only"
        return Imported(len(entries), holdings, unpriced, past, past_rebuilt=False)


def coin_lines(repo: SQLiteRepository) -> list[dict]:
    """Every coin the stored export says is held, counted or not, with its amount."""
    return [{"label": _account(account), "amount": quantity, "currency": coin}
            for (account, coin), quantity in _held_now(coinex_history.stored_entries(repo)).items()]


def note(repo: SQLiteRepository) -> str:
    """What the page says under CoinEx: where its figure comes from, and the coins Binance has no price for."""
    held = {line["currency"] for line in coin_lines(repo)}
    counted = {h["native_currency"] for h in repo.list_holdings() if h["source"] == SOURCE}
    unpriced = sorted(held - counted)
    text = "From CoinEx's balance history export."
    if unpriced:
        names = ", ".join(unpriced[:-1]) + f" and {unpriced[-1]}" if len(unpriced) > 1 else unpriced[0]
        many = len(unpriced) > 1
        text += (f" {names} {'have' if many else 'has'} no price on Binance, so "
                 f"{'they count' if many else 'it counts'} as zero.")
    return text + " Its past counts a coin only in the months Binance priced it."
