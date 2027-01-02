"""How old each source's figure is, and what to do about the stale ones.

Feeds the per-source dates on the dashboard (orange when stale) and `GET /freshness`,
which a reminder can read to know what needs attention. Hidden sources
(database.HIDDEN_SOURCES) are not listed. An account read from a file is as old as its last import, though every sync
prices it again: what it holds is only known to that day.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from backend.database import HIDDEN_SOURCES, SQLiteRepository
from backend.sync.engine import AUTOMATIC_SOURCES

STALE_AFTER_DAYS = 35

LABELS = {"binance": "Binance", "bitget": "Bitget", "bybit": "Bybit", "kucoin": "KuCoin", "okx": "OKX", "mexc": "MEXC", "blofin": "BloFin", "wise": "Wise", "ibkr": "IBKR", "bitcoin_wallets": "Bitcoin wallets", "capital_com": "Capital.com", "coinex": "CoinEx", "crypto-com": "Crypto.com", "swissborg": "SwissBorg"}
# Sources that arrive only in a statement file the owner downloads, and how to bring a new one in.
STATEMENTS = {
    "capital_com": "Download a new Capital.com statement and load it (python -m backend.capital_com)",
    "coinex": "Export CoinEx's balance history again and import it (python -m backend.coinex <file>)",
    "crypto-com": "Export the Crypto.com app's crypto wallet again and import it (python -m backend.crypto_com <file>)",
    "swissborg": ("Export SwissBorg's account statement again, from the account's first day, and import it "
                  "(python -m backend.swissborg <file>)"),
}
# Quiet, permanent facts about a source, shown under its name on the dashboard.
NOTES = {
    "wise": "Balances only: Wise statements need SCA signing, so they are not available through the API.",
}

def _as_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    return datetime.fromisoformat(value[:10]).date()


def _entry(source: str, label: str, kind: str, as_of: Optional[str], today: date, action: str) -> dict:
    as_of_date = _as_date(as_of)
    age = (today - as_of_date).days if as_of_date else None
    return {
        "source": source,
        "label": label,
        "kind": kind,
        "as_of": as_of_date.isoformat() if as_of_date else None,
        "age_days": age,
        "stale": age is None or age > STALE_AFTER_DAYS,
        "action": action,
    }


def source_freshness(repo: SQLiteRepository, today: Optional[date] = None) -> list[dict]:
    today = today or datetime.now(timezone.utc).date()
    holdings = repo.list_holdings()
    by_source: dict[str, list[dict]] = {}
    for h in holdings:
        by_source.setdefault(h["source"], []).append(h)

    def last_updated(source: str) -> Optional[str]:
        rows = by_source.get(source, [])
        return max((h["last_updated"] for h in rows), default=None)

    # A place the owner confirmed empty has nothing to bring in again: its zero does not grow old.
    confirmed_empty = {p["key"] for p in repo.list_crypto_places() if p["holding"] == "empty"}
    entries = []
    automatic = {s.name: s for s in AUTOMATIC_SOURCES}
    for name, src in automatic.items():
        if not src.is_configured(repo) and name not in by_source:
            continue
        as_of = repo.get_last_successful_sync(name) or last_updated(name)
        action = (f"Check the {LABELS[name]} sync ({src.where_to_look})" if src.is_configured(repo)
                  else f"Add the {LABELS[name]} API keys to .env")
        entries.append(_entry(name, LABELS[name], "automatic", as_of, today, action))

    for source, rows in sorted(by_source.items()):
        if source in HIDDEN_SOURCES or source in automatic:
            continue
        label = LABELS.get(source) or rows[0]["label"] or source
        if source in STATEMENTS:
            entry = _entry(source, label, "statement", repo.last_stored_on(source) or last_updated(source), today,
                           STATEMENTS[source])
            if source in confirmed_empty and not any(h["value_chf"] for h in rows):
                entry["stale"] = False
            entries.append(entry)
        else:
            entries.append(_entry(source, label, "manual", last_updated(source), today,
                                  f"Update {label} on the Update page"))
    return entries
