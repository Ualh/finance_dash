"""Net-worth snapshots: one row per source and one `total` row per day, feeding the monthly curve."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

from backend.database import HIDDEN_SOURCES, PARTLY_UNEXPLAINED, SOURCE_CLASS, UNKNOWN, SQLiteRepository
from backend.months import month_end, next_month


def record_snapshot(repo: SQLiteRepository, day: Optional[str] = None) -> None:
    """Write (or overwrite) today's snapshot so the curve reflects every change, not just syncs."""
    day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    classes = repo.source_classes()
    for src in repo.list_sources():
        agg = repo.get_source_aggregate(src)
        repo.upsert_snapshot(day, src, agg["total_chf"], agg["buckets"]["available"],
                             agg["buckets"]["invested"], agg["buckets"]["locked"], asset_class=classes[src])
    total = repo.get_aggregate_holdings()
    repo.upsert_snapshot(day, "total", total["total_chf"], total["buckets"]["available"],
                         total["buckets"]["invested"], total["buckets"]["locked"])


def account_classes(repo: SQLiteRepository) -> Callable[[str], str]:
    """Each source's asset class now: its holdings' class, else the class its holdings always are, else "other"."""
    held = repo.source_classes()
    return lambda source: held.get(source) or SOURCE_CLASS.get(source, "other")


def _gaps_before_recording(gaps: list[dict], first_recorded: dict[str, str]) -> list[dict]:
    """Gaps cut back to the day before their source was first recorded, in case it was recorded after the rebuild."""
    clipped = []
    for gap in gaps:
        first = first_recorded.get(gap["source"])
        if first is not None and (gap["end"] is None or gap["end"] >= first):
            gap = {**gap, "end": (date.fromisoformat(first) - timedelta(days=1)).isoformat()}
        if gap["start"] is None or gap["end"] is None or gap["start"] <= gap["end"]:
            clipped.append(gap)
    return clipped


def _in_gap_on(day: str, gaps: list[dict], kind: str) -> list[str]:
    """The sources whose value on `day` falls in a gap of `kind`."""
    return sorted({g["source"] for g in gaps if g["kind"] == kind
                   and (g["start"] is None or g["start"] <= day) and (g["end"] is None or day <= g["end"])})


def _unknown_on(day: str, gaps: list[dict]) -> list[str]:
    """The sources whose value on `day` is unknown: not counted in that day's net worth."""
    return _in_gap_on(day, gaps, UNKNOWN)


def _point(month: str, day: str, total: Optional[float], reconstructed: bool, gaps: list[dict]) -> dict:
    return {"month": month, "date": day, "total_chf": total, "reconstructed": reconstructed,
            "missing": _unknown_on(day, gaps), "partly_unexplained": _in_gap_on(day, gaps, PARTLY_UNEXPLAINED)}


def monthly_history(repo: SQLiteRepository, current_total: float, today: Optional[date] = None,
                    asset_class: Optional[str] = None) -> dict:
    """Net worth at the end of each month, plus the change since the end of last month.

    With `asset_class`, only the accounts of that class count, and the curve starts at the first month
    one of them has a value. A snapshot row counts under the class stored on it; a row stored before
    the class was, under the account's class now (`account_classes`).

    Hidden sources are left out of every month, so dropping one never reads as a loss. A recorded
    day counts only when it holds a row of a shown source; its value is the stored total less the
    hidden sources' rows.

    A month's value is its last recorded snapshot, plus the reconstructed month-end value of every
    source that snapshot did not cover yet; a month with no recorded snapshot is the sum of the
    reconstructed sources. The current month is the live total. `missing` names the sources in a
    gap on that day; a month every source misses has no value (`total_chf` is None).
    `partly_unexplained` names the sources counted that day whose value the stored activity does not
    wholly explain.

    The change since last month compares only the accounts that had a value at the end of last
    month: an account first counted since then (read for the first time, or unknown on that day)
    is taken out of the current total, so it never reads as new money, and `left_out` names it.
    An account counted then and holding nothing now counts as zero now.
    """
    today = today or datetime.now(timezone.utc).date()
    current_month = today.strftime("%Y-%m")
    class_now = account_classes(repo)

    def counted(source: str, stored_class: Optional[str] = None) -> bool:
        return asset_class is None or (stored_class or class_now(source)) == asset_class

    totals: dict[str, dict] = {}
    hidden: dict[str, float] = defaultdict(float)
    covered: dict[str, set[str]] = defaultdict(set)
    in_class: dict[str, float] = defaultdict(float)
    present: dict[str, set[str]] = defaultdict(set)
    rebuilt: dict[str, dict[str, dict]] = defaultdict(dict)
    for snap in repo.list_snapshots():  # ordered by date, so the last one of a month wins
        day = snap["snapshot_date"]
        if snap["source"] in HIDDEN_SOURCES:
            if not snap["reconstructed"]:
                hidden[day] += snap["total_chf"]
        elif snap["reconstructed"]:
            if counted(snap["source"], snap["asset_class"]):
                rebuilt[day[:7]][snap["source"]] = snap
        elif snap["source"] == "total":
            totals[day] = snap
        else:
            covered[day].add(snap["source"])
            if counted(snap["source"], snap["asset_class"]):
                in_class[day] += snap["total_chf"]
                present[day].add(snap["source"])
    recorded = {day[:7]: {**snap, "total_chf": round(snap["total_chf"] - hidden.get(day, 0.0)
                                                     if asset_class is None else in_class.get(day, 0.0), 2)}
                for day, snap in totals.items() if day in covered}
    shown_gaps = [g for g in repo.list_history_gaps() if g["source"] not in HIDDEN_SOURCES and counted(g["source"])]
    gaps = _gaps_before_recording(shown_gaps, repo.first_recorded_snapshot_dates())

    months = []
    valued_in: dict[str, set[str]] = {}
    first_held = {day[:7] for day in in_class} if asset_class else set(recorded)
    with_data = sorted(m for m in {*first_held, *rebuilt} if m < current_month)
    month = with_data[0] if with_data else current_month
    while month < current_month:
        snap = recorded.get(month)
        seen = covered[snap["snapshot_date"]] if snap else set()
        filled = [s for source, s in rebuilt[month].items() if source not in seen]
        if snap or filled:
            day = max([s["snapshot_date"] for s in filled] + ([snap["snapshot_date"]] if snap else []))
            total = round((snap["total_chf"] if snap else 0.0) + sum(s["total_chf"] for s in filled), 2)
            months.append(_point(month, day, total, bool(filled), gaps))
            valued_in[month] = (present[snap["snapshot_date"]] if snap else set()) | {s["source"] for s in filled}
        elif _unknown_on(month_end(month).isoformat(), gaps):
            months.append(_point(month, month_end(month).isoformat(), None, False, gaps))
        month = next_month(month)

    previous = next((m for m in reversed(months) if m["total_chf"] is not None), None)
    months.append(_point(current_month, today.isoformat(), current_total, False, gaps))

    change = None
    if previous is not None:
        now = {source: info["total_chf"] for source, info in repo.get_aggregate_holdings(exclude=HIDDEN_SOURCES)["sources"].items()
               if counted(source) and info["total_chf"]}
        left_out = sorted(source for source in now if source not in valued_in[previous["month"]])
        compared = current_total - sum(now[source] for source in left_out)
        change = {
            "amount_chf": round(compared - previous["total_chf"], 2),
            "since": previous["date"],
            "pct": round((compared - previous["total_chf"]) / previous["total_chf"] * 100, 2)
            if previous["total_chf"] else None,
            "left_out": left_out,
        }
    return {"months": months, "change_since_last_month": change, "gaps": gaps}
