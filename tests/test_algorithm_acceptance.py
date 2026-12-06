"""Adversarial and mock-case acceptance tests. ALL data here is simulated."""

from dataclasses import replace
from datetime import time, timedelta
from decimal import Decimal
from random import Random

import pytest

from routepilot.mock_data import MockTimetableRepository
from routepilot.models import Station, TrainService, TransferRule
from routepilot.search import RouteSearchEngine
from tests.exhaustive_reference import duration_microseconds, enumerate_reference, independent_recommendations
from tests.helpers import DAY, dt, repository, request, train


def compare_reference(repo, query):
    start, end = query.departure_window
    snapshot = repo.get_timetable(start, end + timedelta(minutes=query.max_journey_minutes))
    baseline = enumerate_reference(snapshot, query)
    result = RouteSearchEngine(repo).search(query)
    actual = {(r.total_fare, duration_microseconds(r.duration), r.transfer_count)
              for r in result.pareto}
    assert actual == baseline.frontier
    feasible = {p.signature: p for p in baseline.paths}
    for route in result.pareto:
        assert route.signature in feasible
        path = feasible[route.signature]
        assert (route.total_fare, duration_microseconds(route.duration), route.transfer_count) == path.vector
    if result.recommendations:
        expected = independent_recommendations(baseline.frontier)
        for key, vector in expected.items():
            route = getattr(result.recommendations, key)
            assert (route.total_fare, duration_microseconds(route.duration), route.transfer_count) == vector
    return result, baseline


def test_cheaper_prefix_cannot_remove_label_with_remaining_transfer_capacity():
    repo = repository([
        train("cheap_ax", "a", "x", "08:00", "08:20", 0),
        train("cheap_xb", "x", "b", "08:40", "09:00", 0),
        train("direct_ab", "a", "b", "08:00", "09:00", 20),
        train("common_bc", "b", "c", "09:20", "10:00", 1),
        train("final_cd", "c", "d", "10:20", "11:00", 1),
    ])
    result, _ = compare_reference(repo, request())
    assert result.recommendations.cheapest.signature == ("direct_ab", "common_bc", "final_cd")


def test_onboard_state_must_survive_cheaper_same_station_arrival():
    repo = repository([
        train("onboard_ab", "a", "b", "08:00", "09:00", 20, run="through"),
        train("through_bd", "b", "d", "09:00", "10:00", 20, run="through", sequence=1),
        train("cheap_ab", "a", "b", "08:00", "09:00", 1),
    ])
    result, _ = compare_reference(repo, request(min_transfer_minutes=60))
    assert result.recommendations.cheapest.signature == ("onboard_ab", "through_bd")
    assert result.recommendations.cheapest.transfer_count == 0


def test_later_start_retains_sufficient_journey_horizon_after_shared_event():
    repo = repository([
        train("early", "a", "b", "07:00", "08:00", 1),
        train("later", "a", "b", "08:00", "09:00", 2),
        train("common_bc", "b", "c", "09:20", "10:00", 1),
        train("final_cd", "c", "d", "10:20", "11:00", 1),
    ])
    result, _ = compare_reference(repo, request(max_journey_minutes=180))
    assert result.recommendations.fastest.signature[0] == "later"


def test_subsecond_connection_boundary_and_pareto_are_exact():
    first = train("ab", "a", "b", "23:00", "23:40", 10)
    missed = train("missed", "b", "d", "23:59:59.999999", "00:30", 0, arrival_day=1)
    valid = train("valid", "b", "d", "00:00", "00:30.000001", 10,
                  departure_day=1, arrival_day=1)
    # Two direct services differ by one microsecond; neither is dominated.
    fast = train("micro_fast", "a", "d", "23:00", "00:30", 30, arrival_day=1)
    result, _ = compare_reference(repository([first, missed, valid, fast]), request())
    assert {r.signature for r in result.pareto} == {("ab", "valid"), ("micro_fast",)}


def test_cross_station_rule_at_exact_boundary_after_midnight():
    repo = repository([
        train("ab", "a2", "b1", "23:00", "00:10", 10, arrival_day=1),
        train("bd", "b2", "d2", "00:50", "01:30", 10, departure_day=1, arrival_day=1),
    ], [TransferRule("b1", "b2", 40)])
    result, _ = compare_reference(repo, request())
    assert result.recommendations.fastest.transfers[0].available_minutes == 40
    reverse = repository(list(repo.timetable.services), [TransferRule("b2", "b1", 40)])
    assert not compare_reference(reverse, request())[0].pareto


def test_faster_cheaper_transfer_does_not_dominate_fewer_transfers():
    repo = repository([
        train("slow_direct", "a", "d", "08:00", "12:00", 100),
        train("ab", "a", "b", "08:00", "09:00", 20),
        train("bd", "b", "d", "09:20", "10:00", 20),
    ])
    result, _ = compare_reference(repo, request())
    assert len(result.pareto) == 2  # Transfer count is the third independent objective.


def test_mock_previous_day_run_remains_boardable_after_midnight():
    repo = repository([
        train("y_a", "y", "a2", "23:00", "00:10", 5,
              run="previous_day", departure_day=-1, arrival_day=0),
        train("a_d", "a2", "d2", "00:12", "01:00", 10, run="previous_day", sequence=1),
    ])
    result, _ = compare_reference(repo, request(max_transfers=0))
    assert result.recommendations.fastest.signature == ("a_d",)


@pytest.mark.parametrize("seed", range(60))
def test_exhaustive_grid_for_random_small_simulated_networks(seed):
    random = Random(seed)
    stations = [Station(sid, sid, sid[0].upper()) for sid in ("a1", "a2", "b1", "b2", "c", "d1", "d2")]
    services = [
        train("through0", "a1", "b1", "23:00", "23:30", 10, run="r"),
        train("through1", "b1", "c", "23:30", "00:05", 10, run="r", sequence=1, arrival_day=1),
        train("through2", "c", "d1", "00:07", "00:50", 10, run="r", sequence=2,
              departure_day=1, arrival_day=1),
    ]
    for index in range(18):
        origin, destination = random.sample(stations, 2)
        departure = dt("22:00") + timedelta(minutes=random.randrange(300), microseconds=index)
        services.append(TrainService(
            f"s{index}", f"s{index}", f"MOCK-R{index}", 0, origin.id, destination.id,
            departure, departure + timedelta(minutes=random.randrange(1, 90)),
            Decimal(random.randrange(0, 50)),
        ))
    rules = [TransferRule("a1", "a2", 15), TransferRule("b1", "b2", 25),
             TransferRule("b2", "b1", 40), TransferRule("c", "c", 20)]
    repo = repository(services, rules, stations)
    base = request(earliest_departure=time(22), max_journey_minutes=240,
                   min_transfer_minutes=seed % 3 * 10)
    # A grid rather than one randomly chosen query per seed: 12 requests each.
    for transfers in range(3):
        for budget in (None, Decimal(0), Decimal(30), Decimal(100)):
            compare_reference(repo, replace(base, max_transfers=transfers, budget=budget))


@pytest.mark.parametrize("origin,destination", [("长沙", "北京"), ("北京", "上海"), ("广州", "成都")])
def test_three_existing_mock_queries_match_exhaustive_reference(origin, destination):
    result, baseline = compare_reference(MockTimetableRepository(), request(
        origin_city=origin, destination_city=destination, departure_date=DAY))
    if origin == "北京":
        assert len(result.pareto) == 8
        assert len(baseline.paths) > len(result.pareto)
    elif origin == "广州":
        assert not baseline.paths and result.recommendations is None
    else:
        assert baseline.paths and result.recommendations is not None
        assert result.recommendations.fastest.transfer_count == 0
