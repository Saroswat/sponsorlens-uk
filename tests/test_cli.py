import json

import pytest
from typer.testing import CliRunner

from sponsorlens.cli import app
from sponsorlens.config import get_settings
from sponsorlens.search import clear_index_cache

runner = CliRunner()


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    clear_index_cache()
    yield
    get_settings.cache_clear()
    clear_index_cache()


def test_ingest_local_file_then_search_and_changes(sample_csv):
    res = runner.invoke(app, ["ingest", "--file", str(sample_csv)])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output[res.output.index("{") :])["licence_count"] == 42

    res = runner.invoke(app, ["search", "Tesco Stores Ltd", "--town", "Welwyn Garden City"])
    assert res.exit_code == 0, res.output
    assert "Tesco Stores Limited [town match]" in res.output

    res = runner.invoke(app, ["search", "Pho Le Vietnamese Restaurant", "--json"])
    payload = json.loads(res.output)
    assert payload["candidates"][0]["matched_on"] == "trading_name"

    res = runner.invoke(app, ["changes"])
    assert res.exit_code == 0
    assert "(baseline)" in res.output


def test_search_before_ingest_explains(tmp_path):
    res = runner.invoke(app, ["search", "Tesco"])
    assert res.exit_code == 1
    assert "ingest" in res.output
