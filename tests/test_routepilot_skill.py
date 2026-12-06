"""Skill's operational contract: existing engine only, JSON I/O, truthful data states."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

from routepilot.importing import load_bundle, parse_bundle
from routepilot.sqlite_data import SQLiteStore
from tests.data_fixtures import dataset

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".codeartsdoer/skills/routepilot"
SCRIPT = SKILL / "scripts/plan_route.py"
AT = "2026-10-17T12:00:00+08:00"


@pytest.fixture(scope="module")
def adapter():
    spec = importlib.util.spec_from_file_location("routepilot_skill_adapter", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_script(*args, stdin=None, cwd=None, script=SCRIPT):
    process = subprocess.run([sys.executable, str(script), *map(str, args)], input=stdin,
                             text=True, encoding="utf-8", capture_output=True,
                             cwd=cwd or ROOT, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    # json.loads rejects a second object or a stray stdout log automatically.
    output = json.loads(process.stdout)
    assert process.stderr == ""
    return process.returncode, output


def mock_request(**changes):
    return dict(origin_city="北京", destination_city="上海", departure_date="2026-11-01",
                provider="mock", **changes)


def imported_request(tmp_path, payload=None, **changes):
    path = tmp_path / "data.sqlite"
    SQLiteStore(path).import_bundle(parse_bundle(payload or dataset()))
    return dict(origin_city="A", destination_city="C", departure_date="2026-10-18",
                provider="sqlite", db_path=str(path), source_id="sample-mock", as_of=AT) | changes


def test_script_calls_existing_engine_and_preserves_constraints(adapter, monkeypatch):
    from routepilot.search import RouteSearchEngine
    original = RouteSearchEngine.search
    observed = []

    def spy(self, request):
        observed.append(request)
        return original(self, request)

    monkeypatch.setattr(RouteSearchEngine, "search", spy)
    output = adapter.handle_request(mock_request(budget="300.00", max_transfers=2, preference="cheapest",
                                                earliest_departure="07:00", latest_departure="09:00"))
    assert len(observed) == 1
    query = observed[0]
    assert query.origin_city == "北京" and query.max_transfers == 2 and str(query.budget) == "300.00"
    assert query.earliest_departure.hour == 7 and query.latest_departure.hour == 9
    assert output["ok"] and output["status"] == "found"
    assert output["recommendations"]["preferred"] == output["recommendations"]["cheapest"]
    assert output["data_source"]["is_simulated"] and output["data_freshness"]["state"] == "SIMULATED"
    assert output["data_freshness"]["fetched_at"] is None
    for route in output["pareto"]:
        assert float(route["total_fare_cny"]) <= 300 and route["transfer_count"] <= 2
        assert route["departure"][11:16] >= "07:00" and route["departure"][11:16] <= "09:00"


def test_user_november_case_uses_repaired_generated_mock_network():
    code, output = run_script("--input", SKILL / "examples/nov1_changsha_beijing.json")
    assert code == 0 and output["status"] == "found" and output["error"] is None
    route = output["recommendations"]["preferred"]
    assert route["total_fare_cny"] == "480.00" and route["duration_minutes"] == 390
    assert route["transfer_count"] == 0
    assert route["legs"][0]["train_code"] == "MOCK-NORTH-CS-BJ-D"
    assert output["request"]["budget"] == "500.00" and output["request"]["preference"] == "fastest"
    assert output["request"]["max_transfers"] == 2
    assert output["data_source"]["is_simulated"] is True


@pytest.mark.parametrize("change", [{"budget": "100.00"}, {"earliest_departure": "02:00", "latest_departure": "02:10"}])
def test_repaired_mock_skill_still_has_honest_no_route_counterexamples(change):
    payload = json.loads((SKILL / "examples/nov1_changsha_beijing.json").read_text(encoding="utf-8")) | change
    code, output = run_script(stdin=json.dumps(payload, ensure_ascii=False))
    assert code == 1 and output["status"] == "no_route"
    assert output["recommendations"] is None and output["pareto"] == []


@pytest.mark.parametrize("change", [
    {"budget": True}, {"budget": -1}, {"budget": "NaN"}, {"budget": "Infinity"}, {"budget": "1.001"},
    {"budget": []}, {"max_transfers": True}, {"max_transfers": 3}, {"max_transfers": "2"},
    {"min_transfer_minutes": -1}, {"max_journey_minutes": 0}, {"max_journey_minutes": 10 ** 30},
    {"departure_date": "11月1日"}, {"departure_date": "2026-02-30"},
    {"earliest_departure": "24:00"}, {"earliest_departure": "23:00", "latest_departure": "08:00"},
    {"earliest_departure": 8}, {"preference": "whatever"}, {"provider": "12306"},
    {"db_path": "db.sqlite"}, {"schema_version": True}, {"typo": "value"},
    {"origin_city": ""}, {"destination_city": None},
])
def test_parameter_validation_always_returns_structured_error(adapter, change):
    payload = mock_request() | change
    output = adapter.handle_request(payload)
    assert output["status"] == "invalid_request" and not output["ok"]
    assert output["error"]["code"] == "INVALID_REQUEST"
    assert output["recommendations"] is None and output["pareto"] == []


@pytest.mark.parametrize("raw", ["not json", "[]", "null", '{"budget":NaN}',
                                 '{"origin_city":"北京","origin_city":"上海"}'])
def test_bad_json_on_stdin_is_one_json_error(raw):
    code, output = run_script(stdin=raw)
    assert code == 2 and output["status"] == "invalid_request"


def test_utf8_bom_file_and_unrelated_working_directory(tmp_path):
    path = tmp_path / "请求.json"
    path.write_text(json.dumps(mock_request(), ensure_ascii=False), encoding="utf-8-sig")
    code, output = run_script("--input", path, cwd=tmp_path)
    assert code == 0 and output["recommendations"]["fastest"]["legs"]
    assert output["request"]["origin_city"] == "北京"


def test_missing_input_and_unknown_script_arguments():
    assert run_script("--input", "does-not-exist.json")[1]["status"] == "input_error"
    assert run_script("--unrecognized")[1]["status"] == "invalid_request"


def test_skill_copied_outside_project_requires_explicit_core_location(tmp_path):
    copy = tmp_path / "copied/scripts/plan_route.py"
    copy.parent.mkdir(parents=True)
    shutil.copyfile(SCRIPT, copy)
    raw = json.dumps(mock_request())
    assert run_script(stdin=raw, cwd=tmp_path, script=copy)[1]["status"] == "environment_error"
    assert run_script("--project-root", ROOT, stdin=raw, cwd=tmp_path, script=copy)[0] == 0


def test_imported_data_freshness_ticket_and_output_details(adapter, tmp_path):
    payload = imported_request(tmp_path)
    output = adapter.handle_request(payload)
    assert output["status"] == "found" and output["data_freshness"]["state"] == "FRESH"
    assert output["data_freshness"]["historical_query"]
    route = output["recommendations"]["preferred"]
    assert route["total_fare_cny"] == "20.00" and route["arrival"].startswith("2026-10-19")
    ticket = route["legs"][0]["ticket"]
    assert ticket["availability"] == "AVAILABLE" and ticket["source_id"] == "sample-mock"
    assert ticket["fetched_at"] and ticket["effective_valid_until"]
    assert any("模拟" in notice for notice in output["notices"])


@pytest.mark.parametrize("mode,status", [("expired", "data_expired"), ("future", "data_not_yet_valid"),
                                        ("unknown", "inventory_unknown"), ("unavailable", "inventory_unavailable")])
def test_missing_inventory_and_invalid_freshness_never_produce_routes(adapter, tmp_path, mode, status):
    data = dataset()
    if mode in ("unknown", "unavailable"):
        for row in data["offers"]:
            row["availability"] = mode.upper()
    elif mode == "future":
        data["source"]["fetched_at"] = "2026-10-17T13:00:00+08:00"
    request = imported_request(tmp_path, data)
    if mode == "expired":
        request["as_of"] = "2026-10-21T00:00:00+08:00"
    output = adapter.handle_request(request)
    assert output["status"] == status and output["recommendations"] is None and output["pareto"] == []
    assert output["error"] is None


def test_irrelevant_expiration_does_not_turn_success_into_global_expired(adapter, tmp_path):
    data = dataset()
    data["offers"][0]["valid_until"] = AT  # AB expires; explicit AC remains valid.
    output = adapter.handle_request(imported_request(tmp_path, data))
    assert output["status"] == "found"
    assert output["data_freshness"]["state"] == "PARTIALLY_STALE"


def test_no_horizon_data_and_unknown_source_are_explicit(adapter, tmp_path):
    payload = imported_request(tmp_path)
    assert adapter.handle_request(payload | {"departure_date": "2026-11-01"})["status"] == "data_missing"
    assert adapter.handle_request(payload | {"source_id": "missing"})["status"] == "data_missing"
    missing = tmp_path / "absent.sqlite"
    assert adapter.handle_request(payload | {"db_path": str(missing)})["status"] == "data_missing"
    assert not missing.exists()


def test_invalid_database_and_empty_source_do_not_crash(adapter, tmp_path):
    bad = tmp_path / "bad.sqlite"
    bad.write_bytes(b"not sqlite")
    request = dict(origin_city="A", destination_city="C", departure_date="2026-10-18", provider="sqlite",
                   db_path=str(bad), source_id="sample-mock", as_of=AT)
    assert adapter.handle_request(request)["status"] == "data_error"
    empty = tmp_path / "empty.sqlite"
    source = dataset()["source"]
    SQLiteStore(empty).import_bundle(parse_bundle({"schema_version": 1, "source": source}))
    assert adapter.handle_request(request | {"db_path": str(empty)})["status"] == "data_missing"


def test_unknown_city_and_unexpected_engine_exception_are_not_fabricated(adapter, monkeypatch):
    from routepilot.search import RouteSearchEngine
    assert adapter.handle_request(mock_request() | {"origin_city": "不存在"})["status"] == "unknown_city"

    def broken(*args):
        raise RuntimeError("deliberate test failure")

    monkeypatch.setattr(RouteSearchEngine, "search", broken)
    output = adapter.handle_request(mock_request())
    assert output["status"] == "internal_error" and not output["pareto"]


def test_skill_acceptance_import_has_valid_constrained_changsha_route(adapter, tmp_path):
    path = tmp_path / "acceptance.sqlite"
    SQLiteStore(path).import_bundle(load_bundle(ROOT / "examples/import_data/skill_acceptance_mock.json"))
    payload = json.loads((SKILL / "examples/imported_acceptance.json").read_text(encoding="utf-8"))
    payload["db_path"] = str(path)
    output = adapter.handle_request(payload)
    assert output["ok"] and output["data_source"]["is_simulated"]
    route = output["recommendations"]["preferred"]
    assert route["total_fare_cny"] == "340.00" and route["duration_minutes"] == 420
    assert route["transfer_count"] == 1
    assert [leg["train_code"] for leg in route["legs"]] == ["MOCK-SKILL-CS-ZZ", "MOCK-SKILL-ZZ-BJ"]
    transfer = route["transfers"][0]
    assert transfer["from_station"]["name"] == "郑州东"
    assert transfer["available_minutes"] == 30 and transfer["minimum_minutes"] == 20
    assert len(output["pareto"]) == 2  # Zero-transfer direct ride remains a tradeoff.


def test_script_uses_one_imported_snapshot_for_search_and_freshness(adapter, tmp_path, monkeypatch):
    from routepilot.sqlite_data import SQLiteDataProvider
    original = SQLiteDataProvider.inspect
    calls = []

    def spy(self):
        calls.append(self.source_id)
        return original(self)

    monkeypatch.setattr(SQLiteDataProvider, "inspect", spy)
    output = adapter.handle_request(imported_request(tmp_path))
    assert output["ok"] and calls == ["sample-mock"]


def test_import_zip_contains_skill_root_and_no_private_runtime_artifacts(tmp_path):
    from scripts.package_routepilot_skill import package_skill
    path = tmp_path / "routepilot.zip"
    package_skill(SKILL, path)
    with ZipFile(path) as archive:
        names = set(archive.namelist())
        assert "routepilot/SKILL.md" in names and "routepilot/scripts/plan_route.py" in names
        assert "routepilot/references/protocol.md" in names
        assert all(name.startswith("routepilot/") for name in names)
        assert not any(part in name for name in names for part in ("__pycache__", ".sqlite", ".venv", "src/routepilot"))


@pytest.mark.parametrize("change", [
    {"alternative_budget_ceiling": True}, {"alternative_budget_ceiling": None},
    {"alternative_budget_ceiling": "NaN"}, {"alternative_budget_ceiling": "1.001"},
    {"alternative_budget_ceiling": -1}, {"alternative_max_transfers": True},
    {"alternative_max_transfers": "4"}, {"alternative_max_transfers": 7},
    {"alternative_max_transfers": -1}, {"max_transfers": 5, "alternative_max_transfers": 4},
])
def test_alternative_limit_validation(adapter, change):
    output = adapter.handle_request(mock_request() | change)
    assert output["status"] == "invalid_request" and output["error"]


def test_mock_skill_both_alternatives_and_selected_requery():
    payload = dict(origin_city="长沙", destination_city="北京", departure_date="2026-11-01",
                   budget="180.00", max_transfers=2, provider="mock")
    code, output = run_script(stdin=json.dumps(payload))
    assert code == 1 and not output["ok"] and output["status"] == "no_route"
    assert output["recommendations"] is None and output["request"]["budget"] == "180.00"
    alts = output["alternatives"]
    assert alts["triggered"] and all(alts[d]["status"] == "found" for d in ("budget", "transfers"))
    assert alts["budget"]["required_limit"] == "188.00" and alts["budget"]["increase"] == "8.00"
    assert alts["transfers"]["required_limit"] == 3 and alts["transfers"]["increase"] == 1
    for direction in ("budget", "transfers"):
        item = alts[direction]
        assert item["satisfies_original_constraints"] is False
        assert item["data_freshness"]["state"] == "SIMULATED"
        assert item["result"]["data_source"]["is_simulated"]
        if direction == "budget":
            assert item["query"]["max_transfers"] == 2
        else:
            assert item["query"]["budget"] == "180.00"
        selected_code, selected = run_script(stdin=json.dumps(item["query"]))
        assert selected_code == 0 and selected["ok"]
        assert selected["alternatives"]["triggered"] is False


def test_skill_imported_alternative_shares_one_inspection(adapter, tmp_path, monkeypatch):
    from routepilot.sqlite_data import SQLiteDataProvider
    original, calls = SQLiteDataProvider.inspect, []

    def spy(self):
        calls.append(self.source_id)
        return original(self)

    monkeypatch.setattr(SQLiteDataProvider, "inspect", spy)
    payload = imported_request(tmp_path, budget="5.00", max_transfers=0)
    output = adapter.handle_request(payload)
    assert output["status"] == "no_route" and calls == ["sample-mock"]
    budget, transfers = (output["alternatives"][key] for key in ("budget", "transfers"))
    assert budget["required_limit"] == "20.00" and budget["increase"] == "15.00"
    assert transfers["status"] == "no_route"
    assert budget["data_freshness"]["historical_query"]
    assert budget["result"]["recommendations"]["fastest"]["legs"][0]["ticket"]["availability"] == "AVAILABLE"
    assert budget["query"]["db_path"] == payload["db_path"] and budget["query"]["as_of"] == AT
    selected = adapter.handle_request(budget["query"])
    assert selected["ok"] and selected["recommendations"]["fastest"]["arrival"].startswith("2026-10-19")


@pytest.mark.parametrize("mode,status", [("expired", "data_expired"), ("future", "data_not_yet_valid"),
                                        ("unknown", "inventory_unknown"), ("unavailable", "inventory_unavailable"),
                                        ("missing", "data_missing")])
def test_alternatives_cannot_cure_missing_expired_or_unknown_data(adapter, tmp_path, mode, status):
    data = dataset()
    if mode in ("unknown", "unavailable"):
        for offer in data["offers"]:
            offer["availability"] = mode.upper()
    if mode == "future":
        data["source"]["fetched_at"] = "2026-10-17T13:00:00+08:00"
    payload = imported_request(tmp_path, data, budget="5.00", max_transfers=0)
    if mode == "expired":
        payload["as_of"] = "2026-10-21T00:00:00+08:00"
    if mode == "missing":
        payload["departure_date"] = "2026-11-01"
    output = adapter.handle_request(payload)
    assert output["status"] == status and not output["ok"]
    for direction in ("budget", "transfers"):
        entry = output["alternatives"][direction]
        assert entry["status"] == status and entry["query"] is None
        assert entry["result"]["recommendations"] is None and not entry["result"]["pareto"]


def test_skill_unknown_city_and_original_success_have_no_alternatives(adapter):
    assert adapter.handle_request(mock_request())["alternatives"]["triggered"] is False
    output = adapter.handle_request(mock_request() | {"origin_city": "missing"})
    assert output["status"] == "unknown_city" and not output["alternatives"]["triggered"]
