"""The monthly fixed costs the owner types in: a name and what it costs each month, in CHF.

The Overview sets passive income against their total. They are costs the owner *entered*, not spending
the app measured. The dashboard adds, changes and deletes them. The first list comes from a JSON file
outside the repository (what a person pays each month is theirs, and the repository is public); `seed`
stores it only while no cost is stored, so running it again never undoes an edit:

    python -m backend.fixed_costs costs.json

where the file is a list such as `[{"name": "Phone", "per_month_chf": 50}]`.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from backend.config import load_config
from backend.database import SQLiteRepository


def validate_cost(name: object, per_month_chf: object) -> tuple[str, float]:
    """The cost's trimmed name and its amount rounded to centimes; ValueError says what is wrong."""
    cleaned = name.strip() if isinstance(name, str) else ""
    if not cleaned:
        raise ValueError("A cost needs a name")
    if isinstance(per_month_chf, bool) or not isinstance(per_month_chf, (int, float)) \
            or not math.isfinite(per_month_chf) or per_month_chf <= 0:
        raise ValueError(f"{cleaned}: the monthly amount must be a number above zero")
    return cleaned, round(float(per_month_chf), 2)


def seed(repo: SQLiteRepository, path: Path) -> int:
    """Store the costs in the JSON file at `path` when none is stored; returns how many were stored."""
    entries = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(entries, list) or any(not isinstance(e, dict) for e in entries):
        raise ValueError("the file must hold a list of costs")
    costs = [validate_cost(e.get("name"), e.get("per_month_chf")) for e in entries]
    return len(costs) if repo.seed_fixed_costs(costs) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.fixed_costs", description=__doc__.splitlines()[0])
    parser.add_argument("file", type=Path, help="JSON file listing the monthly fixed costs")
    args = parser.parse_args(argv)
    repo = SQLiteRepository(load_config().database_file)
    repo.initialise_schema()
    try:
        count = seed(repo, args.file)
    except (OSError, ValueError) as exc:
        print(f"not stored: {exc}", file=sys.stderr)
        return 1
    finally:
        repo.close()
    print(f"{count} costs stored" if count else "costs already stored, nothing changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
