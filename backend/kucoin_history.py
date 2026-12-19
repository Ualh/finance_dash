"""Walk KuCoin's ledger since its first row and rebuild KuCoin's past from it.

    python -m backend.kucoin_history [--since 2024-01-01]

Reads KuCoin's ledger one day per request (GET only) from `--since` (default 1 January 2024, or where the last run
stopped) to now, stores every row, reads what each account holds, and checks that replaying the ledger from the empty
account gives exactly that. Only then does it rebuild KuCoin's past (`history.reconstruct.rebuild_kucoin`), which
needs KuCoin's and Binance's public prices and Frankfurter. Every request to KuCoin is printed with its method, path and
query, which carry no key. Uses the same .env and database (FINANCE_DASH_DB_FILE) as the app.

Safe to stop and run again: a day stored is not walked again, and a row is stored once. Exits 1 when the walk stopped,
the replay does not give what KuCoin holds (the past then stays unknown), or the past could not be rebuilt.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from urllib.parse import urlsplit

import requests

from backend.config import load_config
from backend.database import SQLiteRepository
from backend.history.kucoin import LedgerError
from backend.history.reconstruct import PriceUnavailable, rebuild_kucoin
from backend.sources import kucoin


def request_line(request: requests.PreparedRequest) -> str:
    """A request as it is printed: its method, host, path and query (the key is only ever in its headers)."""
    url = urlsplit(request.url)
    return f"{request.method} {url.hostname}{url.path}" + (f"?{url.query}" if url.query else "")


def print_request(response: requests.Response) -> None:
    print(f"KuCoin request: {request_line(response.request)} -> HTTP {response.status_code}", flush=True)


def iso_day(text: str) -> str:
    """A day as `--since` takes it, YYYY-MM-DD; anything else is refused."""
    return date.fromisoformat(text).isoformat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.kucoin_history", description=__doc__.splitlines()[0])
    parser.add_argument("--since", type=iso_day, help="walk again from this day (YYYY-MM-DD) instead of where the last "
                                                      "run stopped; the first run starts on 2024-01-01")
    args = parser.parse_args(argv)
    if not kucoin.is_configured():
        print("not loaded: KUCOIN_API_KEY, KUCOIN_API_SECRET and KUCOIN_API_PASSPHRASE must be set", file=sys.stderr)
        return 1
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        with kucoin.answers_reported(print_request):
            loaded = kucoin.load_ledger(repo, since=args.since)
            print("\n".join(loaded.lines))
            if not loaded.whole:
                return 1
            print(f"past: {rebuild_kucoin(repo)}")
        return 0
    except LedgerError as exc:
        print(f"not rebuilt: {exc}", file=sys.stderr)
        return 1
    except (PriceUnavailable, requests.RequestException) as exc:
        print(f"not rebuilt ({exc}); run it again: what is stored is kept", file=sys.stderr)
        return 1
    finally:
        repo.close()


if __name__ == "__main__":
    sys.exit(main())
