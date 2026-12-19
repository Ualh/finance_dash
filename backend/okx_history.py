"""Load OKX's bills since its first one and rebuild OKX's past from them.

    python -m backend.okx_history [--wait-minutes 180]

Reads the funding account's bills, asks OKX to prepare a file of the trading account's bills for each quarter before
this one that is not stored yet (the one request this app sends OKX that is not a GET), waits up to `--wait-minutes`
for them (OKX says two hours), downloads and stores them, reads the trading bills of the current quarter, checks that
every balance follows from the one before it, and rebuilds OKX's past (`history.reconstruct.rebuild_okx`), which
needs Binance's public prices and Frankfurter. Every request to OKX is printed with its method and path (a file's
link by its host only). Uses the same .env and database (FINANCE_DASH_DB_FILE) as the app.

Safe to stop and run again: a quarter stored is not read again, and one already asked for is not asked for again.
Exits 1 when the files are not ready yet, a bill is missing, or the past could not be rebuilt.
"""
from __future__ import annotations

import argparse
import sys
from urllib.parse import urlsplit

import requests

from backend.config import load_config
from backend.database import SQLiteRepository
from backend.history.okx import BillsError
from backend.history.reconstruct import PriceUnavailable, rebuild_okx
from backend.sources import okx


def request_line(request: requests.PreparedRequest) -> str:
    """A request as it is printed: its method and path, a file's link by its host only (the link is signed)."""
    url = urlsplit(request.url)
    if url.netloc == urlsplit(okx.OKX_API_BASE).netloc:
        return f"{request.method} {url.path}"
    return f"{request.method} file from {url.hostname}"


def print_request(response: requests.Response) -> None:
    print(f"OKX request: {request_line(response.request)} -> HTTP {response.status_code}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.okx_history", description=__doc__.splitlines()[0])
    parser.add_argument("--wait-minutes", type=float, default=180.0,
                        help="how long to wait for the files OKX prepares (default 180)")
    args = parser.parse_args(argv)
    if not okx.is_configured():
        print("not loaded: OKX_API_KEY, OKX_API_SECRET and OKX_API_PASSPHRASE must be set", file=sys.stderr)
        return 1
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        with okx.answers_reported(print_request):
            loaded = okx.load_bills(repo, wait_s=args.wait_minutes * 60)
            print("\n".join(loaded.lines))
            if not loaded.whole:
                return 1
            print(f"past: {rebuild_okx(repo)}")
        return 0
    except BillsError as exc:
        print(f"not rebuilt: {exc}", file=sys.stderr)
        return 1
    except (PriceUnavailable, requests.RequestException) as exc:
        print(f"not rebuilt ({exc}); run it again: what is stored is kept", file=sys.stderr)
        return 1
    finally:
        repo.close()


if __name__ == "__main__":
    sys.exit(main())
