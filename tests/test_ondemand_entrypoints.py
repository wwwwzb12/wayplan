"""Skill and CLI end-to-end, all using synthetic local provider data only."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".codeartsdoer/skills/routepilot/scripts/plan_route.py"


@pytest.fixture(scope="module")
def adapter():
    spec = importlib.util.spec_from_file_location("ondemand_skill_adapter", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def payload(tmp_path, **changes):
    return dict(origin_city="长沙", destination_city="北京", departure_date="2026-11-01",
                provider="ondemand", budget="500", max_transfers=2, preference="fastest",
                cache_path=str(tmp_path / "mock-cache.sqlite")) | changes


def test_skill_minimal_request_uses_on_demand_and_existing_engine(adapter, tmp_path, monkeypatch):
    from routepilot.search import RouteSearchEngine
    original = RouteSearchEngine.search
    requests = []

    def spy(self, request):
        requests.append(request)
        return original(self, request)

    monkeypatch.setattr(RouteSearchEngine, "search", spy)
    output = adapter.handle_request(payload(tmp_path))
    assert output["ok"] and output["status"] == "found"
    assert len(requests) == 1 and requests[0].budget == 500 and requests[0].max_transfers == 2
    assert output["data_source"]["is_simulated"]
    assert output["data_freshness"]["observations"]
    assert output["request"]["provider"] == "ondemand"
    assert output["recommendations"]["fastest"]["total_fare_cny"] == "480.00"


@pytest.mark.parametrize("changes", [{"db_path": "bad.sqlite"}, {"source_id": "real"},
                                     {"as_of": "2026-10-17T12:00:00+08:00"}, {"cache_path": ""}])
def test_skill_disallows_mixing_sources(adapter, tmp_path, changes):
    output = adapter.handle_request(payload(tmp_path, **changes))
    assert output["status"] == "invalid_request"


def test_skill_outside_topology_is_incomplete(adapter, tmp_path):
    output = adapter.handle_request(payload(tmp_path, origin_city="广州"))
    assert output["status"] == "data_incomplete" and not output["ok"]
    assert "TOPOLOGY_INCOMPLETE" in output["reason_codes"]
    assert not output["recommendations"]


def test_skill_both_alternative_directions_remain_in_same_source(adapter, tmp_path):
    output = adapter.handle_request(payload(tmp_path, budget="300", max_transfers=0))
    assert output["status"] == "no_route" and output["alternatives"]["triggered"]
    budget = output["alternatives"]["budget"]
    transfers = output["alternatives"]["transfers"]
    assert budget["status"] == transfers["status"] == "found"
    assert budget["query"]["provider"] == transfers["query"]["provider"] == "ondemand"
    assert budget["query"]["max_transfers"] == 0 and transfers["query"]["budget"] == "300"
    for entry in (budget, transfers):
        assert entry["result"]["data_source"]["id"] == output["data_source"]["id"]
        rerun = adapter.handle_request(entry["query"])
        assert rerun["status"] == "found", rerun


@pytest.mark.parametrize("json_mode", [True, False])
def test_cli_on_demand(json_mode, tmp_path):
    args = [sys.executable, "-m", "routepilot", "长沙", "北京", "2026-11-01", "--provider", "ondemand",
            "--cache-db", str(tmp_path / "cache.sqlite"), "--budget", "500", "--preference", "fastest"]
    if json_mode:
        args.append("--json")
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    if json_mode:
        output = json.loads(result.stdout)
        assert output["status"] == "found" and output["acquisition"]["stats"]["provider_calls"] > 0
    else:
        assert "模拟" in result.stdout and "MOCK-NORTH-CS-BJ-D" in result.stdout


def test_skill_script_json_io(tmp_path):
    path = tmp_path / "request.json"
    path.write_text(json.dumps(payload(tmp_path), ensure_ascii=False), encoding="utf-8")
    result = subprocess.run([sys.executable, str(SCRIPT), "--input", str(path)],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    output = json.loads(result.stdout)
    assert result.returncode == 0 and result.stderr == ""
    assert output["data_source"]["is_simulated"] and output["status"] == "found"


def test_import_database_cannot_be_used_as_cache(adapter, tmp_path):
    import sqlite3

    path = tmp_path / "manual.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sources (id TEXT)")
    output = adapter.handle_request(payload(tmp_path, cache_path=str(path)))
    assert output["status"] == "data_incomplete" and "CACHE_ERROR" in output["reason_codes"]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("sources",)]
