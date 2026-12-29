"""An account read from a ledger the owner exports by hand and imports: CoinEx, Crypto.com, SwissBorg.

Importing stores the ledger whole, replacing the one imported before: a ledger exported after the account was emptied
brings it to zero. Each coin held after the ledger's last row is a holding of the account's source, valued at
Binance's latest price (stablecoins at 1 USD), then the ECB's USD/CHF rate. A coin Binance has no price for is asked of
CoinGecko, in one request, when an id was proven for it (`sources.coingecko.IDS`); when CoinGecko does not answer, the
last price it gave counts, with its day. A coin no price reaches is held but not counted: the page names it with its
amount. The import then records today's snapshot and rebuilds the account's past from the ledger, where a coin counts
only in the months Binance, or CoinGecko within its year of history, has a close for it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

import requests

from backend.assets import USD_STABLECOINS
from backend.database import SQLiteRepository
from backend.fx.service import FrankfurterClient, get_fx_rate
from backend.history.balances import ROUNDING, Entry, held_on, in_words
from backend.history.reconstruct import GeckoPrices, MarketPrices, PriceBook, PriceUnavailable, long_date
from backend.snapshots import record_snapshot
from backend.sources import binance, coingecko

SOURCE_TYPE = "statement"


@dataclass(frozen=True)
class Imported:
    rows: int
    holdings: list[dict]
    unpriced: list[str]
    past: str  # what the rebuild of the past says, or why it failed
    past_rebuilt: bool
    quotes: dict[str, coingecko.Quote] = field(default_factory=dict)  # the coins CoinGecko priced
    today: str = ""
    searched: str = "Binance"

    def lines(self) -> list[str]:
        counted = ", ".join(f"{h['native_amount']:g} {h['native_currency']} (CHF {h['value_chf']:.2f})"
                            for h in self.holdings if h["native_amount"])
        text = [f"{self.rows} rows imported; counted: {counted or 'nothing held'}"]
        if self.quotes:
            text.append("priced on CoinGecko: " + ", ".join(
                coin if quote.day == self.today else f"{coin} (not answered: its last price, of {quote.day})"
                for coin, quote in sorted(self.quotes.items())))
        if self.unpriced:
            text.append(f"no price on {self.searched}, held but not counted: {', '.join(self.unpriced)}")
        return [*text, f"past: {self.past}"]


def held_now(entries: list[Entry]) -> dict[tuple[str, str], float]:
    """(account, coin) -> quantity, for every coin held after the ledger's last row."""
    return {key: float(quantity) for key, quantity in sorted(held_on(entries).items())
            if quantity > ROUNDING}


def _holding(label: str, value_chf: float, amount: float, coin: str) -> dict:
    return {"label": label, "asset_class": "crypto", "value_chf": round(value_chf, 2),
            "native_amount": amount, "native_currency": coin}


@dataclass(frozen=True)
class ExportedAccount:
    source: str
    label: str  # the place's name: "CoinEx"
    ledger: str  # what the owner exports, as the page names it: "balance history export"
    store: Callable[[SQLiteRepository, list[Entry]], None]
    stored: Callable[[SQLiteRepository], list[Entry]]
    rebuild: Callable[[SQLiteRepository, Optional[PriceBook]], str]
    empty_account: str  # the account the line of an emptied account is under
    shown_account: Callable[[str], str] = lambda account: account

    def _valued(self, held: dict[tuple[str, str], float], usd_to_chf: float, tickers: dict[str, float],
                quotes: dict[str, coingecko.Quote]) -> tuple[list[dict], list[str]]:
        """A line for each coin Binance or CoinGecko prices, and the coins neither has a price for."""
        lines, unpriced = [], []
        for (account, coin), quantity in held.items():
            usd = binance.usd_price(coin, tickers)
            if usd is None and coin in quotes:
                usd = quotes[coin].usd
            if coin == "CHF":
                value_chf = quantity
            elif usd is None:
                unpriced.append(coin)
                continue
            else:
                value_chf = quantity * usd * usd_to_chf
            lines.append(_holding(f"{self.label} {self.shown_account(account)} {coin}", value_chf, quantity, coin))
        return lines, sorted(set(unpriced))

    def _nothing_held(self) -> dict:
        """The line that keeps an emptied account shown, at zero, rather than gone from the page."""
        return _holding(f"{self.label} {self.empty_account}", 0.0, 0.0, "USDT")

    def import_entries(self, repo: SQLiteRepository, entries: list[Entry], fx_client: Optional[FrankfurterClient],
                       tickers: Callable[[], dict[str, float]], prices: Optional[PriceBook],
                       gecko: Optional[coingecko.CoinGecko] = None) -> Imported:
        """Store `entries` as everything the account holds, value them and rebuild its past.

        Raises before storing anything when Binance or the USD/CHF rate cannot be reached. CoinGecko not answering
        never does: its coins keep their last price, or are named as not counted.
        """
        held = held_now(entries)
        latest = tickers() if any(coin not in USD_STABLECOINS for _, coin in held) else {}
        usd_to_chf = get_fx_rate(repo, "USD", "CHF", fx_client)["rate"]
        gecko = gecko or coingecko.CoinGecko()
        today = datetime.now(timezone.utc).date()
        quotes = coingecko.quotes(repo, self.source,
                                  {coin for _, coin in held if coin != "CHF" and binance.usd_price(coin, latest) is None},
                                  gecko, today)
        holdings, unpriced = self._valued(held, usd_to_chf, latest, quotes)
        searched = "Binance or CoinGecko" if coingecko.knows(self.source) else "Binance"
        stand = {coin: quote for coin, quote in quotes.items() if coin not in unpriced}

        self.store(repo, entries)
        repo.replace_source_holdings(self.source, SOURCE_TYPE, holdings or [self._nothing_held()])
        record_snapshot(repo)
        try:
            book = GeckoPrices(repo, self.source, prices or MarketPrices(repo), gecko, today)
            return Imported(len(entries), holdings, unpriced, self.rebuild(repo, book), past_rebuilt=True, quotes=stand, today=today.isoformat(), searched=searched)
        except (PriceUnavailable, requests.RequestException) as exc:  # the holdings are stored; only the past waits
            past = f"not rebuilt ({exc}); run python -m backend.history --reconstruct-only"
            return Imported(len(entries), holdings, unpriced, past, False, quotes=stand, today=today.isoformat(),
                            searched=searched)

    def coin_lines(self, repo: SQLiteRepository) -> list[dict]:
        """Every coin the stored ledger says is held, counted or not, with its amount."""
        return [{"label": self.shown_account(account), "amount": quantity, "currency": coin}
                for (account, coin), quantity in held_now(self.stored(repo)).items()]

    def _gecko_sentences(self, repo: SQLiteRepository) -> str:
        """Which counted coins stand at CoinGecko's price, and which of those at a price kept from an earlier day."""
        counted = {h["native_currency"]: h["last_updated"][:10] for h in repo.list_holdings() if h["source"] == self.source}
        current, kept = [], {}
        for coin, imported_on in sorted(counted.items()):
            coin_id = coingecko.coin_id(self.source, coin)
            read = coingecko.last_quote(repo, coin_id) if coin_id else None
            if read and read.day >= imported_on:
                current.append(coin)
            elif read:
                kept.setdefault(read.day, []).append(coin)
        text = ""
        if current:
            text += f" {in_words(current)} {'count' if len(current) > 1 else 'counts'} at CoinGecko's price."
        for day, coins in sorted(kept.items()):
            text += (f" {in_words(coins)} {'count' if len(coins) > 1 else 'counts'} at CoinGecko's last price, of "
                     f"{long_date(day)}, as it did not answer.")
        return text

    def note(self, repo: SQLiteRepository) -> str:
        """What the page says under the account: where its figure comes from, the coins priced by CoinGecko, and the
        coins no price reaches."""
        held = {line["currency"] for line in self.coin_lines(repo)}
        counted = {h["native_currency"] for h in repo.list_holdings() if h["source"] == self.source}
        unpriced = sorted(held - counted)
        asks_coingecko = coingecko.knows(self.source)
        text = f"From {self.label}'s {self.ledger}."
        if asks_coingecko:
            text += self._gecko_sentences(repo)
        if unpriced:
            many = len(unpriced) > 1
            text += (f" {in_words(unpriced)} {'have' if many else 'has'} no price on "
                     f"{'Binance or CoinGecko' if asks_coingecko else 'Binance'}, so "
                     f"{'they count' if many else 'it counts'} as zero.")
        if asks_coingecko:
            return text + (" Its past counts a coin only in the months Binance or CoinGecko priced it: CoinGecko's "
                           "free history reaches back about one year, so earlier months leave these coins out.")
        return text + " Its past counts a coin only in the months Binance priced it."
