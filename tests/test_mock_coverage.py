"""Coverage regression for the production mock generator, NOT edited output JSON."""

from dataclasses import replace
from datetime import date, time, timedelta
from decimal import Decimal

import pytest

from routepilot.mock_data import MockTimetableRepository, build_mock_timetable
from routepilot.models import SearchRequest
from routepilot.repository import InMemoryRepository
from routepilot.search import RouteSearchEngine, SearchStatus
from scripts.acceptance_audit import optimistic_ride_lower_bound
from tests.exhaustive_reference import duration_microseconds, enumerate_reference

DAY = date(2026, 11, 1)
DIRECT = "MOCK-NORTH-CS-BJ-D"
CS_WH, WH_BJ = "MOCK-NORTH-CS-WH", "MOCK-NORTH-WH-BJ"
WH_ZZ, ZZ_BJ = "MOCK-NORTH-WH-ZZ", "MOCK-NORTH-ZZ-BJ"


def request(**changes):
    return SearchRequest(**(dict(origin_city="长沙", destination_city="北京", departure_date=DAY,
                                 budget=Decimal("500.00"), max_transfers=2) | changes))


def generated_subset(codes):
    timetable = build_mock_timetable(DAY, 1)
    return replace(timetable, services=tuple(s for s in timetable.services if s.train_code in codes))


def test_original_graph_is_connected_but_needed_four_boardings():
    timetable = build_mock_timetable(DAY, 4)
    original = replace(timetable, services=tuple(s for s in timetable.services
                                                if not s.train_code.startswith("MOCK-NORTH-")))
    path = optimistic_ride_lower_bound(original, "长沙", "北京")
    assert path == ["长沙", "武汉", "郑州", "石家庄", "北京"]
    assert len(path) - 1 == 4  # Four boardings, three transfers, never allowed for the user's request.
    assert all(optimistic_ride_lower_bound(original, "长沙", city) for city in {s.city for s in original.stations})
    assert RouteSearchEngine(InMemoryRepository(original)).search(request()).status is SearchStatus.NO_ROUTE
    assert optimistic_ride_lower_bound(timetable, "长沙", "北京") == ["长沙", "北京"]


@pytest.mark.parametrize("codes,expected_fare,expected_minutes,expected_waits", [
    ((DIRECT,), "480.00", 390, []),
    ((CS_WH, WH_BJ), "360.00", 400, [30]),
    ((CS_WH, WH_ZZ, ZZ_BJ), "280.00", 495, [35, 30]),
])
def test_generated_direct_one_and_two_transfer_examples(codes, expected_fare, expected_minutes, expected_waits):
    timetable = generated_subset(codes)
    result = RouteSearchEngine(InMemoryRepository(timetable)).search(request())
    route = result.recommendations.fastest
    assert tuple(s.train_code for s in route.services) == codes
    assert route.total_fare == Decimal(expected_fare) <= Decimal(500)
    assert route.duration == timedelta(minutes=expected_minutes)
    assert route.transfer_count == len(codes) - 1 <= 2
    assert [t.available_minutes for t in route.transfers] == expected_waits
    assert all(t.available_minutes >= t.minimum_minutes == 20 for t in route.transfers)
    assert timetable.source.is_simulated


@pytest.mark.parametrize("budget", [Decimal(0), Decimal(100), Decimal(300), Decimal(500)])
@pytest.mark.parametrize("maximum_transfers", [0, 1, 2])
def test_full_generated_network_matches_exhaustive_reference(budget, maximum_transfers):
    query = request(budget=budget, max_transfers=maximum_transfers)
    start, end = query.departure_window
    provider = MockTimetableRepository()
    snapshot = provider.get_timetable(start, end + timedelta(minutes=query.max_journey_minutes))
    reference = enumerate_reference(snapshot, query)
    result = RouteSearchEngine(provider).search(query)
    actual = {(r.total_fare, duration_microseconds(r.duration), r.transfer_count) for r in result.pareto}
    assert actual == reference.frontier
    for route in result.pareto:
        assert route.total_fare <= budget and route.transfer_count <= maximum_transfers
    if budget == 500:
        assert result.status is SearchStatus.FOUND
        assert any(r.transfer_count == maximum_transfers for r in result.pareto)


def test_graph_and_price_do_not_admit_a_missed_connection():
    timetable = generated_subset((CS_WH, WH_ZZ, ZZ_BJ))
    # Keep the same graph, positive running duration and fares. WH now departs
    # 19 minutes after arrival, one minute short of the required 20.
    services = tuple(replace(s, departure=s.departure - timedelta(minutes=16),
                             arrival=s.arrival - timedelta(minutes=16)) if s.train_code == WH_ZZ else s
                     for s in timetable.services)
    missed = replace(timetable, services=services)
    assert optimistic_ride_lower_bound(missed, "长沙", "北京")
    assert RouteSearchEngine(InMemoryRepository(missed)).search(request()).status is SearchStatus.NO_ROUTE


def test_budget_and_transfer_failures_are_separate_from_time_feasibility():
    timetable = generated_subset((CS_WH, WH_ZZ, ZZ_BJ))
    engine = RouteSearchEngine(InMemoryRepository(timetable))
    assert engine.search(request()).status is SearchStatus.FOUND
    assert engine.search(request(budget=Decimal("279.99"))).status is SearchStatus.NO_ROUTE
    assert engine.search(request(max_transfers=1)).status is SearchStatus.NO_ROUTE


@pytest.mark.parametrize("day", [date(2026, 11, 2), date(2026, 12, 1)])
def test_new_coverage_is_generated_daily_not_hardcoded_for_test_date(day):
    query = request(departure_date=day)
    result = RouteSearchEngine(MockTimetableRepository()).search(query)
    route = result.recommendations.fastest
    assert route.departure.date() == day
    assert route.legs[0].services[0].train_code == DIRECT
    assert route.total_fare == Decimal(480) and route.transfer_count == 0


def test_counterexample_with_no_departures_in_window_remains_no_route():
    result = RouteSearchEngine(MockTimetableRepository()).search(
        request(earliest_departure=time(2), latest_departure=time(2, 10)))
    assert result.status is SearchStatus.NO_ROUTE and not result.pareto


def test_mock_inventory_is_explicitly_not_a_real_available_claim():
    snapshot = build_mock_timetable(DAY, 1)
    assert snapshot.source.is_simulated
    assert not snapshot.ticket_services
    assert all(s.ticket_info is None for s in snapshot.services)
    assert all(s.train_code.startswith("MOCK-") for s in snapshot.services)
