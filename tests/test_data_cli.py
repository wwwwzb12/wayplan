import csv
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from routepilot.cli import main
from tests.data_fixtures import dataset

AT = "2026-10-17T12:00:00+08:00"


@pytest.mark.parametrize("file_format", ["json", "csv"])
def test_import_search_inspect_end_to_end(tmp_path, capsys, file_format):
    payload = dataset()
    path = tmp_path / "input.json"
    if file_format == "json":
        path.write_text(json.dumps(payload), encoding="utf-8")
    else:
        path = tmp_path / "csv"
        path.mkdir()
        for table, rows in {"source": [payload["source"]], **{k: v for k, v in payload.items()
                                                            if isinstance(v, list)}}.items():
            if not rows:
                continue
            with (path / f"{table}.csv").open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
    db = str(tmp_path / "rail.sqlite")
    assert main(["import-data", str(path), "--db", db, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["source_id"] == "sample-mock" and report["is_simulated"]
    assert main(["query", "A", "C", "2026-10-18", "--provider", "sqlite", "--db", db,
                 "--source-id", "sample-mock", "--as-of", AT, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["recommendations"]["cheapest"]["total_fare_cny"] == "20.00"
    ticket = result["recommendations"]["cheapest"]["legs"][0]["ticket"]
    assert ticket["availability"] == "AVAILABLE" and ticket["source_id"] == "sample-mock"
    assert ticket["valid_until"]
    assert result["data_source"]["is_simulated"] is True
    assert main(["data-status", "--db", db, "--source-id", "sample-mock", "--as-of", AT, "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert all(o["eligible"] for o in status["tables"]["offers"])
    assert main(["data-status", "--db", db, "--as-of", AT]) == 0
    assert json.loads(capsys.readouterr().out)["sources"][0]["is_simulated"] is True


def test_cli_expired_records_and_unknown_inventory_are_visible(tmp_path, capsys):
    payload = dataset()
    payload["offers"][2]["availability"] = "UNKNOWN"
    path = tmp_path / "file.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    db = str(tmp_path / "rail.sqlite")
    assert main(["import-data", str(path), "--db", db]) == 0
    capsys.readouterr()
    assert main(["A", "C", "2026-10-18", "--provider", "sqlite", "--db", db,
                 "--source-id", "sample-mock", "--as-of", AT, "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["recommendations"] is None
    assert main(["data-status", "--db", db, "--source-id", "sample-mock",
                 "--as-of", "2026-10-21T00:00:00+08:00", "--json"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["source"]["expired"] is True
    assert all(o["expired"] and not o["eligible"] for o in view["tables"]["offers"])


def test_invalid_import_and_provider_selection_are_reported(tmp_path, capsys):
    path = tmp_path / "bad.json"
    path.write_text('{"schema_version":1,"source":{}}', encoding="utf-8")
    db = str(tmp_path / "missing.sqlite")
    assert main(["import-data", str(path), "--db", db, "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["issues"][0]["table"] == "source"
    assert not Path(db).exists()
    assert main(["data-status", "--db", db, "--json"]) == 2
    assert not Path(db).exists()
    for args in (["--provider", "sqlite"], ["--db", db]):
        with pytest.raises(SystemExit) as error:
            main(["A", "C", "2026-10-18", *args])
        assert error.value.code == 2


def test_packaged_cli_import_then_query_in_separate_processes(tmp_path):
    path = tmp_path / "input.json"
    path.write_text(json.dumps(dataset()), encoding="utf-8")
    db = str(tmp_path / "rail.sqlite")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    # Tests also work before installation: pass the actual source tree explicitly.
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")

    def run(*args):
        return subprocess.run([sys.executable, "-m", "routepilot", *args], env=env,
                              text=True, encoding="utf-8", capture_output=True, check=True)

    imported = json.loads(run("import-data", str(path), "--db", db, "--json").stdout)
    result = json.loads(run("A", "C", "2026-10-18", "--provider", "sqlite", "--db", db,
                            "--source-id", imported["source_id"], "--as-of", AT, "--json").stdout)
    assert result["status"] == "found"
    assert result["recommendations"]["fastest"]["arrival"].startswith("2026-10-19")
