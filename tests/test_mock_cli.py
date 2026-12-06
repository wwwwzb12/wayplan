import json
from datetime import date, time
from decimal import Decimal

import pytest

from routepilot.cli import main
from routepilot.mock_data import MockTimetableRepository, build_mock_timetable
from routepilot.models import SearchRequest
from routepilot.search import RouteSearchEngine, SearchStatus


def test_mock_network_has_rich_explicitly_simulated_nationwide_data():
    timetable = build_mock_timetable(date(2026, 10, 18), days=1)
    assert timetable.source.is_simulated
    assert "模拟" in timetable.source.name
    assert len({s.city for s in timetable.stations}) >= 20
    assert len(timetable.stations) > len({s.city for s in timetable.stations})
    assert len(timetable.services) >= 250
    assert any(s.departure.date() != s.arrival.date() for s in timetable.services)
    assert all(s.train_code.startswith("MOCK-") for s in timetable.services)


def test_mock_search_recommendations_are_valid_and_cheaper_transfer_exists():
    result = RouteSearchEngine(MockTimetableRepository()).search(
        SearchRequest("北京", "上海", date(2026, 10, 18)))
    assert result.status is SearchStatus.FOUND
    rec = result.recommendations
    assert rec.fastest.total_fare > rec.cheapest.total_fare
    assert rec.cheapest.transfer_count > 0
    for route in result.pareto:
        assert route.transfer_count <= 2
        for transfer in route.transfers:
            assert transfer.available_minutes >= transfer.minimum_minutes


def test_mock_through_service_stays_direct_and_mock_cross_station_is_used():
    engine = RouteSearchEngine(MockTimetableRepository())
    result = engine.search(SearchRequest("北京", "上海", date(2026, 10, 18),
                                         max_transfers=0, budget=Decimal(260)))
    route = result.recommendations.cheapest
    assert route.legs[0].services[0].train_code == "MOCK-THROUGH"
    assert len(route.services) == 4 and route.transfer_count == 0
    night = engine.search(SearchRequest("北京", "上海", date(2026, 10, 18),
                                        earliest_departure=time(23),
                                        latest_departure=time(23)))
    assert any(t.cross_station for r in night.pareto for t in r.transfers)


def test_cli_json_and_readable_output(capsys):
    assert main(["北京", "上海", "2026-10-18", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["data_source"]["is_simulated"] is True
    assert output["recommendations"]["cheapest"]["legs"]
    assert main(["北京", "上海", "2026-10-18"]) == 0
    output = capsys.readouterr().out
    assert all(word in output for word in ("最快", "最便宜", "综合均衡", "模拟"))


def test_cli_no_route_unknown_city_and_invalid_request(capsys):
    assert main(["北京", "上海", "2026-10-18", "--budget", "0", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "no_route"
    assert main(["不存在", "上海", "2026-10-18", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "unknown_city"
    with pytest.raises(SystemExit) as error:
        main(["北京", "上海", "2026-10-18", "--max-transfers", "3"])
    assert error.value.code == 2


def test_cli_independent_alternatives_json_text_and_extended_selected_query(capsys):
    query = ["长沙", "北京", "2026-11-01", "--budget", "180", "--max-transfers", "2"]
    assert main([*query, "--json"]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["recommendations"] is None and output["alternatives"]["triggered"]
    assert output["alternatives"]["budget"]["required_limit"] == "188.00"
    assert output["alternatives"]["transfers"]["required_limit"] == 3
    assert main(query) == 1
    text = capsys.readouterr().out
    assert all(term in text for term in ("原始条件下未找到", "提高预算", "增加中转", "不满足原始约束", "模拟"))
    assert main(["长沙", "北京", "2026-11-01", "--budget", "180", "--max-transfers", "3",
                 "--alternative-max-transfers", "4", "--json"]) == 0
    selected = json.loads(capsys.readouterr().out)
    assert selected["request"]["max_transfers"] == 3 and not selected["alternatives"]["triggered"]


def test_cli_limits_are_finite_and_validated(capsys):
    with pytest.raises(SystemExit):
        main(["长沙", "北京", "2026-11-01", "--alternative-max-transfers", "7"])
    capsys.readouterr()
    assert main(["长沙", "北京", "2026-11-01", "--budget", "180", "--max-transfers", "2",
                 "--alternative-budget-ceiling", "185", "--alternative-max-transfers", "2", "--json"]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["alternatives"]["budget"]["status"] == "no_route"
    assert output["alternatives"]["transfers"]["status"] == "limit_reached"
