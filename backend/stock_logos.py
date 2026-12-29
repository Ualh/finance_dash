"""The logo shown beside each stock, from files on this machine.

    python -m backend.stock_logos

fills `data/stock_logos/` (git-ignored) once; run it again to refresh. It downloads the same files
whatever is held: a whole public set of US-listed companies, and a fixed list of fund issuers and Swiss
companies that set lacks. So no website learns what is held, and the page itself asks none.

The set names files by US ticker, and the same letters are often another company elsewhere (BAER is Julius
Bär in Zurich and Bridger Aerospace in New York). So a ticker is only looked up as it is for a stock in
dollars; a Swiss one goes through `SWISS`, and a fund shows its issuer's mark. A stock none of these cover
can be named by hand in `data/stock_logos.json`: {"<ticker held>": "<file name without its ending>"}.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional

import requests

from backend.config import load_config

SET_URL = "https://github.com/ShaadyEmad/ticker-logos.git"
SET_COMMIT = "880d2c97ba7b60c3216e4612d48864d9f5f767b5"
SET_FOLDER = "US Market/SVG"
ENDINGS = (".svg", ".png", ".jpg")
MAX_MARK_BYTES = 200_000

_ICON = "https://logoapi.sh/icon/"
_SITE_ICON = "https://www.google.com/s2/favicons?sz=128&domain="
# Marks the set lacks, by file name. Names hold a dash, which no ticker does.
MARKS = {
    "fund-vanguard.svg": _ICON + "vanguard.com.svg",
    "fund-amundi.svg": _ICON + "amundi.com.svg",
    "fund-hsbc.svg": _ICON + "hsbc.com.svg",
    "fund-swisscanto.svg": _ICON + "swisscanto.com.svg",
    "swiss-life.svg": _ICON + "swisslife.com.svg",
    "swiss-partners-group.jpg": _SITE_ICON + "partnersgroup.com",
    "swiss-geberit.png": _SITE_ICON + "geberit.com",
    "swiss-sgs.png": _SITE_ICON + "sgs.com",
}

# The large companies of the Swiss exchange: ticker there -> file.
SWISS = {
    "ABBN": "ABBNY", "ALC": "ALC", "CFR": "CFRUY", "GEBN": "swiss-geberit", "GIVN": "GVDNY", "HOLN": "HCMLY",
    "KNIN": "KHNGY", "LOGN": "LOGI", "LONN": "LZAGY", "NESN": "NSRGY", "NOVN": "NVS", "PGHN": "swiss-partners-group",
    "ROG": "RHHBY", "SCHP": "SCHYY", "SCMN": "SCMWY", "SDZ": "SDZNY", "SGSN": "swiss-sgs", "SIKA": "SXYAY",
    "SLHN": "swiss-life", "SOON": "SONVY", "SREN": "SSREY", "UBSG": "UBS", "UHR": "SWGAY", "ZURN": "ZURVY",
}

# How IBKR starts a fund's name -> its issuer's file.
ISSUERS = {
    "VANGUARD": "fund-vanguard", "VG": "fund-vanguard", "AMUNDI": "fund-amundi", "HSBC": "fund-hsbc",
    "SWISSCANTO": "fund-swisscanto", "ISHARES": "BLK", "ISHR": "BLK", "XTRACKERS": "DB", "X": "DB",
    "INVESCO": "IVZ", "SPDR": "STT", "UBS": "UBS", "WISDOMTREE": "WT", "SCHWAB": "SCHW",
}


class LogoDownloadError(RuntimeError):
    """The set could not be downloaded; the logos already here are untouched."""


def _named_by_hand(folder: Path) -> dict[str, str]:
    file = folder.with_suffix(".json")
    return json.loads(file.read_text()) if file.is_file() else {}


def _file_name(position: dict, by_hand: dict[str, str]) -> Optional[str]:
    symbol = position["symbol"].upper()
    if symbol in by_hand:
        return by_hand[symbol]
    if position["category"] == "ETF":
        words = position["name"].upper().split()
        return ISSUERS.get(words[0]) if words else None
    if position["currency"] == "CHF":
        return SWISS.get(symbol)
    # IBKR writes a share class after a space ("BRK B"), the set after a dot.
    return symbol.replace(" ", ".") if position["currency"] == "USD" else None


def find_logos(folder: Path, positions: list[dict]) -> dict[str, Path]:
    """The logo file of each position that has one, by conid."""
    by_hand = _named_by_hand(folder)
    found = {}
    for position in positions:
        name = _file_name(position, by_hand)
        if not name or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            continue
        file = next((f for f in (folder / f"{name}{ending}" for ending in ENDINGS) if f.is_file()), None)
        if file:
            found[position["conid"]] = file
    return found


# --- Download -------------------------------------------------------------------------------

def _scalable(svg: str) -> str:
    """The SVG with a viewBox, so every browser scales it to the disc instead of cropping it."""
    root = re.search(r"<svg\b[^>]*>", svg)
    if not root or "viewBox" in root[0]:
        return svg
    width, height = (re.search(rf'\b{side}="([\d.]+)(?:px)?"', root[0]) for side in ("width", "height"))
    if not width or not height:
        return svg
    return svg.replace("<svg", f'<svg viewBox="0 0 {width[1]} {height[1]}"', 1)


def copy_set(source: Path, target: Path) -> int:
    """Copy the set's real logos; it fills its gaps with drawn letters, which the page does better itself."""
    copied = 0
    for file in sorted(source.glob("*.svg")):
        if file.is_symlink():
            continue
        svg = file.read_text(encoding="utf-8", errors="replace")
        if "<svg" in svg and "<text" not in svg:
            (target / file.name).write_text(_scalable(svg), encoding="utf-8")
            copied += 1
    return copied


def clone_set(into: Path) -> Path:
    """Fetch the set's SVG folder, all of it, at the commit checked for this app."""
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(into), *args], check=True, capture_output=True, text=True, timeout=600)

    git("init", "--quiet")
    git("remote", "add", "origin", SET_URL)
    git("sparse-checkout", "set", "--no-cone", f"/{SET_FOLDER}/")
    git("fetch", "--quiet", "--depth", "1", "--filter=blob:none", "origin", SET_COMMIT)
    git("checkout", "--quiet", "FETCH_HEAD")
    return into / SET_FOLDER


def fetch_mark(url: str) -> bytes:
    response = requests.get(url, timeout=20)
    response.raise_for_status()
    if not response.headers.get("Content-Type", "").startswith("image/"):
        raise requests.RequestException("not an image")
    if len(response.content) > MAX_MARK_BYTES:
        raise requests.RequestException("too large")
    return response.content


def download(folder: Path, clone: Callable[[Path], Path] = clone_set,
             fetch: Callable[[str], bytes] = fetch_mark) -> tuple[int, list[str]]:
    """Fill `folder`, replacing it only once the set is here. Returns how many logos, and the marks that failed.

    A mark that fails keeps the copy already here, if any.
    """
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=".stock_logos-") as scratch:
        checkout, fresh = Path(scratch) / "set", Path(scratch) / "logos"
        checkout.mkdir()
        fresh.mkdir()
        try:
            count = copy_set(clone(checkout), fresh)
        except (OSError, subprocess.SubprocessError) as error:
            raise LogoDownloadError(getattr(error, "stderr", None) or str(error)) from error
        if not count:
            raise LogoDownloadError("the set holds no logo")
        failed = []
        for name, url in MARKS.items():
            try:
                (fresh / name).write_bytes(fetch(url))
            except requests.RequestException:
                failed.append(name)
                if (folder / name).is_file():
                    shutil.copy2(folder / name, fresh / name)
        if folder.exists():
            folder.rename(Path(scratch) / "old")
        fresh.rename(folder)
    return sum(1 for _ in folder.iterdir()), failed


def main() -> int:
    folder = load_config().stock_logos
    try:
        count, failed = download(folder)
    except LogoDownloadError as error:
        print(f"no logo downloaded: {error}", file=sys.stderr)
        return 1
    print(f"{count} logos in {folder}")
    if failed:
        print(f"not answered, try again later: {', '.join(failed)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
