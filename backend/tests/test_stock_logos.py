"""The stocks' logos: the right company's file or none, and a download that never depends on what is held."""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest
import requests
from fastapi.testclient import TestClient

from backend import stock_logos
from backend.api import app
from backend.config import AppConfig
from backend.stock_logos import LogoDownloadError, copy_set, download, fetch_mark, find_logos

LOGO = '<svg width="56" height="56" xmlns="http://www.w3.org/2000/svg"><path d="M0 0h56v56H0z"/></svg>'
LETTERS = '<svg width="48px" height="40px"><text>VT</text></svg>'


def position(symbol, currency="USD", category="Stock", name="SOME COMPANY"):
    return {"conid": f"id-{symbol}", "symbol": symbol, "name": name, "category": category, "currency": currency,
            "quantity": 1.0, "worth_chf": 100.0}


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "data" / "stock_logos"
    folder.mkdir(parents=True)
    return folder


def found(folder, held):
    file = find_logos(folder, [held]).get(held["conid"])
    return file and file.name


class TestFinding:

    def test_a_stock_in_dollars_by_its_ticker(self, folder):
        (folder / "ACME.svg").write_text(LOGO)
        (folder / "BRK.B.svg").write_text(LOGO)
        assert found(folder, position("ACME")) == "ACME.svg"
        assert found(folder, position("BRK B")) == "BRK.B.svg"
        assert found(folder, position("NONE")) is None

    def test_a_ticker_elsewhere_never_shows_the_us_company_of_the_same_letters(self, folder):
        for name in ("BAER", "NVS"):
            (folder / f"{name}.svg").write_text(LOGO)
        assert found(folder, position("BAER", "CHF")) is None
        assert found(folder, position("BAER", "CAD")) is None
        assert found(folder, position("NOVN", "CHF")) == "NVS.svg"

    def test_a_fund_shows_its_issuer_and_never_a_company_of_its_ticker(self, folder):
        for name in ("fund-amundi", "ABCD"):
            (folder / f"{name}.svg").write_text(LOGO)
        assert found(folder, position("ABCD", "EUR", "ETF", "AMUNDI PRIME GLOBAL")) == "fund-amundi.svg"
        assert found(folder, position("ABCD", "USD", "ETF", "UNKNOWN ISSUER FUND")) is None
        assert found(folder, position("ABCD", "USD", "ETF", "")) is None

    def test_a_logo_named_by_hand_wins_and_stays_inside_the_folder(self, folder):
        (folder / "ACME.svg").write_text(LOGO)
        (folder.parent / "secret.svg").write_text(LOGO)
        folder.with_suffix(".json").write_text(json.dumps({"FAR": "ACME", "BAD": "../secret"}))
        assert found(folder, position("FAR", "CAD")) == "ACME.svg"
        assert found(folder, position("BAD", "CAD")) is None

    def test_every_file_the_tables_name_is_a_mark_downloaded_or_a_ticker_of_the_set(self):
        marks = {name.rsplit(".", 1)[0] for name in stock_logos.MARKS}
        named = {*stock_logos.SWISS.values(), *stock_logos.ISSUERS.values()}
        assert marks == {name for name in named if "-" in name}


class TestDownload:

    @staticmethod
    def clone(checkout):
        (checkout / "ACME.svg").write_text(LOGO)
        (checkout / "VTI.svg").write_text(LETTERS)
        (checkout / "LINK.svg").symlink_to(checkout / "ACME.svg")
        return checkout

    def test_keeps_real_logos_only_and_makes_them_scale(self, tmp_path):
        source, target = tmp_path / "set", tmp_path / "logos"
        source.mkdir()
        target.mkdir()
        self.clone(source)
        (source / "BOXED.svg").write_text('<svg viewBox="0 0 9 9"/>')
        (source / "SIZELESS.svg").write_text("<svg/>")
        assert copy_set(source, target) == 3
        assert sorted(f.name for f in target.iterdir()) == ["ACME.svg", "BOXED.svg", "SIZELESS.svg"]
        assert 'viewBox="0 0 56 56"' in (target / "ACME.svg").read_text()
        assert (target / "BOXED.svg").read_text() == '<svg viewBox="0 0 9 9"/>'
        assert (target / "SIZELESS.svg").read_text() == "<svg/>"

    def test_replaces_the_folder_and_keeps_a_mark_that_no_longer_answers(self, folder):
        (folder / "OLD.svg").write_text(LOGO)
        (folder / "fund-hsbc.svg").write_text("kept")

        def fetch(url):
            if "hsbc" in url or "sgs" in url:
                raise requests.ConnectionError("down")
            return b"mark"

        count, failed = download(folder, self.clone, fetch)
        assert failed == ["fund-hsbc.svg", "swiss-sgs.png"]
        assert count == len(stock_logos.MARKS)  # ACME, and every mark but the one never had
        assert (folder / "fund-hsbc.svg").read_text() == "kept"
        assert (folder / "fund-vanguard.svg").read_bytes() == b"mark"
        assert not (folder / "OLD.svg").exists()
        assert [f.name for f in folder.parent.iterdir()] == ["stock_logos"]

    def test_a_set_that_cannot_be_had_leaves_the_logos_alone(self, folder):
        (folder / "OLD.svg").write_text(LOGO)

        def refused(checkout):
            raise subprocess.CalledProcessError(128, "git", stderr="no such host")

        with pytest.raises(LogoDownloadError, match="no such host"):
            download(folder, refused, lambda url: b"mark")
        with pytest.raises(LogoDownloadError, match="no logo"):
            download(folder, lambda checkout: checkout, lambda url: b"mark")
        assert (folder / "OLD.svg").exists()

    def test_the_whole_set_is_asked_for_at_a_fixed_commit(self, tmp_path, monkeypatch):
        asked = []
        monkeypatch.setattr(stock_logos.subprocess, "run", lambda args, **_: asked.append(args[3:]))
        assert stock_logos.clone_set(tmp_path) == tmp_path / "US Market" / "SVG"
        assert ["sparse-checkout", "set", "--no-cone", "/US Market/SVG/"] in asked
        assert asked[-2][-1] == stock_logos.SET_COMMIT

    def test_a_mark_must_be_an_image_of_a_sane_size(self, monkeypatch):
        def answer(kind, content):
            monkeypatch.setattr(stock_logos.requests, "get", lambda url, timeout: SimpleNamespace(
                headers={"Content-Type": kind}, content=content, raise_for_status=lambda: None))

        answer("image/png", b"png")
        assert fetch_mark("https://example.org/a.png") == b"png"
        answer("text/html", b"<html>")
        with pytest.raises(requests.RequestException, match="not an image"):
            fetch_mark("https://example.org/a.png")
        answer("image/png", b"x" * (stock_logos.MAX_MARK_BYTES + 1))
        with pytest.raises(requests.RequestException, match="too large"):
            fetch_mark("https://example.org/a.png")

    def test_the_command_says_what_it_did(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(stock_logos, "load_config",
                            lambda: AppConfig(project_root=tmp_path, database_file=tmp_path / "x.db"))
        monkeypatch.setattr(stock_logos, "download", lambda folder: (7, ["fund-hsbc.svg"]))
        assert stock_logos.main() == 0
        said = capsys.readouterr()
        assert "7 logos" in said.out and "fund-hsbc.svg" in said.err

        def fails(folder):
            raise LogoDownloadError("no such host")

        monkeypatch.setattr(stock_logos, "download", fails)
        assert stock_logos.main() == 1
        assert "no such host" in capsys.readouterr().err


class TestApi:

    @pytest.fixture
    def client(self, monkeypatch, tmp_path):
        monkeypatch.setattr("backend.api.load_config",
                            lambda: AppConfig(project_root=tmp_path, database_file=tmp_path / "api.db"))
        with TestClient(app) as c:
            app.state.repository.replace_stock_positions([position("ACME"), position("NONE")])
            yield c

    def test_says_which_stocks_have_a_logo_and_serves_it_unable_to_run_a_script(self, client, folder):
        (folder / "ACME.svg").write_text(LOGO)
        listed = {s["asset"]: s["has_logo"] for s in client.get("/stocks/holdings").json()["stocks"]}
        assert listed == {"ACME": True, "NONE": False}
        logo = client.get("/stocks/acme/logo")
        assert logo.text == LOGO
        assert logo.headers["content-type"].startswith("image/svg+xml")
        assert "default-src 'none'" in logo.headers["content-security-policy"]
        assert client.get("/stocks/NONE/logo").status_code == 404
        assert client.get("/stocks/XYZ/logo").status_code == 404

    def test_with_no_logo_downloaded_every_stock_keeps_its_letter(self, client):
        assert not any(s["has_logo"] for s in client.get("/stocks/holdings").json()["stocks"])
