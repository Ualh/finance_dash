"""`control.sh stop --record <dir>` of the verify-finance-dash skill: the proof a verify run leaves behind."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

CONTROL = Path(__file__).resolve().parents[2] / ".claude/skills/verify-finance-dash/scripts/control.sh"
RUN = "record-test"
SHA = "0123456789abcdef0123456789abcdef01234567"
URL = "http://127.0.0.1:4"
STARTED = int(time.time()) - 600


class Run:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.state = tmp_path / "finance-dash-verify" / RUN
        self.proof = tmp_path / "proof"
        self.record_dir = tmp_path / "record"
        self.state.mkdir(parents=True)
        self.proof.mkdir()
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        fake_browser = bin_dir / "chrome-devtools-axi"
        fake_browser.write_text("#!/bin/sh\nexit 0\n")
        fake_browser.chmod(0o755)
        self.env = {**os.environ, "TMPDIR": str(tmp_path), "FD_PROOF_DIR": str(self.proof),
                    "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    def launched(self, *, started_at: int | None = STARTED, server: subprocess.Popen | None = None) -> None:
        lines = [f"pid={server.pid if server else 2**22 + 1}", "port=4", f"url={URL}", f"revision={SHA}"]
        if started_at is not None:
            lines.append(f"started_at={started_at}")
        (self.state / "instance.env").write_text("\n".join(lines) + "\n")

    def picture(self, name: str, *, taken_at: int, content: bytes = b"png") -> Path:
        path = self.proof / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        os.utime(path, (taken_at, taken_at))
        return path

    def stop(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(CONTROL), "stop", RUN, *args], env=self.env, capture_output=True, text=True,
                              timeout=60)

    def record(self, directory: Path | None = None) -> dict:
        return json.loads(((directory or self.record_dir) / "verify-run.json").read_text())


@pytest.fixture
def run(tmp_path):
    return Run(tmp_path)


@pytest.fixture
def server():
    """A process that looks, to control.sh, like the uvicorn that launch started."""
    process = subprocess.Popen(["uvicorn backend.api:app --host 127.0.0.1 --port 4", "300"], executable="sleep",
                               start_new_session=True)
    yield process
    if process.poll() is None:
        process.kill()
    process.wait()


def test_record_names_the_run_and_lists_the_pictures_it_copied(run):
    run.launched()
    shot = run.picture("01-overview.png", taken_at=STARTED + 30)

    before = int(time.time())
    result = run.stop("--record", str(run.record_dir))

    assert result.returncode == 0, result.stderr
    record = run.record()
    assert record["schema"] == 1
    assert record["skill"] == "verify-finance-dash"
    assert record["git_sha"] == SHA
    assert record["app_url"] == URL
    assert record["started_at"] == STARTED
    assert before <= record["stopped_at"] <= int(time.time()) + 1
    assert record["screenshots"] == ["01-overview.png"]
    assert (run.record_dir / "01-overview.png").read_bytes() == b"png"
    assert (run.record_dir / "01-overview.png").stat().st_mtime == shot.stat().st_mtime


def test_stopped_at_is_rounded_up_so_a_picture_taken_in_the_last_second_counts(run):
    run.launched()
    run.picture("01-last-second.png", taken_at=int(time.time()))

    run.stop("--record", str(run.record_dir))

    assert run.record()["stopped_at"] >= (run.record_dir / "01-last-second.png").stat().st_mtime


def test_records_into_the_proof_folder_itself(run):
    run.launched()
    run.picture("01-overview.png", taken_at=STARTED + 30)

    result = run.stop("--record", str(run.proof))

    assert result.returncode == 0, result.stderr
    assert run.record(run.proof)["screenshots"] == ["01-overview.png"]
    assert (run.proof / "01-overview.png").read_bytes() == b"png"


def test_keeps_a_picture_in_a_subfolder_under_its_relative_name(run):
    run.launched()
    run.picture("crypto/02-coins.webm", taken_at=STARTED + 40)

    run.stop("--record", str(run.record_dir))

    assert run.record()["screenshots"] == ["crypto/02-coins.webm"]
    assert (run.record_dir / "crypto/02-coins.webm").is_file()


def test_other_files_of_the_proof_folder_are_not_copied(run):
    run.launched()
    run.picture("01-overview.png", taken_at=STARTED + 30)
    (run.proof / "transcript.md").write_text("commands")

    run.stop("--record", str(run.record_dir))

    assert sorted(p.name for p in run.record_dir.iterdir()) == ["01-overview.png", "verify-run.json"]


def test_no_picture_means_no_record_and_a_plain_message(run):
    run.launched()
    (run.proof / "transcript.md").write_text("commands")

    result = run.stop("--record", str(run.record_dir))

    assert result.returncode != 0
    assert "no record was written because no picture was taken" in result.stderr
    assert not (run.record_dir / "verify-run.json").exists()


def test_a_picture_from_before_the_run_or_an_empty_one_is_not_a_picture_of_it(run):
    run.launched()
    run.picture("old.png", taken_at=STARTED - 100)
    run.picture("empty.png", taken_at=STARTED + 30, content=b"")

    result = run.stop("--record", str(run.record_dir))

    assert result.returncode != 0
    assert not (run.record_dir / "verify-run.json").exists()
    assert not (run.record_dir / "old.png").exists()


def test_cleaning_up_comes_first_even_when_no_record_can_be_written(run, server):
    run.launched(server=server)

    result = run.stop("--record", str(run.record_dir))

    assert result.returncode != 0
    assert server.wait(timeout=10) is not None
    assert not run.state.exists()


def test_stop_cleans_up_when_it_writes_a_record(run, server):
    run.launched(server=server)
    run.picture("01-overview.png", taken_at=STARTED + 30)

    result = run.stop("--record", str(run.record_dir))

    assert result.returncode == 0, result.stderr
    assert server.wait(timeout=10) is not None
    assert not run.state.exists()


def test_a_run_launched_before_start_times_were_kept_cannot_be_recorded(run):
    run.launched(started_at=None)
    run.picture("01-overview.png", taken_at=STARTED + 30)

    result = run.stop("--record", str(run.record_dir))

    assert result.returncode != 0
    assert "no record was written" in result.stderr
    assert not (run.record_dir / "verify-run.json").exists()
    assert not run.state.exists()


def test_without_record_stop_writes_nothing(run):
    run.launched()
    run.picture("01-overview.png", taken_at=STARTED + 30)

    result = run.stop()

    assert result.returncode == 0, result.stderr
    assert not run.state.exists()
    assert not run.record_dir.exists()
    assert not (run.proof / "verify-run.json").exists()


def test_record_without_a_folder_is_refused_before_anything_is_stopped(run):
    run.launched()

    result = run.stop("--record")

    assert result.returncode != 0
    assert "--record needs a folder" in result.stderr
    assert run.state.exists()


def test_an_unknown_option_is_refused_before_anything_is_stopped(run):
    run.launched()

    result = run.stop("--recrod", str(run.record_dir))

    assert result.returncode != 0
    assert "unknown option" in result.stderr
    assert run.state.exists()
