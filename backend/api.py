from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import date as date_type
from datetime import datetime, timezone
from typing import Annotated, Optional

from pathlib import Path

import mimetypes
from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from .coins import coin_pnl, coin_positions
from .config import load_config
from .crypto_holdings import crypto_holdings
from .csv_source.neon import archive_csv, parse_neon_csv
from .database import HIDDEN_SOURCES, LIQUIDITY_BUCKET, SQLiteRepository
from .freshness import LABELS, NOTES, STALE_AFTER_DAYS, source_freshness
from .fixed_costs import validate_cost
from .fx import RateMissing
from .fx import convert as fx_convert
from .fx import convert_to_chf
from .history.reconstruct import MarketPrices
from .overview import build_overview, exported_note
from .place_profit import place_profits
from .returns import account_returns
from .snapshots import account_classes, monthly_history, record_snapshot
from .stock_logos import find_logos
from .stocks import Account, account_pnl, load_account, put_in, stock_pnl, stock_positions
from .spending import recent_spending
from .sync.engine import run_sync_all, shown_failure_reason
from .trading import trading_places
from .wallet_cost import wallet_costs

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    config = load_config()
    repository = SQLiteRepository(config.database_file)
    repository.initialise_schema()
    app.state.repository = repository
    app.state.stock_logos = config.stock_logos
    yield
    repository.close()


app = FastAPI(lifespan=lifespan, title="finance_dash backend", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RateMissing)
async def no_exchange_rate(request: Request, exc: RateMissing) -> JSONResponse:
    """An amount that cannot be converted is neither saved nor shown: the page says which rate is missing."""
    return JSONResponse(status_code=503, content={"detail": f"Not converted, {exc}. Try again later."})


def get_repository() -> SQLiteRepository:
    return app.state.repository


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


class HoldingInput(BaseModel):
    value_chf: float
    label: str | None = None


class SettingInput(BaseModel):
    value: str

class HoldingUpdateInput(BaseModel):
    value_chf: float


class ManualHoldingInput(BaseModel):
    label: str
    asset_class: str
    amount: float
    currency: str = "CHF"


def _slugify(text: str) -> str:
    return "_".join(text.lower().split())


class CashWithdrawalInput(BaseModel):
    amount_chf: float
    date: date_type
    note: str | None = None


class FixedCostInput(BaseModel):
    name: str
    per_month_chf: float


def _today() -> date_type:
    return datetime.now(timezone.utc).date()


def _class_totals(sources: dict[str, dict]) -> dict[str, float]:
    """Each asset class the shown accounts hold, with its total: an account counts whole under its class."""
    totals: dict[str, float] = {}
    for info in sources.values():
        totals[info["asset_class"]] = totals.get(info["asset_class"], 0.0) + (info["total_chf"] or 0.0)
    return totals


def _class_views(repo: SQLiteRepository, sources: dict[str, dict], today: date_type) -> list[dict]:
    """Each asset class the shown accounts hold: its total, change since last month, curve and gaps.

    An account counts whole under its class (`account_classes`), so a class's total is the sum of its
    accounts. Classes come in the fixed order of `LIQUIDITY_BUCKET`.
    """
    totals = _class_totals(sources)
    views = []
    for asset_class in sorted(totals, key=lambda c: (list(LIQUIDITY_BUCKET).index(c) if c in LIQUIDITY_BUCKET
                                                     else len(LIQUIDITY_BUCKET), c)):
        total = round(totals[asset_class], 2)
        history = monthly_history(repo, total, today, asset_class=asset_class)
        views.append({
            "asset_class": asset_class,
            "total_chf": total,
            "change_since_last_month": history["change_since_last_month"],
            "history": history["months"],
            "history_gaps": [{**g, "label": LABELS.get(g["source"], g["source"])} for g in history["gaps"]],
        })
    return views


def _source_infos(repo: SQLiteRepository, agg: dict, today: date_type) -> dict[str, dict]:
    """Each shown source: its freshness, its total, its latest sync and its asset class."""
    class_of = account_classes(repo)
    sources: dict[str, dict] = {}
    for entry in source_freshness(repo, today):
        info = agg["sources"].get(entry["source"])
        last_log = repo.get_last_sync_log(entry["source"])
        failed = bool(last_log and last_log["status"] == "error")
        sources[entry["source"]] = {
            **entry,
            "total_chf": info["total_chf"] if info else None,
            "last_updated": info["last_updated"] if info else None,
            "last_sync": last_log["started_at"] if last_log else None,
            "sync_error": failed,
            "sync_message": shown_failure_reason(last_log["message"]) if failed else None,
            "note": exported_note(repo, entry["source"]) or NOTES.get(entry["source"]),
            "asset_class": class_of(entry["source"]),
        }
    return sources


@app.get("/dashboard")
def dashboard(repo: Annotated[SQLiteRepository, Depends(get_repository)], currency: str = "CHF") -> dict:
    agg = repo.get_aggregate_holdings(exclude=HIDDEN_SOURCES)
    today = _today()
    history = monthly_history(repo, agg["total_chf"], today)
    sources = _source_infos(repo, agg, today)

    payload = {
        "total_chf": agg["total_chf"],
        "buckets": agg["buckets"],
        "change_since_last_month": history["change_since_last_month"],
        "history": history["months"],
        "history_gaps": [{**g, "label": LABELS.get(g["source"], g["source"])} for g in history["gaps"]],
        "classes": _class_views(repo, sources, today),
        "spending": recent_spending(repo, today),
        "sources": sources,
        "stale_after_days": STALE_AFTER_DAYS,
        "last_sync_at": repo.get_last_good_sync_run(),
    }

    target = currency.upper()
    if target != "CHF":
        def conv(amount):
            return None if amount is None else fx_convert(repo, amount, target)["amount"]

        rate = fx_convert(repo, 1.0, target)
        payload["_fx"] = {"rate": rate["rate"], "stale": rate["stale"], "currency": target}
        payload["total_chf"] = conv(agg["total_chf"])
        payload["buckets"] = {k: conv(v) for k, v in agg["buckets"].items()}
        for view in payload["classes"]:
            view["total_chf"] = conv(view["total_chf"])
        for view in [payload, *payload["classes"]]:
            if view["change_since_last_month"]:
                view["change_since_last_month"]["amount_chf"] = conv(view["change_since_last_month"]["amount_chf"])
            for point in view["history"]:
                point["total_chf"] = conv(point["total_chf"])
        for month in payload["spending"]:
            month["total_chf"], month["cash_chf"] = conv(month["total_chf"]), conv(month["cash_chf"])
        for src in sources.values():
            src["total_chf"] = conv(src["total_chf"])

    return payload


def _convert_chf_amounts(value, rate: float):
    """`value` with every number under a key ending in `_chf` multiplied by `rate`."""
    if isinstance(value, dict):
        return {k: round(v * rate, 2) if k.endswith("_chf") and isinstance(v, (int, float)) and not isinstance(v, bool)
                else _convert_chf_amounts(v, rate) for k, v in value.items()}
    if isinstance(value, list):
        return [_convert_chf_amounts(v, rate) for v in value]
    return value


def _in_currency(repo: SQLiteRepository, payload: dict, currency: str) -> dict:
    """`payload` with its CHF amounts in `currency`, and the rate used, unless that is CHF."""
    target = currency.upper()
    if target == "CHF":
        return payload
    rate = fx_convert(repo, 1.0, target)
    return {**_convert_chf_amounts(payload, rate["rate"]),
            "_fx": {"rate": rate["rate"], "stale": rate["stale"], "currency": target}}


@app.get("/overview")
def overview(repo: Annotated[SQLiteRepository, Depends(get_repository)], currency: str = "CHF") -> dict:
    """The money the Rich Dad Poor Dad way: assets and what they pay, what goes out, how far one covers the other."""
    agg = repo.get_aggregate_holdings(exclude=HIDDEN_SOURCES)
    today = _today()
    return _in_currency(repo, build_overview(repo, _source_infos(repo, agg, today), agg["total_chf"], today), currency)


@app.get("/returns")
def returns(repo: Annotated[SQLiteRepository, Depends(get_repository)], currency: str = "CHF") -> dict:
    """Each account's money put in, value, gain and return, and the return over the accounts whose put in is known."""
    today = _today()
    sources = _source_infos(repo, repo.get_aggregate_holdings(exclude=HIDDEN_SOURCES), today)
    return _in_currency(repo, account_returns(repo, sources, MarketPrices(repo), today), currency)


@app.get("/coins")
def coins(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """Every Binance coin held now: quantity, worth and cost in CHF, and how it got there.

    `crypto_chf` is the whole of the crypto, Binance and every other account counted under crypto,
    the same figure as the dashboard's crypto class.
    """
    balances = repo.list_coin_balances()
    histories = repo.list_coin_history()
    sources = _source_infos(repo, repo.get_aggregate_holdings(exclude=HIDDEN_SOURCES), _today())
    return {
        "crypto_chf": round(_class_totals(sources).get("crypto", 0.0), 2),
        "coins": coin_positions(balances, histories),
        "synced_at": max((b["synced_at"] for b in balances), default=None),
        "rebuilt_at": max((h["rebuilt_at"] for h in histories), default=None),
    }


@app.get("/crypto/holdings")
def crypto_holdings_view(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """Every coin held once, over every exchange and wallet that holds it, with its worth and the cost known of it;
    the lines not split by coin; and every place. The coins and those lines add up to `crypto_chf`."""
    return crypto_holdings(repo)


@app.get("/crypto/places")
def crypto_places(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """The wallets and exchange accounts (other than Binance) the owner confirmed as theirs."""
    return {"places": repo.list_crypto_places()}


@app.get("/crypto/places/profit")
def crypto_places_profit(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """Put in, worth and profit of each exchange place with stored deposits and withdrawals, in CHF."""
    return place_profits(repo, MarketPrices(repo))


@app.get("/crypto/wallets")
def crypto_wallets(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """Each Bitcoin wallet read: its worth, and the cost and profit of the coins Binance sent it, in CHF."""
    return wallet_costs(repo)


@app.get("/trading/accounts")
def trading_accounts(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """Each trading account: what was put in, what its trading made and how, by month and by instrument."""
    return trading_places(repo)


@app.get("/coins/{asset}/pnl")
def coin_profit_and_loss(asset: str, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """What one coin held now was worth minus what it cost, at each past month end and today, in CHF."""
    balance = next((b for b in repo.list_coin_balances() if b["asset"] == asset.upper()), None)
    if balance is None:
        raise HTTPException(404, f"No {asset.upper()} held")
    position = coin_positions([balance], repo.list_coin_history())[0]
    return coin_pnl(position, repo.list_coin_months(balance["asset"]), balance["synced_at"])


def _ibkr_account(repo: SQLiteRepository) -> Account:
    return load_account(repo, MarketPrices(repo))


def _ibkr_worth(repo: SQLiteRepository) -> Optional[float]:
    values = [h["value_chf"] for h in repo.list_holdings() if h["source"] == "ibkr"]
    return round(sum(values), 2) if values else None


@app.get("/stocks/holdings")
def stocks(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """The IBKR account (worth, money put in, cash) and every stock in it: quantity, worth and cost in CHF."""
    positions = repo.list_stock_positions()
    account = _ibkr_account(repo)
    worth = _ibkr_worth(repo)
    held = round(sum(p["worth_chf"] for p in positions), 2)
    money_put_in = put_in(account)
    logos = find_logos(app.state.stock_logos, positions)
    listed = [{**stock, "has_logo": stock["conid"] in logos} for stock in stock_positions(positions, account)]
    return {
        "account": {"worth_chf": worth, "put_in_chf": money_put_in,
                    "cash_chf": None if worth is None else round(worth - held, 2)},
        "stocks": listed,
        "synced_at": max((p["synced_at"] for p in positions), default=None),
        "unanswered": account.unanswered,
    }


@app.get("/stocks/pnl")
def stocks_profit_and_loss(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """The IBKR account's worth minus the money put in, at each past month end and today, in CHF."""
    worth = _ibkr_worth(repo)
    if worth is None:
        raise HTTPException(404, "No IBKR account synced")
    synced_at = max(h["last_updated"] for h in repo.list_holdings() if h["source"] == "ibkr")
    account = _ibkr_account(repo)
    line = account_pnl(account, worth, synced_at, _today())
    return {**line, "unanswered": account.unanswered}


@app.get("/stocks/{symbol}/pnl")
def stock_profit_and_loss(symbol: str, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """What one IBKR stock was worth minus what it cost, at each past month end and today, in CHF."""
    held = next((p for p in repo.list_stock_positions() if p["symbol"] == symbol.upper()), None)
    if held is None:
        raise HTTPException(404, f"No {symbol.upper()} held")
    account = _ibkr_account(repo)
    position = stock_positions([held], account)[0]
    line = stock_pnl(position, account, held["synced_at"], _today())
    return {**line, "unanswered": account.unanswered}


@app.get("/stocks/{symbol}/logo")
def stock_logo(symbol: str, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> FileResponse:
    """One held stock's logo, from the files on this machine (`backend.stock_logos`)."""
    held = [p for p in repo.list_stock_positions() if p["symbol"] == symbol.upper()][:1]
    file = next(iter(find_logos(app.state.stock_logos, held).values()), None)
    if file is None:
        raise HTTPException(404, f"No logo for {symbol.upper()}")
    # The files come from outside: opened on its own, an SVG must not run a script as this app.
    return FileResponse(file, headers={"Cache-Control": "max-age=86400", "X-Content-Type-Options": "nosniff",
                                       "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})


@app.get("/freshness")
def freshness(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """Which shown sources are older than the stale threshold, and what to do about them."""
    entries = source_freshness(repo, _today())
    stale = [e for e in entries if e["stale"]]
    return {
        "stale_after_days": STALE_AFTER_DAYS,
        "sources": entries,
        "stale": [e["source"] for e in stale],
        "actions": [e["action"] for e in stale],
    }


@app.post("/cash-withdrawals")
def add_cash_withdrawal(body: CashWithdrawalInput, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    if body.amount_chf <= 0:
        raise HTTPException(400, "Amount must be greater than zero")
    note = (body.note or "").strip() or None
    return {"withdrawal": repo.add_cash_withdrawal(body.date.isoformat(), round(body.amount_chf, 2), note)}


@app.get("/cash-withdrawals")
def list_cash_withdrawals(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    return {"withdrawals": repo.list_cash_withdrawals()}


@app.delete("/cash-withdrawals/{withdrawal_id}")
def delete_cash_withdrawal(withdrawal_id: int, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    if not repo.delete_cash_withdrawal(withdrawal_id):
        raise HTTPException(404, "Cash withdrawal not found")
    return {"deleted": withdrawal_id}


def _valid_fixed_cost(body: FixedCostInput) -> tuple[str, float]:
    try:
        return validate_cost(body.name, body.per_month_chf)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/fixed-costs")
def list_fixed_costs(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    """The monthly costs the owner typed in, in CHF."""
    return {"fixed_costs": repo.list_fixed_costs()}


@app.post("/fixed-costs")
def add_fixed_cost(body: FixedCostInput, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    return {"fixed_cost": repo.add_fixed_cost(*_valid_fixed_cost(body))}


@app.put("/fixed-costs/{cost_id}")
def update_fixed_cost(cost_id: int, body: FixedCostInput, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    cost = repo.update_fixed_cost(cost_id, *_valid_fixed_cost(body))
    if cost is None:
        raise HTTPException(404, "Fixed cost not found")
    return {"fixed_cost": cost}


@app.delete("/fixed-costs/{cost_id}")
def delete_fixed_cost(cost_id: int, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    if not repo.delete_fixed_cost(cost_id):
        raise HTTPException(404, "Fixed cost not found")
    return {"deleted": cost_id}


@app.get("/sync/all")
@app.post("/sync/all")
def sync_all(repo: Annotated[SQLiteRepository, Depends(get_repository)], response: Response) -> dict:
    """502 when every configured source failed, so whatever runs the sync sees it failed and can retry."""
    result = run_sync_all(repo)
    if result["error"] and not result["ok"]:
        response.status_code = 502
    return result


@app.post("/holdings/finpension")
def upsert_finpension_holding(body: HoldingInput, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    holding = repo.upsert_holding(
        source="finpension",
        source_type="manual",
        asset_class="pension",
        value_chf=body.value_chf,
        label=body.label,
    )
    record_snapshot(repo)
    return {"holding": holding}


@app.post("/holdings/neon/upload")
async def upload_neon_csv(
    file: Annotated[UploadFile, File()],
    repo: Annotated[SQLiteRepository, Depends(get_repository)],
) -> dict:
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(400, "Only .csv files are accepted")

    content = await file.read()
    if not content:
        raise HTTPException(400, "Uploaded file is empty")

    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(400, "File too large (max 10 MB)")

    try:
        rows = parse_neon_csv(content)
    except Exception as exc:
        raise HTTPException(400, str(exc))

    if not rows:
        raise HTTPException(400, "CSV contains no valid transaction rows")

    config = load_config()
    archive_csv(config.project_root, content)

    imported = repo.import_neon_transactions(content, file.filename, rows)

    balance = repo.recompute_neon_balance(*repo.get_neon_anchor())

    holding = repo.upsert_holding(
        source="neon",
        source_type="csv",
        asset_class="cash",
        value_chf=balance,
        label="Neon",
    )
    record_snapshot(repo)

    return {
        "balance": balance,
        "transactions_parsed": imported,
        "total_transactions": repo.get_neon_transaction_count(),
        "holding": holding,
    }


@app.post("/holdings/neon/recompute")
def recompute_neon_holding(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    balance = repo.recompute_neon_balance(*repo.get_neon_anchor())

    holding = repo.upsert_holding(
        source="neon",
        source_type="csv",
        asset_class="cash",
        value_chf=balance,
        label="Neon",
    )
    record_snapshot(repo)

    return {
        "balance": balance,
        "total_transactions": repo.get_neon_transaction_count(),
        "holding": holding,
    }


@app.get("/settings/{key}")
def get_setting(key: str, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    value = repo.get_setting(key)
    return {"key": key, "value": value}


@app.put("/settings/{key}")
def put_setting(key: str, body: SettingInput, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    repo.set_setting(key, body.value)

    if key in ("neon_anchor_date", "neon_anchor_amount"):
        balance = repo.recompute_neon_balance(*repo.get_neon_anchor())
        repo.upsert_holding(
            source="neon",
            source_type="csv",
            asset_class="cash",
            value_chf=balance,
            label="Neon",
        )
        record_snapshot(repo)

    return {"key": key, "value": body.value}


@app.post("/holdings")
def add_manual_holding(body: ManualHoldingInput, repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    label = body.label.strip()
    if not label:
        raise HTTPException(400, "Label is required")
    if body.asset_class not in LIQUIDITY_BUCKET:
        raise HTTPException(400, f"Unknown asset_class '{body.asset_class}'")

    if _slugify(label) in HIDDEN_SOURCES:
        raise HTTPException(400, f"'{label}' is not shown on the dashboard; it returns once it syncs automatically")

    conv = convert_to_chf(repo, body.amount, body.currency)
    holding = repo.upsert_holding(
        source=_slugify(label),
        source_type="manual",
        asset_class=body.asset_class,
        value_chf=conv["amount_chf"],
        label=label,
        native_amount=body.amount,
        native_currency=conv["currency"],
    )
    record_snapshot(repo)
    return {"holding": holding, "fx": {"rate": conv["rate"], "stale": conv["stale"], "currency": conv["currency"]}}


@app.get("/holdings")
def list_holdings(repo: Annotated[SQLiteRepository, Depends(get_repository)]) -> dict:
    return {"holdings": [h for h in repo.list_holdings() if h["source"] not in HIDDEN_SOURCES]}


@app.put("/holdings/{holding_id}")
def update_holding_value(
    holding_id: int,
    body: HoldingUpdateInput,
    repo: Annotated[SQLiteRepository, Depends(get_repository)],
) -> dict:
    existing = repo.get_holding(holding_id)
    if existing is None:
        raise HTTPException(404, "Holding not found")
    native_amount = None
    if existing["source_type"] == "manual" and existing["native_currency"]:
        native_amount = fx_convert(repo, body.value_chf, existing["native_currency"])["amount"]
    holding = repo.update_holding_value(holding_id, body.value_chf, native_amount)
    record_snapshot(repo)
    return {"holding": holding}


FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
# The app's page names its hashed script files, so a browser must ask again before reusing it: an
# ordinary reload then shows a new version. The hashed files themselves never change under one name.
REVALIDATE = {"Cache-Control": "no-cache"}


@app.exception_handler(404)
async def serve_spa(request: Request, exc):
    """Serve the built frontend for anything the API does not answer.

    Static files are served as-is. A browser navigation (GET asking for HTML) to any
    other path gets index.html so client routes like /settings survive a refresh or a
    direct link. API clients (fetch sends no text/html Accept) keep the JSON 404.
    """
    not_found = JSONResponse(status_code=404, content={"detail": getattr(exc, "detail", None) or "Not Found"})
    dist = FRONTEND_DIST.resolve()
    if request.method != "GET" or not dist.is_dir():
        return not_found
    file_path = (dist / request.url.path.lstrip("/")).resolve()
    if file_path.is_file() and file_path.is_relative_to(dist):
        content_type, _ = mimetypes.guess_type(str(file_path))
        return FileResponse(str(file_path), media_type=content_type,
                            headers=REVALIDATE if file_path.name == "index.html" else None)
    if request.url.path == "/" or "text/html" in request.headers.get("accept", ""):
        return FileResponse(str(dist / "index.html"), headers=REVALIDATE)
    return not_found
