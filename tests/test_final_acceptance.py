"""End-to-end CLI/Skill acceptance, strictly offline and SYNTHETIC.

Natural-language extraction is performed by CodeArts, not by this Python
project. The matrix checks the exact structured parameters it must produce.
"""

from datetime import datetime
from decimal import Decimal
import importlib.util
import json
from pathlib import Path
import socket

import pytest

from routepilot import cli
from routepilot.models import CHINA_TZ
from routepilot.presentation import MOCK_WARNING, render_text
from routepilot.search import RouteSearchEngine

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-11-01"


@pytest.fixture(scope="module")
def skill():
    path = ROOT / ".codeartsdoer/skills/routepilot/scripts/plan_route.py"
    spec = importlib.util.spec_from_file_location("final_acceptance_skill", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def route_projection(route):
    if route is None:
        return None
    return (route["total_fare_cny"], route["duration_minutes"], route["transfer_count"],
            [(leg["train_code"], leg["origin"]["id"], leg["destination"]["id"],
              leg["departure"], leg["arrival"], leg["fare_cny"], leg["ticket"]["seat_class"],
              leg["ticket"]["availability"]) for leg in route["legs"]],
            route["transfers"])


@pytest.mark.parametrize("budget,maximum,preference,expected", [
    ("700.00", 0, "fastest", ("650.00", 300, 0)),
    ("500.00", 1, "fastest", ("420.00", 420, 1)),
    ("500.00", 1, "cheapest", ("380.00", 450, 1)),
    ("500.00", 1, "balanced", ("420.00", 420, 1)),
    ("500.00", 2, "cheapest", ("340.00", 480, 2)),
    ("500.00", 0, "fastest", None),
])
def test_cli_skill_search_pareto_and_chinese_chain(skill, capsys, monkeypatch,
                                                 budget, maximum, preference, expected):
    original_search = RouteSearchEngine.search
    searches = []

    def traced(self, request):
        searches.append(request)
        return original_search(self, request)

    monkeypatch.setattr(RouteSearchEngine, "search", traced)
    payload = {"origin_city": "长沙", "destination_city": "北京", "departure_date": DAY,
               "budget": budget, "max_transfers": maximum, "preference": preference,
               "provider": "transfer-demo", "max_api_requests": 0,
               "alternative_budget_ceiling": "1000.00", "alternative_max_transfers": 2}
    output = skill.handle_request(payload)
    count = len(searches)
    assert count == (1 if expected else 3)
    assert cli.main(["长沙", "北京", DAY, "--provider", "transfer-demo", "--max-api-requests", "0",
                     "--budget", budget, "--max-transfers", str(maximum), "--preference", preference,
                     "--alternative-budget-ceiling", "1000", "--alternative-max-transfers", "2",
                     "--format", "json"]) == (0 if expected else 1)
    other = json.loads(capsys.readouterr().out)
    assert len(searches) == count * 2
    for request in (searches[0], searches[count]):
        assert request.budget == Decimal(budget) and request.max_transfers == maximum
        assert request.origin_city == "长沙" and request.destination_city == "北京"
        assert request.departure_date.isoformat() == DAY and request.preference.value == preference
    for data in (output, other):
        assert data["supplier_call"]["external_calls_attempted"] == 0
        assert data["data_source"]["is_simulated"] and data["real_data"]["data_nature"] == "SYNTHETIC"
        assert not data["real_data"]["mock_fallback"]
        text = render_text(data, width=200)
        assert MOCK_WARNING in text and "查询条件" in text
        if expected:
            rec = data["recommendations"]["preferred"]
            assert (rec["total_fare_cny"], rec["duration_minutes"], rec["transfer_count"]) == expected
            assert "推荐理由" in text and "SYNTH-" in text
            assert text.index("首选路线") < text.index("供应商调用")
            assert all(Decimal(r["total_fare_cny"]) <= Decimal(budget) and r["transfer_count"] <= maximum
                       for r in data["pareto"])
        else:
            assert data["status"] == "no_route" and data["recommendations"] is None
            assert "不满足原始约束" in text
            a, b = (data["alternatives"][key] for key in ("budget", "transfers"))
            assert a["query"]["max_transfers"] == maximum and a["required_limit"] == "650.00"
            assert Decimal(b["query"]["budget"]) == Decimal(budget) and b["required_limit"] == 1
    for key in ("fastest", "cheapest", "balanced", "preferred"):
        assert route_projection((output["recommendations"] or {}).get(key)) == route_projection(
            (other["recommendations"] or {}).get(key))


def test_real_zero_budget_cli_and_skill_never_construct_live_or_mock_provider(skill, capsys, monkeypatch):
    from routepilot.real_data import juhe
    from routepilot import mock_data

    def forbidden(*args, **kwargs):
        raise AssertionError("No live or mock provider may be constructed")

    monkeypatch.setattr(juhe.JuheRailProvider, "__init__", forbidden)
    monkeypatch.setattr(mock_data.MockTimetableRepository, "__init__", forbidden)
    day = datetime.now(CHINA_TZ).date().isoformat()
    payload = {"origin_city": "长沙", "destination_city": "北京", "departure_date": day,
               "provider": "juhe-auto", "max_api_requests": 0, "budget": "500", "max_transfers": 2}
    output = skill.handle_request(payload)
    assert cli.main(["长沙", "北京", day, "--provider", "juhe-auto", "--max-api-requests", "0",
                     "--budget", "500", "--max-transfers", "2", "--format", "json"]) == 1
    other = json.loads(capsys.readouterr().out)
    for data in (output, other):
        assert data["status"] == "data_incomplete" and data["coverage_state"] == "INSUFFICIENT_DATA"
        assert data["real_data"]["data_nature"] == "UNKNOWN" and not data["real_data"]["mock_fallback"]
        assert not data["data_source"]["is_simulated"]
        assert data["supplier_call"]["external_calls_attempted"] == 0
        assert not data["pareto"] and not data["route_found"]
        assert all(q["status"].startswith("NOT_QUERIED") for q in data["query_plan"]["queries"])


@pytest.mark.parametrize("operation", ["dns", "connect", "connect_ex"])
def test_suite_blocks_external_network_before_transmission(operation):
    with pytest.raises(AssertionError, match="Offline tests forbid external"):
        if operation == "dns":
            socket.getaddrinfo("offline-guard.invalid", 443)
        else:
            with socket.socket() as connection:
                getattr(connection, operation)(("192.0.2.1", 443))
