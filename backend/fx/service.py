from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Optional

import requests

from backend.database import SQLiteRepository

logger = logging.getLogger(__name__)

FRANKFURTER_BASE = "https://api.frankfurter.dev/v1"

SUPPORTED_QUOTES = {"CHF", "USD"}


class RatesNotAnswered(requests.RequestException):
    """The rate website answered, but not with the rates asked for: a source that did not answer, not a currency without rates."""


class RateMissing(requests.RequestException):
    """No rate is saved between two currencies and the rate website gave none: an amount cannot be converted."""


class FrankfurterClient:
    def __init__(self, base_url: str = FRANKFURTER_BASE, timeout: int = 10) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def fetch_rate(self, base: str, quote: str, valuation_date: str) -> Optional[float]:
        url = f"{self._base_url}/{valuation_date}"
        params = {"base": base, "symbols": quote, "to": quote}
        try:
            resp = requests.get(url, params=params, timeout=self._timeout)
            resp.raise_for_status()
            data = resp.json()
            return float(data["rates"][quote])
        except Exception:
            logger.exception("Frankfurter fetch failed for %s->%s on %s", base, quote, valuation_date)
            return None


    def fetch_series(self, base: str, quote: str, start: str, end: str) -> dict[str, float]:
        """Daily rates between two days, keyed by publication day; empty when the ECB does not quote `base`.

        An answer that holds no rate is not that: it raises `RatesNotAnswered`, so nothing is kept of it.
        """
        resp = requests.get(f"{self._base_url}/{start}..{end}", params={"base": base, "symbols": quote},
                            timeout=self._timeout)
        if resp.status_code == 404:
            return {}
        resp.raise_for_status()
        try:
            series = {day: float(rates[quote]) for day, rates in resp.json()["rates"].items() if quote in rates}
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise RatesNotAnswered(f"the rate website's answer for {base}->{quote} holds no rates: {exc!r}") from exc
        if not series:
            raise RatesNotAnswered(f"the rate website's answer for {base}->{quote} holds no rate")
        return series


def get_fx_rate(repo: SQLiteRepository, base: str, quote: str, client: Optional[FrankfurterClient] = None) -> dict:
    """The rate of today, or the last one saved (`stale`) when the rate website gives none.

    Raises `RateMissing` when none was ever saved either: a guess would be stored as money.
    """
    today = date.today().isoformat()
    cached = repo.get_cached_fx_rate(base, quote, today)
    if cached is not None:
        return {"rate": cached, "stale": False, "source": "cache"}

    fc = client or FrankfurterClient()
    rate = fc.fetch_rate(base, quote, today)

    if rate is not None:
        repo.put_fx_rate(base, quote, today, rate)
        return {"rate": rate, "stale": False, "source": "frankfurter"}

    latest = repo.get_latest_fx_rate(base, quote)
    if latest is not None:
        return {"rate": latest, "stale": True, "source": "stale"}

    raise RateMissing(f"no exchange rate from {base} to {quote}: none is saved and the rate website gave none")


def convert(repo: SQLiteRepository, amount_chf: float, target: str, client: Optional[FrankfurterClient] = None) -> dict:
    if target == "CHF":
        return {"amount": amount_chf, "rate": 1.0, "stale": False, "currency": target}

    result = get_fx_rate(repo, "CHF", target, client)
    return {"amount": round(amount_chf * result["rate"], 2), "rate": result["rate"], "stale": result["stale"], "currency": target}


def convert_to_chf(repo: SQLiteRepository, amount: float, source_currency: str, client: Optional[FrankfurterClient] = None) -> dict:
    """Convert an amount in some source currency into CHF (the storage currency)."""
    source = source_currency.upper()
    if source == "CHF":
        return {"amount_chf": amount, "rate": 1.0, "stale": False, "currency": source}

    result = get_fx_rate(repo, source, "CHF", client)
    return {"amount_chf": round(amount * result["rate"], 2), "rate": result["rate"], "stale": result["stale"], "currency": source}
