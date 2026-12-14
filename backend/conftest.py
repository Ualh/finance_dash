from __future__ import annotations

import pytest

SOURCE_ENV_VARS = (
    "BINANCE_API_KEY",
    "BINANCE_API_SECRET",
    "BITGET_API_KEY",
    "BITGET_API_SECRET",
    "BITGET_API_PASSPHRASE",
    "BYBIT_API_KEY",
    "BYBIT_API_SECRET",
    "KUCOIN_API_KEY",
    "KUCOIN_API_SECRET",
    "KUCOIN_API_PASSPHRASE",
    "OKX_API_KEY",
    "OKX_API_SECRET",
    "OKX_API_PASSPHRASE",
    "MEXC_API_KEY",
    "MEXC_API_SECRET",
    "BLOFIN_API_KEY",
    "BLOFIN_API_SECRET",
    "BLOFIN_API_PASSPHRASE",
    "WISE_API_TOKEN",
    "WISE_PROFILE_ID",
    "WISE_PRIVATE_KEY_PATH",
    "IBKR_FLEX_TOKEN",
    "IBKR_FLEX_QUERY_ID",
)


@pytest.fixture(autouse=True)
def no_real_source_credentials(monkeypatch):
    """Tests never reach a real account: every source starts unconfigured."""
    for name in SOURCE_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
