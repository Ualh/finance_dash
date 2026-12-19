"""A requests session that connects over IPv4 only, for the exchange keys bound to this machine's IPv4 address."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Callable, Iterator

import requests
from requests.adapters import HTTPAdapter


class IPv4Adapter(HTTPAdapter):
    """Connects over IPv4 only.

    An exchange key bound to this machine's IPv4 address is refused from the machine's IPv6 one: the machine
    reaches the exchange over IPv6 by default, with an address that changes daily. Binding the socket to 0.0.0.0
    makes urllib3 skip every IPv6 address of the host.
    """

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, source_address=("0.0.0.0", 0), **kwargs)


def ipv4_session() -> requests.Session:
    session = requests.Session()
    session.mount("https://", IPv4Adapter())
    return session


@contextmanager
def responses_reported(session: requests.Session, report: Callable[[requests.Response], None]) -> Iterator[None]:
    """Call `report` with every answer to a request `session` sends while inside."""
    def hook(response: requests.Response, *args, **kwargs) -> None:
        report(response)

    session.hooks["response"].append(hook)
    try:
        yield
    finally:
        session.hooks["response"].remove(hook)
