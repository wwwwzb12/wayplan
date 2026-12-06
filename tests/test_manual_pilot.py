"""Synthetic end-to-end tests only; no live railway data is asserted here."""

from copy import deepcopy
from datetime import date
from decimal import Decimal
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from routepilot.cli import main
from routepilot.coverage import assess_coverage
from routepilot.importing import DataImportError, load_bundle, parse_bundle
from routepilot.models import SearchRequest
from routepilot.sqlite_data import SQLiteDataProvider, SQLiteStore
from routepilot.validation import validate_file
from tests.data_fixtures import AS_OF
from tests.pilot_fixtures import pilot_dataset, write_csv_bundle

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".codeartsdoer/skills/routepilot/scripts/plan_route.py"


@pytest.fixture(scope="module")
def adapter():
    spec = importlib.util.spec_from_file_location("pilot_adapter", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare(tmp_path, payload=None):
    path = tmp_path / "manual.sqlite"
    data = payload if payload is not None else pilot_dataset(declared_real=True)
    SQLiteStore(path).import_bundle(parse_bundle(data))
    return path, dict(origin_city="长沙", destination_city="北京", departure_date="2026-10-18",
                      budget="300.00", max_transfers=2, provider="sqlite", db_path=str(path),
                      source_id=data["source"]["id"], as_of=AS_OF.isoformat())


def test_blank_templates_never_contain_fake_real_trains():
    directory = ROOT / "templates/manual_pilot/import"
    import csv
    for name in ("stations", "runs", "stops", "offers", "transfers"):
        with (directory / f"{name}.csv").open(encoding="utf-8-sig") as stream:
            assert list(csv.DictReader(stream)) == []
    with pytest.raises(DataImportError):
        load_bundle(directory)  # Unfilled date/source placeholders must fail.


def test_existing_csv_json_import_and_coverage_round_trip(tmp_path):
    payload = pilot_dataset()
    write_csv_bundle(tmp_path / "csv", payload)
    bundle = load_bundle(tmp_path / "csv")
    assert bundle == parse_bundle(payload)
    store = SQLiteStore(tmp_path / "data.sqlite")
    inserted = store.import_bundle(bundle)
    assert inserted.inserted > 0
    assert store.load(payload["source"]["id"]).coverage == bundle.coverage
    repeated = store.import_bundle(bundle)
    assert repeated.inserted == 0 and repeated.unchanged == inserted.inserted


def test_read_only_validation_reuses_importer_and_reports_connections(tmp_path):
    directory = tmp_path / "csv"
    write_csv_bundle(directory, pilot_dataset())
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    result = validate_file(directory, as_of=AS_OF)
    assert result["valid_structure"] and not result["authenticity_verified"]
    assert "DATA_INCOMPLETE" in result["reason_codes"]
    assert result["connections"]["connectable_pairs"] == 2
    assert before == {p.name: p.read_bytes() for p in directory.iterdir()}
    assert not list(tmp_path.glob("*.sqlite"))


@pytest.mark.parametrize("mutation", [
    lambda p: p["offers"][0].update(fare="-1"),
    lambda p: p["offers"][0].update(fare="1.001"),
    lambda p: p["stops"][1].update(arrival="2026-10-18T07:00:00+08:00"),
    lambda p: p["stops"][1].update(arrival="2026-10-18T09:00:00"),
    lambda p: p["stops"][1].update(sequence=9),
    lambda p: p["offers"][0].update(valid_until="2026-10-17T09:00:00+08:00"),
    lambda p: p["offers"][0].update(source_id="wrong"),
    lambda p: p["coverage"].update(completeness="GUARANTEED_NATIONWIDE"),
    lambda p: p["coverage"].update(cities=["长沙", "长沙"]),
    lambda p: p["coverage"].update(start_date="2026-10-30"),
])
def test_validation_rejects_bad_prices_times_metadata_and_coverage(tmp_path, mutation):
    data = pilot_dataset()
    mutation(data)
    write_csv_bundle(tmp_path / "csv", data)
    with pytest.raises((DataImportError, ValueError)):
        validate_file(tmp_path / "csv", as_of=AS_OF)


def test_duplicate_same_record_vs_conflicting_record(tmp_path):
    data = pilot_dataset()
    data["offers"].append(deepcopy(data["offers"][0]))
    write_csv_bundle(tmp_path / "same", data)
    assert validate_file(tmp_path / "same", as_of=AS_OF)["import_report"]["unchanged"] == 1
    data["offers"][-1]["fare"] = "81.00"
    write_csv_bundle(tmp_path / "conflict", data)
    with pytest.raises(DataImportError, match="重复键"):
        validate_file(tmp_path / "conflict", as_of=AS_OF)


def test_partial_found_reports_incomplete_but_preserves_actual_candidates(adapter, tmp_path):
    _, request = prepare(tmp_path)
    result = adapter.handle_request(request)
    assert result["status"] == "data_incomplete" and not result["ok"]
    assert result["engine_status"] == "found" and result["route_found"]
    assert result["reason_codes"][0] == "DATA_INCOMPLETE"
    route = result["recommendations"]["fastest"]
    assert route["total_fare_cny"] == "280.00" and route["transfer_count"] == 2
    assert all(leg["train_code"].startswith("TEST-SYNTHETIC-") for leg in route["legs"])
    assert all(leg["ticket"]["source_id"] == request["source_id"] for leg in route["legs"])
    assert result["data_source"]["verification"] == "IMPORTER_DECLARED_NOT_AUTOMATICALLY_VERIFIED"
    assert result["data_freshness"]["historical_query"]


def test_partial_no_route_two_alternatives_only_from_imported_dataset(adapter, tmp_path):
    db, request = prepare(tmp_path)
    # A separate simulated source exists in the SAME DB but must not be used.
    simulated = pilot_dataset()
    simulated["offers"][-1]["fare"] = "1.00"
    SQLiteStore(db).import_bundle(parse_bundle(simulated))
    result = adapter.handle_request(request | {"max_transfers": 1})
    assert result["status"] == "data_incomplete" and result["engine_status"] == "no_route"
    budget, transfers = (result["alternatives"][d] for d in ("budget", "transfers"))
    assert budget["required_limit"] == "600.00" and transfers["required_limit"] == 2
    assert budget["query"]["max_transfers"] == 1 and transfers["query"]["budget"] == "300.00"
    for item in (budget, transfers):
        assert item["coverage"]["status"] == "DATA_INCOMPLETE"
        for route in item["result"]["pareto"]:
            assert all(leg["ticket"]["source_id"] == request["source_id"] for leg in route["legs"])


@pytest.mark.parametrize("mode,expected", [("missing", "NO_COVERAGE_DECLARATION"),
                                          ("partial", "PARTIAL_COLLECTION"),
                                          ("dates", "DATE_HORIZON_NOT_COVERED"),
                                          ("cities", "CITY_OUTSIDE_DECLARED_SCOPE"),
                                          ("expiry", "COVERAGE_DECLARATION_NOT_FRESH"),
                                          ("quote", "RUNS_WITHOUT_QUOTES")])
def test_coverage_gaps_are_explicit(adapter, tmp_path, mode, expected):
    data = pilot_dataset(declared_real=True, completeness="DECLARED_COMPLETE")
    if mode == "missing":
        data.pop("coverage")
    elif mode == "partial":
        data["coverage"]["completeness"] = "PARTIAL"
    elif mode == "dates":
        data["coverage"]["end_date"] = "2026-10-18"
    elif mode == "cities":
        data["coverage"]["cities"] = ["武汉", "郑州"]
    elif mode == "expiry":
        data["coverage"]["valid_until"] = "2026-10-17T11:00:00+08:00"
    else:
        data["offers"].pop()
    _, request = prepare(tmp_path, data)
    result = adapter.handle_request(request)
    assert result["status"] == "data_incomplete" and expected in result["coverage"]["reason_codes"]


@pytest.mark.parametrize("mode,data_status", [("expired", "data_expired"), ("unknown", "inventory_unknown"),
                                             ("empty", "data_missing")])
def test_insufficient_data_keeps_expiry_inventory_missing_diagnoses(adapter, tmp_path, capsys, mode, data_status):
    data = pilot_dataset(declared_real=True)
    if mode == "expired":
        for rows in [[data["source"]], *(v for v in data.values() if isinstance(v, list))]:
            for row in rows:
                row["valid_until"] = "2026-10-17T11:00:00+08:00"
    elif mode == "unknown":
        for offer in data["offers"]:
            offer["availability"] = "UNKNOWN"
    else:
        data["offers"] = []
    _, request = prepare(tmp_path, data)
    result = adapter.handle_request(request)
    assert result["status"] == "data_incomplete" and result["data_status"] == data_status
    assert result["recommendations"] is None
    assert result["alternatives"]["budget"]["query"] is None
    assert result["alternatives"]["transfers"]["query"] is None
    assert main(["长沙", "北京", "2026-10-18", "--provider", "sqlite", "--db", request["db_path"],
                 "--source-id", request["source_id"], "--as-of", request["as_of"], "--json"]) == 1
    cli = json.loads(capsys.readouterr().out)
    assert cli["status"] == "data_incomplete" and cli["data_status"] == data_status
    assert data_status.upper() in cli["reason_codes"]


def test_unknown_real_city_is_coverage_gap_not_a_mock_fallback(adapter, tmp_path):
    data = pilot_dataset(declared_real=True)
    data["stations"][-1]["city"] = "未覆盖城市"
    _, request = prepare(tmp_path, data)
    result = adapter.handle_request(request)
    assert result["engine_status"] == "unknown_city" and result["status"] == "data_incomplete"
    assert not result["recommendations"] and not result["alternatives"]["triggered"]


def test_declared_complete_is_explicitly_not_software_proof(adapter, tmp_path):
    _, request = prepare(tmp_path, pilot_dataset(declared_real=True, completeness="DECLARED_COMPLETE"))
    result = adapter.handle_request(request)
    assert result["status"] == "found" and result["coverage"]["status"] == "DECLARED_COMPLETE"
    assert not result["coverage"]["completeness_verified_by_software"]


def test_coverage_transaction_update_and_legacy_db(tmp_path):
    data = pilot_dataset()
    store = SQLiteStore(tmp_path / "file.sqlite")
    store.import_bundle(parse_bundle(data))
    changed = deepcopy(data)
    changed["coverage"].update(completeness="DECLARED_COMPLETE")
    with pytest.raises(DataImportError, match="coverage"):
        store.import_bundle(parse_bundle(changed), on_conflict="update")
    changed["coverage"]["fetched_at"] = "2026-10-17T11:00:00+08:00"
    store.import_bundle(parse_bundle(changed), on_conflict="update")
    assert store.load(data["source"]["id"]).coverage["completeness"] == "DECLARED_COMPLETE"
    with store.connect() as connection:
        connection.execute("DROP TABLE source_coverage")  # Simulate old schema-v1, test temp DB only.
    provider = SQLiteDataProvider(store.path, data["source"]["id"], clock=lambda: AS_OF)
    assert provider.inspect()["coverage"] is None


def test_csv_to_sqlite_to_skill_json_separate_processes(tmp_path):
    payload = pilot_dataset(declared_real=True)
    write_csv_bundle(tmp_path / "csv", payload)
    db = tmp_path / "manual.sqlite"
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONPATH=str(ROOT / "src"))

    def run(args, stdin=None):
        process = subprocess.run([sys.executable, *args], input=stdin, capture_output=True, text=True,
                                 encoding="utf-8", env=env, cwd=ROOT)
        assert not process.stderr
        return process.returncode, json.loads(process.stdout)

    code, validation = run(["-m", "routepilot", "validate-data", str(tmp_path / "csv"), "--as-of", AS_OF.isoformat()])
    assert code == 0 and validation["valid_structure"] and not validation["authenticity_verified"]
    assert run(["-m", "routepilot", "import-data", str(tmp_path / "csv"), "--db", str(db), "--json"])[0] == 0
    query = dict(origin_city="长沙", destination_city="北京", departure_date="2026-10-18", budget="300.00",
                 max_transfers=2, provider="sqlite", db_path=str(db), source_id=payload["source"]["id"], as_of=AS_OF.isoformat())
    code, output = run([str(SCRIPT)], json.dumps(query))
    assert code == 1 and output["status"] == "data_incomplete" and output["route_found"]
    assert output["recommendations"]["fastest"]["total_fare_cny"] == "280.00"
    code, cli = run(["-m", "routepilot", "长沙", "北京", "2026-10-18", "--provider", "sqlite", "--db", str(db),
                     "--source-id", payload["source"]["id"], "--budget", "300", "--as-of", AS_OF.isoformat(), "--json"])
    assert code == 1 and cli["coverage"] == output["coverage"]


def test_cli_validator_bad_template_is_structured(capsys):
    assert main(["validate-data", str(ROOT / "templates/manual_pilot/import"), "--json"]) == 2
    assert not json.loads(capsys.readouterr().out)["valid_structure"]


def test_coverage_horizon_is_whole_requested_horizon(tmp_path):
    data = pilot_dataset(declared_real=True, completeness="DECLARED_COMPLETE")
    path, _ = prepare(tmp_path, data)
    view = SQLiteDataProvider(path, data["source"]["id"], clock=lambda: AS_OF).inspect()
    query = SearchRequest("长沙", "北京", date(2026, 10, 18), budget=Decimal(300))
    assert assess_coverage(view, query)["status"] == "DECLARED_COMPLETE"
    view["coverage"]["end_date"] = "2026-10-20"
    assert "DATE_HORIZON_NOT_COVERED" in assess_coverage(view, query)["reason_codes"]


def test_imported_cross_day_candidates_keep_exact_dates(adapter, tmp_path):
    data = pilot_dataset(declared_real=True)
    changes = [("2026-10-18T23:00:00+08:00", "2026-10-19T00:10:00+08:00"),
               ("2026-10-19T00:40:00+08:00", "2026-10-19T02:00:00+08:00"),
               ("2026-10-19T02:30:00+08:00", "2026-10-19T04:00:00+08:00")]
    for index, (departure, arrival) in enumerate(changes):
        data["runs"][index]["operating_date"] = departure[:10]
        data["stops"][index * 2]["departure"] = departure
        data["stops"][index * 2 + 1]["arrival"] = arrival
    _, query = prepare(tmp_path, data)
    result = adapter.handle_request(query | {"earliest_departure": "22:00"})
    route = result["recommendations"]["fastest"]
    assert result["status"] == "data_incomplete" and result["route_found"]
    assert route["arrival"] == "2026-10-19T04:00:00+08:00" and route["duration_minutes"] == 300
    assert all(t["available_minutes"] == 30 for t in route["transfers"])


def test_validation_diagnoses_missed_transfer_without_deleting_valid_trains(adapter, tmp_path):
    data = pilot_dataset(declared_real=True)
    data["stops"][2]["departure"] = "2026-10-18T09:10:00+08:00"
    write_csv_bundle(tmp_path / "csv", data)
    validation = validate_file(tmp_path / "csv", as_of=AS_OF)
    assert validation["valid_structure"] and validation["connections"]["missed_pairs"] == 1
    _, query = prepare(tmp_path, data)
    result = adapter.handle_request(query)
    assert not result["route_found"] and result["status"] == "data_incomplete"
    assert result["alternatives"]["budget"]["required_limit"] == "600.00"
    assert result["alternatives"]["transfers"]["query"] is None


def test_missing_cross_station_rule_cannot_be_filled_by_mock_rules(adapter, tmp_path):
    data = pilot_dataset(declared_real=True)
    data["stations"].append(dict(data["stations"][1], id="wh-other", name="测试换乘站"))
    data["stops"][2]["station_id"] = "wh-other"
    _, query = prepare(tmp_path, data)
    result = adapter.handle_request(query)
    assert not result["route_found"]
    assert result["alternatives"]["transfers"]["query"] is None


def test_missing_od_quote_in_existing_multistop_run_is_incomplete(adapter, tmp_path):
    data = pilot_dataset(declared_real=True, completeness="DECLARED_COMPLETE")
    data["stops"].insert(1, dict(data["stops"][1], sequence=1, station_id="zz",
                                arrival="2026-10-18T08:20:00+08:00", departure="2026-10-18T08:25:00+08:00"))
    data["stops"][2]["sequence"] = 2
    data["offers"][0]["destination_sequence"] = 2
    _, query = prepare(tmp_path, data)
    result = adapter.handle_request(query)
    assert result["status"] == "data_incomplete"
    assert "OD_INTERVAL_QUOTES_MISSING" in result["coverage"]["reason_codes"]


def test_empty_availability_stays_unknown_and_validator_reports_expiry(tmp_path):
    data = pilot_dataset()
    data["offers"][0]["availability"] = ""
    write_csv_bundle(tmp_path / "csv", data)
    output = validate_file(tmp_path / "csv", as_of=AS_OF)
    assert "INVENTORY_UNKNOWN" in output["reason_codes"]
    output = validate_file(tmp_path / "csv", as_of=AS_OF.replace(day=21))
    assert "DATA_EXPIRED" in output["reason_codes"]


def test_coverage_conflict_rolls_back_other_table_edits(tmp_path):
    data = pilot_dataset()
    store = SQLiteStore(tmp_path / "transaction.sqlite")
    store.import_bundle(parse_bundle(data))
    changed = deepcopy(data)
    changed["stations"][0].update(name="测试新名称", fetched_at="2026-10-17T11:00:00+08:00")
    changed["coverage"]["basis"] = "同时间矛盾"
    with pytest.raises(DataImportError):
        store.import_bundle(parse_bundle(changed), on_conflict="update")
    stored = {s["id"]: s for s in store.load(data["source"]["id"]).tables["stations"]}
    assert stored["cs"]["name"] == data["stations"][0]["name"]


def test_duplicate_fields_in_csv_coverage_json_rejected(tmp_path):
    write_csv_bundle(tmp_path / "csv", pilot_dataset())
    (tmp_path / "csv/coverage.json").write_text('{"cities":[],"cities":[]}', encoding="utf-8")
    with pytest.raises(DataImportError, match="字段重复"):
        load_bundle(tmp_path / "csv")
