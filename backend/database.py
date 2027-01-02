from __future__ import annotations

import functools
import hashlib
import inspect
import sqlite3
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Collection
from typing import Optional


LIQUIDITY_BUCKET: dict[str, str] = {
    "cash": "available",
    "crypto": "invested",
    "stock": "invested",
    "etf": "invested",
    "pension": "locked",
    "real_estate": "locked",
    "loan": "locked",
    "other": "locked",
}

# Sources that cannot arrive automatically: their stored rows are kept, but they are neither
# counted nor shown. A source leaves this set once it syncs on its own.
HIDDEN_SOURCES = frozenset({"neon", "finpension"})

# What a stored gap (`history_gaps.kind`) says about the months it covers.
UNKNOWN = "unknown"  # the account's value is not known: left out of those months
PARTLY_UNEXPLAINED = "partly_unexplained"  # counted, but part of it the stored activity does not explain

# The asset class of a source that holds nothing yet, or no longer: what its holdings always are.
SOURCE_CLASS: dict[str, str] = {
    "binance": "crypto",
    "bitget": "crypto",
    "bybit": "crypto",
    "kucoin": "crypto",
    "okx": "crypto",
    "mexc": "crypto",
    "blofin": "crypto",
    "coinex": "crypto",
    "crypto-com": "crypto",
    "swissborg": "crypto",
    "wise": "cash",
    "neon": "cash",
    "ibkr": "stock",
    "bitcoin_wallets": "crypto",
    "finpension": "pension",
    "capital_com": "crypto",
}


def _one_call_at_a_time(cls: type) -> type:
    """Make every method of `cls` hold the instance's `_lock` while it runs.

    The app serves requests from several threads over one connection. Statements from two threads
    interleaved on it fail or read each other's rows, and a read in the middle of another thread's
    transaction sees that write half done. Holding the lock for the whole method makes each call
    see the database before or after another call, never during it.
    """
    for name, member in list(vars(cls).items()):
        if inspect.isfunction(member) and name != "__init__":
            setattr(cls, name, _holding_lock(member))
    return cls


def _holding_lock(method):
    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return locked


@_one_call_at_a_time
class SQLiteRepository:
    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(database_path, detect_types=sqlite3.PARSE_DECLTYPES, check_same_thread=False)
        self._connection.execute("PRAGMA foreign_keys = ON;")
        self._connection.row_factory = sqlite3.Row

    def close(self) -> None:
        self._connection.close()

    def initialise_schema(self) -> None:
        cursor = self._connection.cursor()
        cursor.executescript("""
            CREATE TABLE IF NOT EXISTS holdings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                source_type TEXT NOT NULL DEFAULT 'manual',
                asset_class TEXT NOT NULL,
                value_chf REAL NOT NULL,
                label TEXT,
                native_amount REAL,
                native_currency TEXT,
                last_updated TEXT NOT NULL,
                UNIQUE(source, source_type, label)
            );

            CREATE TABLE IF NOT EXISTS nw_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'total',
                total_chf REAL NOT NULL,
                available_chf REAL NOT NULL,
                invested_chf REAL NOT NULL,
                locked_chf REAL NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(snapshot_date, source)
            );

            CREATE TABLE IF NOT EXISTS fx_rates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                base TEXT NOT NULL,
                quote TEXT NOT NULL,
                valuation_date TEXT NOT NULL,
                rate REAL NOT NULL,
                source TEXT NOT NULL DEFAULT 'manual',
                UNIQUE(base, quote, valuation_date, source)
            );

            CREATE TABLE IF NOT EXISTS sync_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT,
                started_at TEXT NOT NULL,
                finished_at TEXT
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS neon_uploads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_hash TEXT NOT NULL UNIQUE,
                filename TEXT NOT NULL,
                uploaded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS neon_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                amount REAL NOT NULL,
                upload_id INTEGER NOT NULL REFERENCES neon_uploads(id)
            );

            CREATE INDEX IF NOT EXISTS idx_neon_transactions_date ON neon_transactions(date);

            CREATE TABLE IF NOT EXISTS wise_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reference_number TEXT NOT NULL,
                currency TEXT NOT NULL,
                date TEXT NOT NULL,
                amount REAL NOT NULL,
                amount_chf REAL NOT NULL,
                detail_type TEXT,
                description TEXT,
                UNIQUE(reference_number, currency)
            );

            CREATE INDEX IF NOT EXISTS idx_wise_transactions_date ON wise_transactions(date);

            CREATE TABLE IF NOT EXISTS history_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                dataset TEXT NOT NULL,
                record_id TEXT NOT NULL,
                occurred_at TEXT,
                payload TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                trading INTEGER NOT NULL DEFAULT 0,
                UNIQUE(source, dataset, record_id)
            );

            CREATE INDEX IF NOT EXISTS idx_history_records_occurred ON history_records(source, dataset, occurred_at);

            CREATE TABLE IF NOT EXISTS history_cursors (
                key TEXT PRIMARY KEY,
                position TEXT,
                status TEXT NOT NULL DEFAULT 'ok',
                note TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS history_gaps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                start_date TEXT,
                end_date TEXT,
                reason TEXT NOT NULL,
                -- unknown: the months it covers leave the account out; partly_unexplained: counted, but not all explained
                kind TEXT NOT NULL DEFAULT 'unknown'
            );

            -- Each coin held now (Binance Spot and Earn), replaced by every sync.
            CREATE TABLE IF NOT EXISTS coin_balances (
                asset TEXT PRIMARY KEY,
                quantity REAL NOT NULL,
                value_chf REAL,
                synced_at TEXT NOT NULL
            );

            -- Each coin's story from the stored history, replaced by every rebuild (backend.coins).
            CREATE TABLE IF NOT EXISTS coin_history (
                asset TEXT PRIMARY KEY,
                quantity REAL NOT NULL,
                cost_chf REAL NOT NULL,
                flows TEXT NOT NULL,
                rebuilt_at TEXT NOT NULL
            );

            -- Each coin at every month end of its history: what was held, what it cost, what it was
            -- worth (NULL: no price that month). Replaced with coin_history (backend.coins).
            CREATE TABLE IF NOT EXISTS coin_months (
                asset TEXT NOT NULL,
                month TEXT NOT NULL,
                quantity REAL NOT NULL,
                cost_chf REAL NOT NULL,
                worth_chf REAL,
                PRIMARY KEY (asset, month)
            );

            -- What each Binance crypto withdrawal (by Binance's id) took out of Binance's cost, in CHF, and the
            -- quantity of what left (fee included) that cost was for. Replaced with coin_history
            -- (backend.coins); a Bitcoin wallet's cost (backend.wallet_cost).
            CREATE TABLE IF NOT EXISTS coin_withdrawals (
                withdrawal_id TEXT PRIMARY KEY,
                quantity REAL NOT NULL,
                cost_chf REAL NOT NULL
            );

            -- What each coin held at a place other than Binance cost, by place (its source) and coin: the quantity
            -- held, the part of it whose cost is known, and that cost in CHF. Replaced per place (backend.place_cost).
            CREATE TABLE IF NOT EXISTS place_coin_costs (
                source TEXT NOT NULL,
                coin TEXT NOT NULL,
                quantity REAL NOT NULL,
                costed_quantity REAL NOT NULL,
                cost_chf REAL NOT NULL,
                PRIMARY KEY (source, coin)
            );

            -- Each IBKR stock held now (Open Positions), replaced by every sync. Worth in CHF.
            CREATE TABLE IF NOT EXISTS stock_positions (
                conid TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                currency TEXT NOT NULL,
                quantity REAL NOT NULL,
                worth_chf REAL NOT NULL,
                synced_at TEXT NOT NULL
            );

            -- Wallets and exchange accounts the owner confirmed as theirs (backend.crypto_places).
            CREATE TABLE IF NOT EXISTS crypto_places (
                key TEXT PRIMARY KEY,
                kind TEXT NOT NULL CHECK (kind IN ('wallet', 'exchange')),
                name TEXT NOT NULL,
                access TEXT NOT NULL CHECK (access IN ('open', 'lost')),
                holding TEXT NOT NULL CHECK (holding IN ('held_unmeasured', 'empty', 'negligible')),
                note TEXT,
                confirmed_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS crypto_place_addresses (
                place_key TEXT NOT NULL REFERENCES crypto_places(key) ON DELETE CASCADE,
                chain TEXT NOT NULL,
                address TEXT NOT NULL,
                PRIMARY KEY (place_key, chain, address)
            );

            -- A transfer sent to a place, and whether the place credited it.
            CREATE TABLE IF NOT EXISTS crypto_place_credits (
                place_key TEXT NOT NULL REFERENCES crypto_places(key) ON DELETE CASCADE,
                transfer TEXT NOT NULL,
                coin TEXT NOT NULL,
                amount REAL NOT NULL,
                credited INTEGER NOT NULL,
                PRIMARY KEY (place_key, transfer)
            );

            CREATE TABLE IF NOT EXISTS cash_withdrawals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                amount_chf REAL NOT NULL,
                note TEXT,
                created_at TEXT NOT NULL
            );

            -- What the owner types in as a monthly fixed cost (backend.fixed_costs).
            CREATE TABLE IF NOT EXISTS fixed_costs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                per_month_chf REAL NOT NULL
            );
        """)
        self._migrate_holdings_native_columns(cursor)
        self._migrate_neon_transaction_columns(cursor)
        self._migrate_snapshot_columns(cursor)
        self._migrate_history_record_columns(cursor)
        self._migrate_history_gap_columns(cursor)
        self._migrate_crypto_place_answers(cursor)
        self._connection.commit()

    def _migrate_holdings_native_columns(self, cursor: sqlite3.Cursor) -> None:
        """Add native_amount/native_currency to pre-existing holdings tables (SQLite has no ADD COLUMN IF NOT EXISTS)."""
        existing = {row["name"] for row in cursor.execute("PRAGMA table_info(holdings)").fetchall()}
        if "native_amount" not in existing:
            cursor.execute("ALTER TABLE holdings ADD COLUMN native_amount REAL")
        if "native_currency" not in existing:
            cursor.execute("ALTER TABLE holdings ADD COLUMN native_currency TEXT")

    def _migrate_neon_transaction_columns(self, cursor: sqlite3.Cursor) -> None:
        """Keep the Spaces flag so pocket moves inside Neon are not counted as spending."""
        existing = {row["name"] for row in cursor.execute("PRAGMA table_info(neon_transactions)").fetchall()}
        if "is_space" not in existing:
            cursor.execute("ALTER TABLE neon_transactions ADD COLUMN is_space INTEGER NOT NULL DEFAULT 0")

    def _migrate_snapshot_columns(self, cursor: sqlite3.Cursor) -> None:
        """Tell reconstructed points (rebuilt from past activity) from snapshots the app recorded."""
        existing = {row["name"] for row in cursor.execute("PRAGMA table_info(nw_snapshots)").fetchall()}
        if "reconstructed" not in existing:
            cursor.execute("ALTER TABLE nw_snapshots ADD COLUMN reconstructed INTEGER NOT NULL DEFAULT 0")
        # The account's asset class on that day. Rows written before it existed hold NULL.
        if "asset_class" not in existing:
            cursor.execute("ALTER TABLE nw_snapshots ADD COLUMN asset_class TEXT")

    def _migrate_history_record_columns(self, cursor: sqlite3.Cursor) -> None:
        """Flag the records that are trading (every movement of a trading account), so a page can pick them out."""
        existing = {row["name"] for row in cursor.execute("PRAGMA table_info(history_records)").fetchall()}
        if "trading" not in existing:
            cursor.execute("ALTER TABLE history_records ADD COLUMN trading INTEGER NOT NULL DEFAULT 0")

    def _migrate_history_gap_columns(self, cursor: sqlite3.Cursor) -> None:
        """Tell a stretch whose value is unknown from one counted but partly unexplained."""
        existing = {row["name"] for row in cursor.execute("PRAGMA table_info(history_gaps)").fetchall()}
        if "kind" not in existing:
            cursor.execute("ALTER TABLE history_gaps ADD COLUMN kind TEXT NOT NULL DEFAULT 'unknown'")

    def _migrate_crypto_place_answers(self, cursor: sqlite3.Cursor) -> None:
        """Let a place's holding be `negligible`. SQLite cannot change a CHECK, so the table is copied into a new one;
        foreign keys are off meanwhile, or dropping the old one would drop every place's addresses and credits."""
        table = cursor.execute("SELECT sql FROM sqlite_master WHERE name = 'crypto_places'").fetchone()["sql"]
        if "'negligible'" in table:
            return
        widened = (table.replace("crypto_places", "crypto_places_widened", 1)
                   .replace("'held_unmeasured', 'empty'", "'held_unmeasured', 'empty', 'negligible'"))
        cursor.executescript(f"""
            PRAGMA foreign_keys = OFF;
            BEGIN;
            {widened};
            INSERT INTO crypto_places_widened SELECT * FROM crypto_places;
            DROP TABLE crypto_places;
            ALTER TABLE crypto_places_widened RENAME TO crypto_places;
            COMMIT;
            PRAGMA foreign_keys = ON;
        """)

    def upsert_holding(self, source: str, source_type: str, asset_class: str, value_chf: float,
                       label: Optional[str] = None, native_amount: Optional[float] = None,
                       native_currency: Optional[str] = None) -> dict:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        label = label or ""
        cursor = self._connection.cursor()
        cursor.execute("""
            INSERT INTO holdings (source, source_type, asset_class, value_chf, label, native_amount, native_currency, last_updated)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, source_type, label) DO UPDATE SET
                asset_class = excluded.asset_class,
                value_chf = excluded.value_chf,
                native_amount = excluded.native_amount,
                native_currency = excluded.native_currency,
                last_updated = excluded.last_updated
        """, (source, source_type, asset_class, value_chf, label, native_amount, native_currency, now))
        self._connection.commit()
        row = cursor.execute(
            "SELECT * FROM holdings WHERE source = ? AND source_type = ? AND label = ?",
            (source, source_type, label),
        ).fetchone()
        return dict(row)

    def list_holdings(self) -> list[dict]:
        cursor = self._connection.cursor()
        rows = cursor.execute("SELECT * FROM holdings ORDER BY last_updated DESC").fetchall()
        return [dict(r) for r in rows]

    def get_holding(self, holding_id: int) -> Optional[dict]:
        row = self._connection.execute(
            "SELECT * FROM holdings WHERE id = ?", (holding_id,)
        ).fetchone()
        return dict(row) if row else None

    def update_holding_value(self, holding_id: int, value_chf: float,
                             native_amount: Optional[float] = None) -> Optional[dict]:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cursor = self._connection.cursor()
        cursor.execute(
            "UPDATE holdings SET value_chf = ?, native_amount = COALESCE(?, native_amount), last_updated = ? WHERE id = ?",
            (value_chf, native_amount, now, holding_id),
        )
        if cursor.rowcount == 0:
            return None
        self._connection.commit()
        row = cursor.execute("SELECT * FROM holdings WHERE id = ?", (holding_id,)).fetchone()
        return dict(row)

    def replace_source_holdings(self, source: str, source_type: str, holdings: list[dict]) -> list[dict]:
        """Make `holdings` the complete set of lines for an automatic source.

        Lines the source no longer reports (an emptied wallet, a legacy per-asset label)
        are removed so the total never keeps a stale balance.
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection:
            self._connection.execute(
                "DELETE FROM holdings WHERE source = ? AND source_type = ?", (source, source_type)
            )
            self._connection.executemany(
                """INSERT INTO holdings (source, source_type, asset_class, value_chf, label, native_amount, native_currency, last_updated)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (source, source_type, h["asset_class"], h["value_chf"], h.get("label") or "",
                     h.get("native_amount"), h.get("native_currency"), now)
                    for h in holdings
                ],
            )
        rows = self._connection.execute(
            "SELECT * FROM holdings WHERE source = ? AND source_type = ? ORDER BY label", (source, source_type)
        ).fetchall()
        return [dict(r) for r in rows]

    def remove_holdings_except(self, source: str, source_type: str, labels: list[str]) -> None:
        """Delete the lines of `source` whose label is not in `labels`; the lines kept are left as they are."""
        with self._connection:
            self._connection.execute(
                "DELETE FROM holdings WHERE source = ? AND source_type = ? "
                "AND label NOT IN (SELECT value FROM json_each(?))",
                (source, source_type, json.dumps(labels)),
            )

    def get_aggregate_holdings(self, exclude: frozenset[str] = frozenset()) -> dict:
        """Total, buckets and per-source sums of every holding whose source is not in `exclude`."""
        cursor = self._connection.cursor()
        rows = [r for r in cursor.execute("SELECT source, asset_class, value_chf FROM holdings").fetchall()
                if r["source"] not in exclude]
        total = 0.0
        buckets: dict[str, float] = {"available": 0.0, "invested": 0.0, "locked": 0.0}
        sources: dict[str, dict] = {}
        for r in rows:
            ac = r["asset_class"]
            val = r["value_chf"] or 0.0
            total += val
            bucket = LIQUIDITY_BUCKET.get(ac, "locked")
            buckets[bucket] = buckets.get(bucket, 0.0) + val
        rows2 = cursor.execute(
            "SELECT source, SUM(value_chf) as total, MAX(last_updated) as last_updated FROM holdings GROUP BY source"
        ).fetchall()
        for r in rows2:
            if r["source"] in exclude:
                continue
            sources[r["source"]] = {
                "total_chf": r["total"] or 0.0,
                "last_updated": r["last_updated"],
            }
        return {"total_chf": total, "buckets": buckets, "sources": sources}

    def upsert_snapshot(self, snapshot_date: str, source: str, total_chf: float,
                        available_chf: float, invested_chf: float, locked_chf: float,
                        asset_class: Optional[str] = None) -> dict:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cursor = self._connection.cursor()
        cursor.execute("""
            INSERT INTO nw_snapshots (snapshot_date, source, total_chf, available_chf, invested_chf, locked_chf,
                                      created_at, asset_class)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_date, source) DO UPDATE SET
                total_chf = excluded.total_chf,
                available_chf = excluded.available_chf,
                invested_chf = excluded.invested_chf,
                locked_chf = excluded.locked_chf,
                created_at = excluded.created_at,
                asset_class = excluded.asset_class,
                reconstructed = 0
        """, (snapshot_date, source, total_chf, available_chf, invested_chf, locked_chf, now, asset_class))
        self._connection.commit()
        row = cursor.execute(
            "SELECT * FROM nw_snapshots WHERE snapshot_date = ? AND source = ?",
            (snapshot_date, source),
        ).fetchone()
        return dict(row)

    def get_latest_snapshot_before(self, before_date: str) -> Optional[dict]:
        cursor = self._connection.cursor()
        row = cursor.execute(
            "SELECT * FROM nw_snapshots WHERE source = 'total' AND snapshot_date < ? ORDER BY snapshot_date DESC LIMIT 1",
            (before_date,),
        ).fetchone()
        return dict(row) if row else None

    def get_source_aggregate(self, source: str) -> dict:
        cursor = self._connection.cursor()
        rows = cursor.execute(
            "SELECT asset_class, value_chf FROM holdings WHERE source = ?", (source,)
        ).fetchall()
        total = 0.0
        buckets: dict[str, float] = {"available": 0.0, "invested": 0.0, "locked": 0.0}
        for r in rows:
            val = r["value_chf"] or 0.0
            total += val
            bucket = LIQUIDITY_BUCKET.get(r["asset_class"], "locked")
            buckets[bucket] = buckets.get(bucket, 0.0) + val
        return {"total_chf": total, "buckets": buckets}

    def source_classes(self) -> dict[str, str]:
        """Each source's asset class: the class of its holdings, or of the largest part when they differ."""
        rows = self._connection.execute(
            "SELECT source, asset_class, SUM(ABS(value_chf)) AS size FROM holdings "
            "GROUP BY source, asset_class ORDER BY source, size DESC, asset_class"
        ).fetchall()
        classes: dict[str, str] = {}
        for r in rows:
            classes.setdefault(r["source"], r["asset_class"])
        return classes

    def list_sources(self) -> list[str]:
        rows = self._connection.execute(
            "SELECT DISTINCT source FROM holdings ORDER BY source"
        ).fetchall()
        return [r["source"] for r in rows]

    def get_last_sync_log(self, source: str) -> Optional[dict]:
        row = self._connection.execute(
            "SELECT * FROM sync_log WHERE source = ? ORDER BY started_at DESC LIMIT 1",
            (source,),
        ).fetchone()
        return dict(row) if row else None

    def log_sync_start(self, source: str, started_at: str) -> None:
        self._connection.execute(
            "INSERT INTO sync_log (source, status, started_at) VALUES (?, 'running', ?)",
            (source, started_at),
        )
        self._connection.commit()

    def log_sync_end(self, source: str, status: str, message: str, started_at: str) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._connection.execute(
            "UPDATE sync_log SET status = ?, message = ?, finished_at = ? WHERE source = ? AND started_at = ?",
            (status, message, now, source, started_at),
        )
        self._connection.commit()

    def get_latest_snapshot(self) -> Optional[dict]:
        cursor = self._connection.cursor()
        row = cursor.execute(
            "SELECT * FROM nw_snapshots ORDER BY snapshot_date DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self._connection.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        return str(row["value"])

    def set_setting(self, key: str, value: str) -> None:
        self._connection.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
        self._connection.commit()

    def compute_file_hash(self, content: bytes) -> str:
        return hashlib.sha256(content).hexdigest()

    def is_upload_imported(self, file_hash: str) -> bool:
        row = self._connection.execute(
            "SELECT id FROM neon_uploads WHERE file_hash = ?", (file_hash,)
        ).fetchone()
        return row is not None

    def import_neon_transactions(self, content: bytes, filename: str, rows: list[dict]) -> int:
        file_hash = self.compute_file_hash(content)
        if self.is_upload_imported(file_hash):
            return 0

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cursor = self._connection.cursor()
        cursor.execute(
            "INSERT INTO neon_uploads (file_hash, filename, uploaded_at) VALUES (?, ?, ?)",
            (file_hash, filename, now),
        )
        upload_id = cursor.lastrowid

        cursor.executemany(
            "INSERT INTO neon_transactions (date, amount, upload_id, is_space) VALUES (?, ?, ?, ?)",
            [(r["date"], r["amount"], upload_id, 1 if r.get("is_space") else 0) for r in rows],
        )
        self._connection.commit()
        return len(rows)

    def get_neon_anchor(self) -> tuple[Optional[str], Optional[float]]:
        """The Neon anchor (date, amount) from Settings; either is None until it is set."""
        amount = self.get_setting("neon_anchor_amount")
        return self.get_setting("neon_anchor_date"), float(amount) if amount is not None else None

    def recompute_neon_balance(self, anchor_date: Optional[str], anchor_amount: Optional[float]) -> float:
        if anchor_date is None or anchor_amount is None:
            row = self._connection.execute(
                "SELECT COALESCE(SUM(amount), 0.0) as total FROM neon_transactions"
            ).fetchone()
            return row["total"]

        row = self._connection.execute(
            "SELECT COALESCE(SUM(amount), 0.0) as total FROM neon_transactions WHERE date >= ?",
            (anchor_date,),
        ).fetchone()
        return anchor_amount + row["total"]

    def get_neon_transaction_count(self) -> int:
        row = self._connection.execute(
            "SELECT COUNT(*) as cnt FROM neon_transactions"
        ).fetchone()
        return row["cnt"]

    def get_latest_neon_transaction_date(self) -> Optional[str]:
        row = self._connection.execute("SELECT MAX(date) AS latest FROM neon_transactions").fetchone()
        return row["latest"]

    def list_snapshots(self) -> list[dict]:
        """Every snapshot row, recorded and reconstructed, per source and `total`, oldest first."""
        rows = self._connection.execute(
            "SELECT snapshot_date, source, total_chf, reconstructed, asset_class FROM nw_snapshots "
            "ORDER BY snapshot_date, source"
        ).fetchall()
        return [{**dict(r), "reconstructed": bool(r["reconstructed"])} for r in rows]

    def first_recorded_snapshot_dates(self) -> dict[str, str]:
        """The day each source was first recorded by the app (not reconstructed)."""
        rows = self._connection.execute(
            "SELECT source, MIN(snapshot_date) AS first FROM nw_snapshots "
            "WHERE reconstructed = 0 AND source != 'total' GROUP BY source"
        ).fetchall()
        return {r["source"]: r["first"] for r in rows}

    def replace_reconstruction(self, points: list[dict], gaps: list[dict], source: Optional[str] = None) -> int:
        """Swap the reconstructed past for a fresh one, in one transaction; with `source`, only that account's.

        A recorded snapshot always wins: a point whose day and source already hold a recorded
        row is dropped, never written over it. Returns how many points were stored.
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        where, params = (" AND source = ?", (source,)) if source is not None else ("", ())
        with self._connection:
            self._connection.execute("DELETE FROM nw_snapshots WHERE reconstructed = 1" + where, params)
            cursor = self._connection.executemany(
                """INSERT INTO nw_snapshots (snapshot_date, source, total_chf, available_chf, invested_chf,
                                              locked_chf, created_at, reconstructed, asset_class)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                   ON CONFLICT(snapshot_date, source) DO NOTHING""",
                [(p["date"], p["source"], p["total_chf"], p["available_chf"], p["invested_chf"], p["locked_chf"], now,
                  p.get("asset_class")) for p in points],
            )
            stored = cursor.rowcount
            self._connection.execute("DELETE FROM history_gaps WHERE 1 = 1" + where, params)
            self._connection.executemany(
                "INSERT INTO history_gaps (source, start_date, end_date, reason, kind) VALUES (?, ?, ?, ?, ?)",
                [(g["source"], g["start"], g["end"], g["reason"], g.get("kind", UNKNOWN)) for g in gaps],
            )
        return stored

    def replace_coin_balances(self, balances: list[dict]) -> None:
        """Swap the coins held for the ones just read: `{"asset", "quantity", "value_chf"}` each."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection:
            self._connection.execute("DELETE FROM coin_balances")
            self._connection.executemany(
                "INSERT INTO coin_balances (asset, quantity, value_chf, synced_at) VALUES (?, ?, ?, ?)",
                [(b["asset"], b["quantity"], b["value_chf"], now) for b in balances],
            )

    def replace_stock_positions(self, positions: list[dict]) -> None:
        """Swap the IBKR stocks held for the ones just read.

        `{"conid", "symbol", "name", "category", "currency", "quantity", "worth_chf"}` each.
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection:
            self._connection.execute("DELETE FROM stock_positions")
            self._connection.executemany(
                "INSERT INTO stock_positions (conid, symbol, name, category, currency, quantity, worth_chf, synced_at) "
                "VALUES (:conid, :symbol, :name, :category, :currency, :quantity, :worth_chf, :synced_at)",
                [{**p, "synced_at": now} for p in positions],
            )

    def list_stock_positions(self) -> list[dict]:
        rows = self._connection.execute("SELECT * FROM stock_positions ORDER BY worth_chf DESC, symbol").fetchall()
        return [dict(r) for r in rows]

    def replace_crypto_places(self, places: list[dict]) -> None:
        """Make `places` the confirmed set, in one transaction.

        `{"key", "kind", "name", "access", "holding", "note", "addresses": [{"chain", "address"}],
        "credits": [{"transfer", "coin", "amount", "credited"}]}` each.
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection:
            self._connection.execute("DELETE FROM crypto_places")
            for place in places:
                self._connection.execute(
                    "INSERT INTO crypto_places (key, kind, name, access, holding, note, confirmed_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (place["key"], place["kind"], place["name"], place["access"], place["holding"],
                     place.get("note"), now),
                )
                self._connection.executemany(
                    "INSERT INTO crypto_place_addresses (place_key, chain, address) VALUES (?, ?, ?)",
                    [(place["key"], a["chain"], a["address"]) for a in place.get("addresses", [])],
                )
                self._connection.executemany(
                    "INSERT INTO crypto_place_credits (place_key, transfer, coin, amount, credited) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [(place["key"], c["transfer"], c["coin"], c["amount"], 1 if c["credited"] else 0)
                     for c in place.get("credits", [])],
                )

    def list_crypto_places(self) -> list[dict]:
        places = [dict(r) for r in self._connection.execute("SELECT * FROM crypto_places ORDER BY kind, key")]
        for place in places:
            place["addresses"] = [dict(r) for r in self._connection.execute(
                "SELECT chain, address FROM crypto_place_addresses WHERE place_key = ? ORDER BY chain, address",
                (place["key"],))]
            place["credits"] = [{**dict(r), "credited": bool(r["credited"])} for r in self._connection.execute(
                "SELECT transfer, coin, amount, credited FROM crypto_place_credits WHERE place_key = ? ORDER BY transfer",
                (place["key"],))]
        return places

    def list_coin_balances(self) -> list[dict]:
        rows = self._connection.execute("SELECT * FROM coin_balances ORDER BY asset").fetchall()
        return [dict(r) for r in rows]

    def replace_coin_history(self, histories: list[dict], months: Optional[list[dict]] = None,
                             withdrawals: Optional[list[dict]] = None) -> None:
        """Swap each coin's story for a fresh one: `{"asset", "quantity", "cost_chf", "flows"}` each.

        `months`, when given, replaces each coin's month ends:
        `{"asset", "month", "quantity", "cost_chf", "worth_chf"}` each.
        `withdrawals`, when given, replaces what each withdrawal took out: `{"withdrawal_id", "quantity", "cost_chf"}`
        each.
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection:
            self._connection.execute("DELETE FROM coin_history")
            if months is not None:
                self._connection.execute("DELETE FROM coin_months")
                self._connection.executemany(
                    "INSERT INTO coin_months (asset, month, quantity, cost_chf, worth_chf) "
                    "VALUES (:asset, :month, :quantity, :cost_chf, :worth_chf)",
                    months,
                )
            if withdrawals is not None:
                self._connection.execute("DELETE FROM coin_withdrawals")
                self._connection.executemany(
                    "INSERT INTO coin_withdrawals (withdrawal_id, quantity, cost_chf) VALUES (:withdrawal_id, :quantity, :cost_chf)",
                    withdrawals,
                )
            self._connection.executemany(
                "INSERT INTO coin_history (asset, quantity, cost_chf, flows, rebuilt_at) VALUES (?, ?, ?, ?, ?)",
                [(h["asset"], h["quantity"], h["cost_chf"], json.dumps(h["flows"], sort_keys=True), now)
                 for h in histories],
            )

    def list_coin_history(self) -> list[dict]:
        rows = self._connection.execute("SELECT * FROM coin_history ORDER BY asset").fetchall()
        return [{**dict(r), "flows": json.loads(r["flows"])} for r in rows]

    def withdrawal_costs(self) -> dict[str, dict]:
        """By Binance's withdrawal id: the cost it took out of Binance's cost and the `quantity` that cost was for."""
        return {r["withdrawal_id"]: {"quantity": r["quantity"], "cost_chf": r["cost_chf"]}
                for r in self._connection.execute("SELECT * FROM coin_withdrawals")}

    def replace_place_costs(self, source: str, costs: list[dict]) -> None:
        """Swap the cost of every coin `source` holds for a fresh one: `{"coin", "quantity", "costed_quantity",
        "cost_chf"}` each."""
        with self._connection:
            self._connection.execute("DELETE FROM place_coin_costs WHERE source = ?", (source,))
            self._connection.executemany(
                "INSERT INTO place_coin_costs (source, coin, quantity, costed_quantity, cost_chf) "
                "VALUES (:source, :coin, :quantity, :costed_quantity, :cost_chf)",
                [{**cost, "source": source} for cost in costs],
            )

    def place_costs(self, source: str) -> dict[str, dict]:
        """By coin: what `source` holds of it, the part whose cost is known, and that cost."""
        return {r["coin"]: {"quantity": r["quantity"], "costed_quantity": r["costed_quantity"],
                            "cost_chf": r["cost_chf"]}
                for r in self._connection.execute("SELECT * FROM place_coin_costs WHERE source = ?", (source,))}

    def list_all_coin_months(self) -> list[dict]:
        """Every coin's month ends, by coin then month."""
        return [dict(r) for r in self._connection.execute("SELECT * FROM coin_months ORDER BY asset, month")]

    def list_coin_months(self, asset: str) -> list[dict]:
        """One coin's month ends, oldest first."""
        rows = self._connection.execute(
            "SELECT month, quantity, cost_chf, worth_chf FROM coin_months WHERE asset = ? ORDER BY month", (asset,)
        ).fetchall()
        return [dict(r) for r in rows]

    def list_history_gaps(self) -> list[dict]:
        rows = self._connection.execute(
            "SELECT source, start_date AS start, end_date AS end, reason, kind FROM history_gaps "
            "ORDER BY COALESCE(start_date, ''), source"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_neon_transactions(self) -> list[dict]:
        rows = self._connection.execute(
            "SELECT date, amount FROM neon_transactions ORDER BY date, id"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_last_successful_sync(self, source: str) -> Optional[str]:
        row = self._connection.execute(
            "SELECT MAX(COALESCE(finished_at, started_at)) AS at FROM sync_log WHERE source = ? AND status = 'ok'",
            (source,),
        ).fetchone()
        return row["at"]

    def last_stored_on(self, source: str) -> Optional[str]:
        """When a record of `source` was last stored: for an account read from a file, its last import."""
        row = self._connection.execute(
            "SELECT MAX(fetched_at) AS stored_at FROM history_records WHERE source = ?", (source,)
        ).fetchone()
        return row["stored_at"]

    def get_last_good_sync_run(self) -> Optional[str]:
        """When the most recent sync of any automatic source that worked ended."""
        row = self._connection.execute(
            "SELECT MAX(COALESCE(finished_at, started_at)) AS at FROM sync_log WHERE status = 'ok'"
        ).fetchone()
        return row["at"]

    def import_wise_transactions(self, rows: list[dict]) -> int:
        """Insert Wise statement lines, skipping any already stored (same reference and currency)."""
        cursor = self._connection.cursor()
        cursor.executemany(
            """INSERT OR IGNORE INTO wise_transactions
               (reference_number, currency, date, amount, amount_chf, detail_type, description)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (r["reference_number"], r["currency"], r["date"], r["amount"], r["amount_chf"],
                 r.get("detail_type"), r.get("description"))
                for r in rows
            ],
        )
        self._connection.commit()
        return cursor.rowcount

    def list_bank_debits(self, start_date: str, end_date: str, wise_internal_types: frozenset[str]) -> list[dict]:
        """Money that left Neon or Wise for the outside world, between two dates inclusive."""
        neon = self._connection.execute(
            "SELECT 'neon' AS source, date, amount AS amount_chf FROM neon_transactions "
            "WHERE amount < 0 AND is_space = 0 AND date BETWEEN ? AND ?",
            (start_date, end_date),
        ).fetchall()
        placeholders = ",".join("?" for _ in wise_internal_types) or "''"
        wise = self._connection.execute(
            "SELECT 'wise' AS source, date, amount_chf FROM wise_transactions "
            f"WHERE amount < 0 AND COALESCE(detail_type, '') NOT IN ({placeholders}) AND date BETWEEN ? AND ?",
            (*sorted(wise_internal_types), start_date, end_date),
        ).fetchall()
        return [dict(r) for r in [*neon, *wise]]

    def list_wise_lines(self, detail_type: str, start_date: str, end_date: str) -> list[dict]:
        """The stored Wise statement lines of one detail type, between two dates inclusive."""
        rows = self._connection.execute(
            "SELECT date, amount_chf FROM wise_transactions WHERE detail_type = ? AND date BETWEEN ? AND ? "
            "ORDER BY date",
            (detail_type, start_date, end_date),
        ).fetchall()
        return [dict(r) for r in rows]

    def bank_sources_with_lines(self, start_date: str, end_date: str) -> set[str]:
        """The banks with any stored statement line, in or out, between two dates inclusive."""
        rows = self._connection.execute(
            "SELECT 'neon' AS source FROM neon_transactions WHERE date BETWEEN ? AND ? "
            "UNION SELECT 'wise' FROM wise_transactions WHERE date BETWEEN ? AND ?",
            (start_date, end_date, start_date, end_date),
        ).fetchall()
        return {r["source"] for r in rows}

    def add_cash_withdrawal(self, date: str, amount_chf: float, note: Optional[str]) -> dict:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cursor = self._connection.cursor()
        cursor.execute(
            "INSERT INTO cash_withdrawals (date, amount_chf, note, created_at) VALUES (?, ?, ?, ?)",
            (date, amount_chf, note, now),
        )
        self._connection.commit()
        row = cursor.execute("SELECT * FROM cash_withdrawals WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return dict(row)

    def list_cash_withdrawals(self, start_date: Optional[str] = None, end_date: Optional[str] = None) -> list[dict]:
        rows = self._connection.execute(
            "SELECT * FROM cash_withdrawals WHERE date BETWEEN ? AND ? ORDER BY date DESC, id DESC",
            (start_date or "0000-00-00", end_date or "9999-12-31"),
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_cash_withdrawal(self, withdrawal_id: int) -> bool:
        cursor = self._connection.execute("DELETE FROM cash_withdrawals WHERE id = ?", (withdrawal_id,))
        self._connection.commit()
        return cursor.rowcount > 0

    def list_fixed_costs(self) -> list[dict]:
        return [dict(r) for r in self._connection.execute("SELECT * FROM fixed_costs ORDER BY id")]

    def add_fixed_cost(self, name: str, per_month_chf: float) -> dict:
        cursor = self._connection.execute(
            "INSERT INTO fixed_costs (name, per_month_chf) VALUES (?, ?)", (name, per_month_chf))
        self._connection.commit()
        return {"id": cursor.lastrowid, "name": name, "per_month_chf": per_month_chf}

    def update_fixed_cost(self, cost_id: int, name: str, per_month_chf: float) -> Optional[dict]:
        cursor = self._connection.execute(
            "UPDATE fixed_costs SET name = ?, per_month_chf = ? WHERE id = ?", (name, per_month_chf, cost_id))
        self._connection.commit()
        return {"id": cost_id, "name": name, "per_month_chf": per_month_chf} if cursor.rowcount else None

    def delete_fixed_cost(self, cost_id: int) -> bool:
        cursor = self._connection.execute("DELETE FROM fixed_costs WHERE id = ?", (cost_id,))
        self._connection.commit()
        return cursor.rowcount > 0

    def seed_fixed_costs(self, costs: list[tuple[str, float]]) -> bool:
        """Store `costs` when no fixed cost is stored; false (nothing changed) when there already is one."""
        if self.list_fixed_costs():
            return False
        self._connection.executemany("INSERT INTO fixed_costs (name, per_month_chf) VALUES (?, ?)", costs)
        self._connection.commit()
        return True

    def get_cached_fx_rate(self, base: str, quote: str, valuation_date: str, source: Optional[str] = None) -> Optional[float]:
        """The newest rate stored for a pair on a day, from `source` only when one is given."""
        row = self._connection.execute(
            "SELECT rate FROM fx_rates WHERE base = ? AND quote = ? AND valuation_date = ? "
            "AND (? IS NULL OR source = ?) ORDER BY id DESC LIMIT 1",
            (base, quote, valuation_date, source, source),
        ).fetchone()
        return row["rate"] if row else None

    def get_latest_fx_rate(self, base: str, quote: str) -> Optional[float]:
        row = self._connection.execute(
            "SELECT rate FROM fx_rates WHERE base = ? AND quote = ? ORDER BY valuation_date DESC LIMIT 1",
            (base, quote),
        ).fetchone()
        return row["rate"] if row else None

    def get_latest_dated_fx_rate(self, base: str, quote: str, source: str) -> Optional[tuple[str, float]]:
        """The newest (day, rate) one source stored for a pair, or None."""
        row = self._connection.execute(
            "SELECT valuation_date, rate FROM fx_rates WHERE base = ? AND quote = ? AND source = ? "
            "ORDER BY valuation_date DESC LIMIT 1", (base, quote, source)).fetchone()
        return (row["valuation_date"], row["rate"]) if row else None

    def get_first_fx_day(self, base: str, quote: str, source: str) -> Optional[str]:
        """The oldest day one source stored a rate for a pair, or None."""
        row = self._connection.execute(
            "SELECT MIN(valuation_date) AS day FROM fx_rates WHERE base = ? AND quote = ? AND source = ?",
            (base, quote, source)).fetchone()
        return row["day"]

    def put_fx_rate(self, base: str, quote: str, valuation_date: str, rate: float, source: str = "frankfurter") -> None:
        self.put_fx_rates([(base, quote, valuation_date, rate, source)])

    def put_fx_rates(self, rates: list[tuple[str, str, str, float, str]]) -> None:
        """Store (base, quote, valuation_date, rate, source) rows in one transaction."""
        with self._connection:
            self._connection.executemany(
                "INSERT OR REPLACE INTO fx_rates (base, quote, valuation_date, rate, source) VALUES (?, ?, ?, ?, ?)",
                rates,
            )

    def save_history_batch(self, source: str, dataset: str, records: list[dict],
                           cursor_key: Optional[str] = None, cursor_position: Optional[str] = None,
                           trading: bool = False) -> int:
        """Store raw history records and move the resume cursor, in one transaction.

        A record already stored (same source, dataset and record_id) is refreshed in place
        (a pending deposit becomes credited), never duplicated. The cursor only moves when
        the records before it are safely written, so an interrupted backfill resumes without
        gaps. `trading` flags the records as trading; a record once flagged stays flagged. Returns how many records were new.
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        count_sql = "SELECT COUNT(*) AS n FROM history_records WHERE source = ? AND dataset = ?"
        with self._connection:
            before = self._connection.execute(count_sql, (source, dataset)).fetchone()["n"]
            self._connection.executemany(
                """INSERT INTO history_records (source, dataset, record_id, occurred_at, payload, fetched_at, trading)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(source, dataset, record_id) DO UPDATE SET
                       occurred_at = excluded.occurred_at,
                       payload = excluded.payload,
                       fetched_at = excluded.fetched_at,
                       trading = MAX(history_records.trading, excluded.trading)""",
                [(source, dataset, r["record_id"], r.get("occurred_at"), r["payload"], now, int(trading))
                 for r in records],
            )
            after = self._connection.execute(count_sql, (source, dataset)).fetchone()["n"]
            if cursor_key is not None:
                self._set_history_cursor(cursor_key, cursor_position, "ok", None, now)
        return after - before

    def replace_history_groups(self, source: str, dataset: str, read: dict[str, list[dict]],
                               kept: Collection[str] = ()) -> None:
        """Swap whole groups of a dataset's records in one transaction.

        A record belongs to the group named before the last `:` of its id. Each group in `read` is
        replaced by the records given; every other group not in `kept` is dropped.
        """
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection:
            stored = self._connection.execute(
                "SELECT record_id FROM history_records WHERE source = ? AND dataset = ?", (source, dataset)).fetchall()
            stale = [(source, dataset, r["record_id"]) for r in stored
                     if r["record_id"].rsplit(":", 1)[0] in read or r["record_id"].rsplit(":", 1)[0] not in kept]
            self._connection.executemany(
                "DELETE FROM history_records WHERE source = ? AND dataset = ? AND record_id = ?", stale)
            self._connection.executemany(
                """INSERT INTO history_records (source, dataset, record_id, occurred_at, payload, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [(source, dataset, r["record_id"], r.get("occurred_at"), r["payload"], now)
                 for records in read.values() for r in records],
            )

    def get_history_cursor(self, key: str) -> Optional[dict]:
        row = self._connection.execute("SELECT * FROM history_cursors WHERE key = ?", (key,)).fetchone()
        return dict(row) if row else None

    def move_history_cursor(self, key: str, position: str) -> None:
        """Record that everything up to `position` is stored."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connection:
            self._set_history_cursor(key, position, "ok", None, now)

    def set_history_cursor_status(self, key: str, status: str, note: Optional[str]) -> None:
        """Record why a dataset stopped (e.g. refused by the provider) without moving its position."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        current = self.get_history_cursor(key)
        with self._connection:
            self._set_history_cursor(key, current["position"] if current else None, status, note, now)

    def _set_history_cursor(self, key: str, position: Optional[str], status: str, note: Optional[str], now: str) -> None:
        self._connection.execute(
            """INSERT INTO history_cursors (key, position, status, note, updated_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET position = excluded.position, status = excluded.status,
                   note = excluded.note, updated_at = excluded.updated_at""",
            (key, position, status, note, now),
        )

    def trading_sources(self) -> set[str]:
        """The sources with a record flagged as trading."""
        rows = self._connection.execute("SELECT DISTINCT source FROM history_records WHERE trading = 1").fetchall()
        return {r["source"] for r in rows}

    def list_history_records(self, source: str, dataset: str) -> list[dict]:
        rows = self._connection.execute(
            "SELECT * FROM history_records WHERE source = ? AND dataset = ? ORDER BY occurred_at, record_id",
            (source, dataset),
        ).fetchall()
        return [dict(r) for r in rows]
