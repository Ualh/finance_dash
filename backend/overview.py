"""The money laid out the Rich Dad Poor Dad way: assets and what they pay, what goes out, and how far one covers the other.

Built only from what the app has stored. A figure the data cannot back is `None`, never zero and never a guess:

- an **asset** is a shown source worth money; its **income** is the monthly average `backend.income` finds for
  it, or `None` with the reason in `income_note`;
- **passive income** is the sum of the incomes that are known. While any asset's income is unknown or a holding
  is not read, it is a floor (`complete` is false);
- **spending** is last month's, as `backend.spending` counts it, and only when a bank feeds that month;
- a **debt** is a source whose value is negative, the only **liability**; the **expenses** are the monthly fixed
  costs the owner typed in (`backend.fixed_costs`): entered, not measured. While any is stored, their total is what
  passive income is set against; with none, coverage falls back to the measured spending. Income and expenses make
  the income statement, assets and liabilities the balance sheet;
- a holding the app does not read is a **not connected** row, so the totals never look complete when they are not;
  a wallet or an exchange account known to hold something (`held_unmeasured`) is listed there until a reading of it is
  stored (a wallet by its name, an exchange by the key of the place matching its source), then it is an asset.
"""
from __future__ import annotations

import re
from dataclasses import asdict
from datetime import date, timedelta
from typing import Optional

from backend import coinex, crypto_com, swissborg
from backend.database import SQLiteRepository
from backend.income import READERS, Income
from backend.sources.bitcoin_wallets import SOURCE as WALLETS
from backend.spending import recent_spending

# Holdings the owner has that no reader covers yet; each stays listed until a shown holding carries its name.
EXPECTED_HOLDINGS = (
    {"key": "ibkr", "label": "Interactive Brokers", "match": "ibkr", "kind": "broker",
     "what_fills_it": "Its read-only Flex token and query id in .env: the app then reads the account, its dividends and interest."},
    {"key": "frankly", "label": "Frankly pillar 3a", "match": "frankly", "kind": "pension",
     "what_fills_it": "No reader exists. Type its value on the Update page, under a name containing Frankly."},
    {"key": "ubs", "label": "UBS fund", "match": "ubs", "kind": "fund",
     "what_fills_it": "No reader exists. Type its value on the Update page, under a name containing UBS."},
)

UNKNOWN_INCOME = {
    "wise": "Wise statements are not available through its API, so no interest is known.",
    "binance": "Binance's income cannot be worked out from what is stored.",
    "bitget": "Bitget's income cannot be worked out from what is stored.",
    "bybit": "Bybit's income cannot be worked out from what is stored.",
    "kucoin": "KuCoin's income cannot be worked out from what is stored.",
    "okx": "OKX's income cannot be worked out from what is stored.",
    "mexc": "MEXC's income cannot be worked out from what is stored.",
    "blofin": "BloFin's income cannot be worked out from what is stored.",
    coinex.SOURCE: "CoinEx's income cannot be worked out from its export.",
    crypto_com.SOURCE: "Crypto.com's income cannot be worked out from its export.",
    swissborg.SOURCE: "SwissBorg's income cannot be worked out from its statement.",
    "ibkr": "IBKR's income cannot be worked out from what is stored.",
    WALLETS: "Bitcoin in a wallet pays no income the app reads.",
    "capital_com": "A trading account: what its trading made is its profit, not income.",
}
MANUAL_INCOME = "It is not tracked for a holding typed in by hand."
# Accounts read from a ledger the owner exports: the page lists each coin they hold and says which count as zero.
EXPORTED_ACCOUNTS = {account.source: account for account in (coinex.ACCOUNT, crypto_com.ACCOUNT, swissborg.ACCOUNT)}


def exported_note(repo: SQLiteRepository, source: str) -> Optional[str]:
    """What the page says under an exported account; None for any other source."""
    account = EXPORTED_ACCOUNTS.get(source)
    return account.note(repo) if account else None


def _income(source: str, repo: SQLiteRepository, today: date) -> tuple[Optional[Income], Optional[str]]:
    reader = READERS.get(source)
    if reader is None:
        return None, UNKNOWN_INCOME.get(source, MANUAL_INCOME)
    income = reader(repo, today)
    return income, None if income else UNKNOWN_INCOME[source]


def _wallet_lines(repo: SQLiteRepository) -> list[dict]:
    """Each wallet read, with the amount the chain holds for it."""
    return [{"label": h["label"], "amount": h["native_amount"], "currency": h["native_currency"]}
            for h in repo.list_holdings() if h["source"] == WALLETS]


def _holding_lines(source: str, repo: SQLiteRepository) -> list[dict]:
    if source == WALLETS:
        return _wallet_lines(repo)
    if source in EXPORTED_ACCOUNTS:
        return EXPORTED_ACCOUNTS[source].coin_lines(repo)
    return []


def _asset(source: str, info: dict, repo: SQLiteRepository, today: date) -> dict:
    income, income_note = _income(source, repo, today)
    return {
        "source": source, "label": info["label"], "asset_class": info["asset_class"],
        "value_chf": info["total_chf"], "as_of": info["as_of"], "stale": info["stale"],
        "income": None if income is None else asdict(income),
        "income_note": income_note,
        "holdings": _holding_lines(source, repo),
        "note": exported_note(repo, source),
    }


def _last_month_spending(repo: SQLiteRepository, today: date) -> Optional[dict]:
    last_month = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    return next((m for m in recent_spending(repo, today) if m["month"] == last_month), None)


def _not_connected(repo: SQLiteRepository, sources: dict[str, dict]) -> list[dict]:
    shown = {word for key, info in sources.items() for word in re.findall(r"[a-z0-9]+", f"{key} {info['label']}".lower())}
    rows = [{"key": e["key"], "label": e["label"], "kind": e["kind"], "what_fills_it": e["what_fills_it"], "note": None}
            for e in EXPECTED_HOLDINGS if e["match"] not in shown]
    read_wallets = {line["label"] for line in _wallet_lines(repo)}
    read_exchanges = {key for key, info in sources.items() if info["total_chf"] is not None}
    for place in repo.list_crypto_places():
        read = place["name"] in read_wallets or (place["kind"] == "exchange" and place["key"] in read_exchanges)
        if place["holding"] == "held_unmeasured" and not read:
            rows.append({"key": f"place-{place['key']}", "label": place["name"], "kind": place["kind"],
                         "what_fills_it": "No reader exists for this " + place["kind"] + " yet.",
                         "note": "Access lost." if place["access"] == "lost" else None})
    return rows


def _expenses(repo: SQLiteRepository) -> dict:
    items = repo.list_fixed_costs()
    return {"items": items, "per_month_chf": round(sum(i["per_month_chf"] for i in items), 2) if items else None}


def _coverage(income: Optional[float], spending: Optional[float]) -> dict:
    if income is None or spending is None:
        return {"pct": None, "gap_chf": None}
    pct = round(income / spending * 100, 1) if spending > 0 else None
    return {"pct": pct, "gap_chf": round(max(spending - income, 0.0), 2)}


def build_overview(repo: SQLiteRepository, sources: dict[str, dict], total_chf: float, today: date) -> dict:
    holdings = [(key, info) for key, info in sources.items()
                if (info["total_chf"] or 0.0) >= 0 and (key != WALLETS or _wallet_lines(repo))]
    assets = [_asset(key, info, repo, today) for key, info in holdings]
    debts = [{"source": key, "label": info["label"], "owed_chf": round(-info["total_chf"], 2)}
             for key, info in sources.items() if (info["total_chf"] or 0.0) < 0]
    not_connected = _not_connected(repo, sources)

    known = [a["income"]["per_month_chf"] for a in assets if a["income"]]
    left_out = [a["label"] for a in assets if not a["income"]] + [n["label"] for n in not_connected]
    income_chf = round(sum(known), 2) if known else None
    month = _last_month_spending(repo, today)
    spending_chf = month["total_chf"] if month else None
    expenses = _expenses(repo)
    costs_chf = expenses["per_month_chf"]

    return {
        "as_of": today.isoformat(),
        "total_chf": total_chf,
        "assets_chf": round(sum(a["value_chf"] or 0.0 for a in assets), 2),
        "debts_chf": round(sum(d["owed_chf"] for d in debts), 2),
        "assets": assets,
        "not_connected": not_connected,
        "liabilities": {"debts": debts},
        "expenses": expenses,
        "passive_income": {"per_month_chf": income_chf, "complete": not left_out, "left_out": left_out},
        "spending": {"per_month_chf": spending_chf, "month": month["month"] if month else None},
        "coverage": _coverage(income_chf, spending_chf if costs_chf is None else costs_chf),
    }
