"""Activity Flex reports for tests, in the shape IBKR sends them (attributes as IBKR names them)."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, timedelta
from typing import Iterable

from backend.history.ibkr import StatementUnavailable


def _row(tag: str, **attrs) -> str:
    return f"<{tag} " + " ".join(f'{k}="{v}"' for k, v in attrs.items()) + " />"


def nav(day: str, total: float, currency: str = "CHF", account: str = "U1") -> str:
    """One day's net asset value: `day` as "2026-01-30"."""
    return _row("EquitySummaryByReportDateInBase", accountId=account, currency=currency,
                reportDate=day.replace("-", ""), total=total)


def cash(day: str, amount: float, kind: str = "Deposits/Withdrawals", currency: str = "CHF", fx: float = 1.0,
         tid: str = "", level: str = "DETAIL") -> str:
    return _row("CashTransaction", accountId="U1", type=kind, currency=currency, fxRateToBase=fx, amount=amount,
                dateTime=day.replace("-", "") + ";101500", levelOfDetail=level,
                transactionID=tid or f"c{day}{amount}{kind[:3]}")


def trade(day: str, symbol: str, quantity: float, price: float, currency: str = "USD", fx: float = 1.0,
          commission: float = 0.0, category: str = "STK", conid: str = "", level: str = "EXECUTION") -> str:
    """A buy (quantity above zero) or a sale; netCash is what the account paid (negative) or got."""
    net = -quantity * price - commission
    return _row("Trade", accountId="U1", assetCategory=category, symbol=symbol, conid=conid or symbol,
                currency=currency, fxRateToBase=fx, quantity=quantity, tradePrice=price, netCash=net,
                dateTime=day.replace("-", "") + ";093000", tradeDate=day.replace("-", ""),
                levelOfDetail=level, transactionID=f"t{day}{symbol}{quantity}{level}")


def close(day: str, symbol: str, price: float, fx: float = 1.0) -> str:
    """A stock's close for a day it was held (Prior Period Positions)."""
    return _row("PriorPeriodPosition", accountId="U1", symbol=symbol, conid=symbol, date=day.replace("-", ""),
                price=price, fxRateToBase=fx)


def position(symbol: str, quantity: float, value: float, fx: float = 1.0, sub: str = "COMMON",
             name: str = "", category: str = "STK") -> str:
    return _row("OpenPosition", accountId="U1", assetCategory=category, subCategory=sub, symbol=symbol,
                conid=symbol, description=name or f"{symbol} INC", currency="USD", position=quantity,
                positionValue=value, fxRateToBase=fx, levelOfDetail="SUMMARY")


def transfer(day: str) -> str:
    return _row("Transfer", accountId="U1", type="ACATS", direction="IN", date=day.replace("-", ""),
                transactionID=f"x{day}")


def report(rows: Iterable[str], start: str = "20260101", end: str = "20261231") -> str:
    """A report holding `rows`, each in its section."""
    sections = {"EquitySummaryByReportDateInBase": "EquitySummaryInBase", "CashTransaction": "CashTransactions",
                "Trade": "Trades", "PriorPeriodPosition": "PriorPeriodPositions", "OpenPosition": "OpenPositions",
                "Transfer": "Transfers"}
    grouped: dict[str, list[str]] = {name: [] for name in sections.values()}
    for row in rows:
        grouped[sections[row[1:].split(" ", 1)[0]]].append(row)
    body = "".join(f"<{name}>{''.join(items)}</{name}>" for name, items in grouped.items())
    return (f'<FlexQueryResponse queryName="q" type="AF"><FlexStatements count="1">'
            f'<FlexStatement accountId="U1" fromDate="{start}" toDate="{end}" period="">{body}</FlexStatement>'
            f"</FlexStatements></FlexQueryResponse>")


def weekdays(start: date, end: date) -> list[date]:
    days, day = [], start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


class FakeIbkr:
    """IBKR serving an account that opened on `opened` and held `value` every business day since.

    Like IBKR, it has no statement for a range ending on a weekend, before the account opened, or
    after `last_statement` (a holiday, or a day not reported yet).
    """

    def __init__(self, opened: date, value: float = 1000.0, last_statement: date = date.max) -> None:
        self.opened, self.value, self.last_statement = opened, value, last_statement
        self.asked: list[tuple[date, date]] = []

    def __call__(self, period: tuple[date, date]) -> ET.Element:
        start, end = period
        self.asked.append(period)
        if end.weekday() >= 5 or end < self.opened or end > self.last_statement:
            raise StatementUnavailable("1003")
        rows = [nav(d.isoformat(), self.value if d >= self.opened else 0.0) for d in weekdays(start, end)]
        return ET.fromstring(report(rows, start.strftime("%Y%m%d"), end.strftime("%Y%m%d")))
