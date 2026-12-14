"""The first list of monthly fixed costs comes from a file outside the repository and never overwrites an edit."""
from __future__ import annotations

import json

import pytest

from backend.config import AppConfig
from backend.database import SQLiteRepository
from backend.fixed_costs import main, seed, validate_cost


@pytest.fixture
def repo(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    repo.initialise_schema()
    yield repo
    repo.close()


def costs_file(tmp_path, content) -> str:
    path = tmp_path / "costs.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


class TestValidateCost:

    def test_the_name_is_trimmed_and_the_amount_rounded_to_centimes(self):
        assert validate_cost("  Health insurance ", 461.449) == ("Health insurance", 461.45)

    @pytest.mark.parametrize("name, amount", [
        ("", 10), (None, 10), ("Phone", 0), ("Phone", -1), ("Phone", "50"), ("Phone", True),
        ("Phone", float("nan")), ("Phone", float("inf")), ("Phone", None),
    ])
    def test_a_missing_name_or_an_amount_that_is_not_above_zero_is_refused(self, name, amount):
        with pytest.raises(ValueError):
            validate_cost(name, amount)


class TestSeed:

    def test_the_costs_in_the_file_are_stored_in_order(self, repo, tmp_path):
        path = costs_file(tmp_path, [{"name": "Phone", "per_month_chf": 50}, {"name": "Petrol", "per_month_chf": 45.5}])

        assert seed(repo, path) == 2
        assert [(c["name"], c["per_month_chf"]) for c in repo.list_fixed_costs()] == [("Phone", 50.0), ("Petrol", 45.5)]

    def test_running_it_again_does_not_undo_an_edit_made_since(self, repo, tmp_path):
        path = costs_file(tmp_path, [{"name": "Phone", "per_month_chf": 50}])
        seed(repo, path)
        phone = repo.list_fixed_costs()[0]
        repo.update_fixed_cost(phone["id"], "Phone", 40.0)
        repo.add_fixed_cost("Gym", 30.0)

        assert seed(repo, path) == 0
        assert [(c["name"], c["per_month_chf"]) for c in repo.list_fixed_costs()] == [("Phone", 40.0), ("Gym", 30.0)]

    def test_a_list_with_a_bad_cost_stores_none_of_it(self, repo, tmp_path):
        path = costs_file(tmp_path, [{"name": "Phone", "per_month_chf": 50}, {"name": "Gym", "per_month_chf": 0}])

        with pytest.raises(ValueError):
            seed(repo, path)
        assert repo.list_fixed_costs() == []

    @pytest.mark.parametrize("content", [{"name": "Phone"}, ["Phone"]])
    def test_a_file_that_is_not_a_list_of_costs_is_refused(self, repo, tmp_path, content):
        with pytest.raises(ValueError):
            seed(repo, costs_file(tmp_path, content))


class TestMain:

    @pytest.fixture(autouse=True)
    def database(self, monkeypatch, tmp_path):
        monkeypatch.setattr("backend.fixed_costs.load_config",
                            lambda: AppConfig(project_root=tmp_path, database_file=tmp_path / "main.db"))

    def stored(self, tmp_path) -> list[str]:
        repo = SQLiteRepository(tmp_path / "main.db")
        try:
            return [c["name"] for c in repo.list_fixed_costs()]
        finally:
            repo.close()

    def test_it_stores_the_file_and_says_how_many(self, tmp_path, capsys):
        assert main([str(costs_file(tmp_path, [{"name": "Phone", "per_month_chf": 50}]))]) == 0

        assert capsys.readouterr().out == "1 costs stored\n"
        assert self.stored(tmp_path) == ["Phone"]

    def test_it_says_nothing_changed_when_costs_are_already_stored(self, tmp_path, capsys):
        path = costs_file(tmp_path, [{"name": "Phone", "per_month_chf": 50}])
        main([str(path)])
        capsys.readouterr()

        assert main([str(path)]) == 0
        assert capsys.readouterr().out == "costs already stored, nothing changed\n"

    def test_it_stores_nothing_and_fails_on_a_bad_file(self, tmp_path, capsys):
        assert main([str(tmp_path / "missing.json")]) == 1
        assert main([str(costs_file(tmp_path, [{"name": "", "per_month_chf": 5}]))]) == 1

        assert "not stored" in capsys.readouterr().err
        assert self.stored(tmp_path) == []
