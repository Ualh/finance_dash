"""A stand-in for the rate website (Frankfurter): the real client reads whatever it answers with."""
from __future__ import annotations

from functools import partial
from typing import Callable, ContextManager
from unittest.mock import patch

import requests

# Answers the site gives that hold no rates, by what is wrong with them.
ANSWERS_WITHOUT_RATES = {
    "no rates in the body": '{"message": "under maintenance"}',
    "not JSON": "<html>502 Bad Gateway</html>",
    "no rate in the series": '{"rates": {}}',
    "rates that are not days": '{"rates": ["2024-04-03"]}',
    "days without the rate asked for": '{"rates": {"2024-04-03": {}}}',
}


def rate_site(body: str, status_code: int = 200):
    """While entered, every request to the rate website gets this answer."""
    answer = requests.Response()
    answer.status_code = status_code
    answer._content = body.encode()
    return patch("backend.fx.service.requests.get", return_value=answer)


def usd_in_chf(rate: float, *days: str) -> str:
    """The answer of a rate website that knows a day's USD rate in CHF for each of `days`."""
    rates = ", ".join(f'"{day}": {{"CHF": {rate}}}' for day in days)
    return f'{{"rates": {{{rates}}}}}'


def rate_site_down():
    """While entered, the rate website cannot be reached."""
    return patch("backend.fx.service.requests.get", side_effect=requests.ConnectionError("no answer"))


# Every way the rate website can give no rate at all, as what to enter while a request is made.
NO_RATES_FROM_THE_SITE: dict[str, Callable[[], ContextManager]] = {
    "unreachable": rate_site_down,
    **{name: partial(rate_site, body) for name, body in ANSWERS_WITHOUT_RATES.items()},
}
