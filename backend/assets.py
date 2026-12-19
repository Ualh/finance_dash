"""What a Binance ticker stands for: one name per coin, whatever wallet or old ticker it shows under."""
from __future__ import annotations

USD_STABLECOINS = frozenset({"USD", "USDT", "BUSD", "USDC", "FDUSD", "TUSD", "USDP", "DAI"})
# The same coin under a new ticker, swapped 1:1.
RENAMED = {"RNDR": "RENDER", "FTM": "S", "TON": "GRAM"}
# Simple Earn flexible positions show up as "LD" + asset (LDBTC is BTC lent out); LDO is a coin.
EARN_PREFIX = "LD"
NOT_EARN = frozenset({"LDO"})


def is_earn_ticker(raw: str) -> bool:
    asset = raw.upper()
    return asset.startswith(EARN_PREFIX) and len(asset) > len(EARN_PREFIX) and asset not in NOT_EARN


def binance_asset(raw: str) -> str:
    asset = raw.upper()
    if is_earn_ticker(asset):
        asset = asset[len(EARN_PREFIX):]
    return RENAMED.get(asset, asset)
