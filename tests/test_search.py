from datetime import time
from decimal import Decimal

from routepilot.models import TransferRule
from routepilot.search import RouteSearchEngine, SearchStatus
from tests.helpers import repository, request, train


def search(services, rules=(), **changes):
    return RouteSearchEngine(repository(services, rules)).search(request(**changes))


def test_automatically_discovers_cheaper_transfer_than_direct():
    result = search([
        train("direct", "a", "d", "08:00", "10:00", 100),
        train("ab", "a", "b", "08:00", "09:00", 20),
        train("bd", "b", "d", "09:30", "11:00", 20),
    ])
    assert result.status is SearchStatus.FOUND
    assert result.recommendations.cheapest.signature == ("ab", "bd")
    assert result.recommendations.cheapest.total_fare == Decimal(40)
    assert result.recommendations.fastest.signature == ("direct",)


def test_missed_connection_and_budget_are_excluded():
    services = [train("ab", "a", "b", "08:00", "09:00", 20),
                train("missed", "b", "d", "09:19", "10:00", 1),
                train("costly", "b", "d", "09:20", "11:00", 31)]
    assert search(services, budget=Decimal(50)).status is SearchStatus.NO_ROUTE
    result = search(services, budget=Decimal(51))
    assert result.recommendations.cheapest.signature == ("ab", "costly")


def test_two_transfers_are_discovered_without_user_city_selection():
    services = [train("ab", "a", "b", "08:00", "09:00", 10),
                train("bc", "b", "c", "09:20", "10:00", 10),
                train("cd", "c", "d", "10:20", "11:00", 10)]
    assert search(services, max_transfers=1).status is SearchStatus.NO_ROUTE
    result = search(services, max_transfers=2)
    assert result.recommendations.cheapest.transfer_count == 2


def test_overnight_and_multiple_stations_with_explicit_directed_transfer():
    services = [train("ab", "a2", "b1", "23:00", "01:00", 20, arrival_day=1),
                train("bd", "b2", "d2", "01:45", "04:00", 20,
                      departure_day=1, arrival_day=1)]
    assert search(services).status is SearchStatus.NO_ROUTE
    assert search(services, [TransferRule("b2", "b1", 40)]).status is SearchStatus.NO_ROUTE
    assert search(services, [TransferRule("b1", "b2", 46)]).status is SearchStatus.NO_ROUTE
    result = search(services, [TransferRule("b1", "b2", 45)])
    route = result.recommendations.cheapest
    assert route.duration.total_seconds() == 5 * 3600
    assert route.transfers[0].cross_station
    assert route.transfers[0].available_minutes == 45
    assert route.arrival.day == 19
    assert search(services, [TransferRule("b1", "b2", 45)],
                  min_transfer_minutes=46).status is SearchStatus.NO_ROUTE


def test_same_train_continues_without_transfer_even_with_short_dwell():
    services = [train("ab", "a", "b", "08:00", "09:00", 20, run="r"),
                train("bc", "b", "c", "09:02", "10:00", 20, run="r", sequence=1),
                train("cd", "c", "d", "10:02", "11:00", 20, run="r", sequence=2)]
    result = search(services, max_transfers=0, min_transfer_minutes=60)
    route = result.recommendations.cheapest
    assert route.transfer_count == 0
    assert len(route.legs) == 1
    assert len(route.legs[0].services) == 3
    assert route.total_fare == Decimal(60)


def test_same_train_code_on_different_days_is_not_continuation():
    services = [train("ab", "a", "b", "08:00", "09:00", 20, run="day0", code="K1"),
                train("bd", "b", "d", "09:00", "10:00", 20, run="day1", code="K1",
                      departure_day=1, arrival_day=1)]
    assert search(services, max_transfers=0).status is SearchStatus.NO_ROUTE
    assert search(services).recommendations.cheapest.transfer_count == 1


def test_minimum_same_station_rule_and_request_are_both_enforced():
    services = [train("ab", "a", "b", "08:00", "09:00", 20),
                train("bd", "b", "d", "09:25", "10:00", 20)]
    assert search(services, [TransferRule("b", "b", 30)]).status is SearchStatus.NO_ROUTE
    assert search(services, [TransferRule("b", "b", 10)],
                  min_transfer_minutes=26).status is SearchStatus.NO_ROUTE


def test_departure_window_only_applies_to_first_boarding_and_horizon_is_inclusive():
    services = [train("early", "a", "d", "07:59", "09:00", 1),
                train("ab", "a", "b", "08:00", "09:00", 10),
                train("bd", "b", "d", "10:00", "11:00", 10),
                train("late", "a", "d", "08:01", "09:00", 1)]
    result = search(services, earliest_departure=time(8), latest_departure=time(8),
                    max_journey_minutes=180)
    assert result.recommendations.cheapest.signature == ("ab", "bd")
    assert search(services, earliest_departure=time(8), latest_departure=time(8),
                  max_journey_minutes=179).status is SearchStatus.NO_ROUTE


def test_empty_network_known_and_unknown_cities_give_explicit_results():
    from routepilot.models import Station
    engine = RouteSearchEngine(repository([], stations=[Station("a", "a", "A"),
                                                       Station("d", "d", "D")]))
    result = engine.search(request())
    assert result.status is SearchStatus.NO_ROUTE
    assert result.pareto == () and result.recommendations is None
    assert "没有可行路线" in result.message
    assert engine.search(request(origin_city="unknown")).status is SearchStatus.UNKNOWN_CITY


def test_later_cheaper_arrival_cannot_prune_earlier_label_needed_for_connection():
    result = search([
        train("early", "a", "b", "08:00", "09:00", 20),
        train("latecheap", "a", "b", "08:00", "09:30", 1),
        train("bd", "b", "d", "09:20", "10:00", 10),
    ])
    assert result.recommendations.cheapest.signature == ("early", "bd")


def test_later_initial_departure_must_survive_state_dominance():
    result = search([
        train("earlycheap", "a", "b", "07:00", "08:00", 1),
        train("latemore", "a", "b", "08:00", "09:00", 2),
        train("bc", "b", "c", "09:30", "10:00", 1),
        train("cd", "c", "d", "10:30", "11:00", 1),
    ])
    assert len(result.pareto) == 2
    assert result.recommendations.fastest.signature[0] == "latemore"
    assert result.recommendations.cheapest.signature[0] == "earlycheap"


def test_board_at_intermediate_origin_city_station():
    result = search([
        train("xa", "x", "a2", "07:00", "08:00", 10, run="r"),
        train("ad", "a2", "d2", "08:02", "09:00", 10, run="r", sequence=1),
    ], max_transfers=0)
    assert result.recommendations.cheapest.signature == ("ad",)
