"""Minimum independent relaxation, real event validation and legacy compatibility."""

from dataclasses import fields, replace
from datetime import time, timedelta
from decimal import Decimal
from random import Random

import pytest

from routepilot.cli import plan_to_dict
from routepilot.models import ExtendedSearchRequest, SearchRequest, Station, TrainService, TransferRule
from routepilot.planning import AlternativeLimits, RoutePlanner
from routepilot.search import RouteSearchEngine, SearchStatus
from tests.exhaustive_reference import duration_microseconds, enumerate_reference, independent_recommendations
from tests.helpers import dt, repository, request, train


def network(*, direct=True, chain=True):
    services = [train("expensive", "a", "d", "08:00", "09:00", "150.17")] if direct else []
    if chain:
        services += [train("ab", "a", "b", "08:00", "09:00", 20),
                     train("bd", "b", "d", "09:30", "11:00", 20)]
    return repository(services, stations=[Station(s, s, s.upper()) for s in "abd"])


def alternatives(plan):
    return {a.direction: a for a in plan.alternatives}


def test_original_found_never_starts_relaxation(monkeypatch):
    calls = []
    original = RouteSearchEngine.search

    def spy(self, query):
        calls.append(query)
        return original(self, query)

    monkeypatch.setattr(RouteSearchEngine, "search", spy)
    plan = RoutePlanner(network()).plan(request(budget=Decimal(200), max_transfers=0))
    assert plan.original.status is SearchStatus.FOUND
    assert not plan.alternatives and len(calls) == 1
    assert plan_to_dict(plan)["alternatives"]["triggered"] is False


@pytest.mark.parametrize("direct,chain,expected", [
    (True, True, ("found", "found")),
    (True, False, ("found", "no_route")),
    (False, True, ("no_route", "found")),
    (False, False, ("no_route", "no_route")),
])
def test_two_directions_are_independent(direct, chain, expected):
    query = request(budget=Decimal(100), max_transfers=0)
    plan = RoutePlanner(network(direct=direct, chain=chain)).plan(query)
    assert plan.original.status is SearchStatus.NO_ROUTE and plan.request is query
    budget, transfers = plan.alternatives
    assert (budget.status, transfers.status) == expected
    if direct:
        assert budget.required_limit == Decimal("150.17") and budget.increase == Decimal("50.17")
        assert budget.request.max_transfers == 0 and budget.result.recommendations.fastest.total_fare == Decimal("150.17")
    if chain:
        assert transfers.required_limit == 1 and transfers.increase == 1
        assert transfers.request.budget == Decimal(100)
        assert transfers.result.recommendations.fastest.total_fare == Decimal(40)
    output = plan_to_dict(plan)
    assert output["recommendations"] is None and output["status"] == "no_route"
    for direction in ("budget", "transfers"):
        item = output["alternatives"][direction]
        if item["status"] == "found":
            assert item["is_alternative"] and item["satisfies_original_constraints"] is False


def test_never_relaxes_both_even_when_combination_would_work():
    provider = network(direct=False)
    query = request(budget=Decimal(30), max_transfers=0)
    plan = RoutePlanner(provider).plan(query)
    assert all(a.status == "no_route" for a in plan.alternatives)
    assert RouteSearchEngine(provider).search(replace(query, budget=Decimal(40), max_transfers=1)).pareto


def test_minimum_budget_routes_not_fastest_at_search_ceiling():
    provider = repository([train("min-slow", "a", "d", "08:00", "12:00", "150.17"),
                           train("min-fast", "a", "d", "09:00", "11:00", "150.17"),
                           train("extra-fast", "a", "d", "09:00", "10:00", 300)])
    alt = alternatives(RoutePlanner(provider).plan(request(budget=Decimal(100), max_transfers=0)))["budget"]
    assert alt.required_limit == Decimal("150.17")
    assert alt.result.recommendations.fastest.services[0].id == "min-fast"
    assert all(r.total_fare == Decimal("150.17") for r in alt.result.pareto)


def test_minimum_transfer_count_not_cheapest_at_search_ceiling():
    provider = repository([train("ab", "a", "b", "08:00", "09:00", 40),
                           train("bd", "b", "d", "09:30", "11:00", 40),
                           train("ac", "a", "c", "08:00", "08:30", 10),
                           train("ce", "c", "e", "09:00", "09:30", 10),
                           train("ed", "e", "d", "10:00", "10:30", 10)])
    alt = alternatives(RoutePlanner(provider).plan(request(budget=Decimal(100), max_transfers=0)))["transfers"]
    assert alt.required_limit == 1
    assert all(r.transfer_count == 1 for r in alt.result.pareto)
    assert alt.result.recommendations.cheapest.total_fare == Decimal(80)


def test_one_snapshot_and_only_original_or_one_changed_constraint(monkeypatch):
    provider = network()
    reads, searches = [], []
    original_get, original_search = provider.get_timetable, RouteSearchEngine.search

    def get(*args):
        reads.append(args)
        return original_get(*args)

    def search(self, query):
        searches.append(query)
        return original_search(self, query)

    monkeypatch.setattr(provider, "get_timetable", get)
    monkeypatch.setattr(RouteSearchEngine, "search", search)
    query = request(budget=Decimal(100), max_transfers=0, earliest_departure=time(7),
                    latest_departure=time(10), max_journey_minutes=600, min_transfer_minutes=25)
    RoutePlanner(provider).plan(query)
    assert len(reads) == 1 and len(searches) == 3 and searches[0] is query
    for i, changed_field in ((1, "budget"), (2, "max_transfers")):
        assert {f.name for f in fields(query) if getattr(query, f.name) != getattr(searches[i], f.name)} == {changed_field}


def test_cross_day_real_connections_and_other_constraints_preserved():
    provider = repository([train("ab", "a", "b", "23:00", "00:30", 20, arrival_day=1),
                           train("bd", "b", "d", "01:00", "02:00", 20, departure_day=1, arrival_day=1)])
    query = request(budget=Decimal(100), max_transfers=0, earliest_departure=time(22), latest_departure=time(23, 30))
    alt = alternatives(RoutePlanner(provider).plan(query))["transfers"]
    assert alt.status == "found"
    route = alt.result.recommendations.fastest
    assert route.arrival.date() == query.departure_date + timedelta(days=1)
    assert route.transfers[0].available_minutes == 30
    for constrained in (replace(query, max_journey_minutes=170), replace(query, min_transfer_minutes=31),
                        replace(query, latest_departure=time(22, 59))):
        assert all(a.status == "no_route" for a in RoutePlanner(provider).plan(constrained).alternatives)


def test_cross_station_needs_explicit_directed_rule():
    services = [train("ab", "a", "b1", "08:00", "09:00", 20),
                train("bd", "b2", "d", "10:00", "11:00", 20)]
    query = request(budget=Decimal(100), max_transfers=0)
    for rules, expected in (([], "no_route"), ([TransferRule("b2", "b1", 60)], "no_route"),
                            ([TransferRule("b1", "b2", 61)], "no_route"),
                            ([TransferRule("b1", "b2", 60)], "found")):
        alt = alternatives(RoutePlanner(repository(services, rules)).plan(query))["transfers"]
        assert alt.status == expected


def test_same_run_continuation_never_increases_transfers():
    provider = repository([train("ab", "a", "b", "08:00", "09:00", 20, run="through"),
                           train("bd", "b", "d", "09:05", "10:00", 20, run="through", sequence=1)])
    alt = alternatives(RoutePlanner(provider).plan(request(budget=Decimal(30), max_transfers=0)))["budget"]
    assert alt.required_limit == Decimal(40) and alt.result.recommendations.fastest.transfer_count == 0


def test_configured_bounds_no_budget_and_unknown_city():
    limits = AlternativeLimits(Decimal(100), 0)
    plan = RoutePlanner(network(), limits).plan(request(budget=Decimal(100), max_transfers=0))
    assert all(a.status == "limit_reached" for a in plan.alternatives)
    plan = RoutePlanner(network(direct=False)).plan(request(budget=None, max_transfers=0))
    assert alternatives(plan)["budget"].status == "not_applicable"
    assert alternatives(plan)["transfers"].status == "found"
    assert not RoutePlanner(network()).plan(request(origin_city="missing")).alternatives
    capped = RoutePlanner(network(), AlternativeLimits(Decimal(150), 0)).plan(request(budget=Decimal(100), max_transfers=0))
    assert alternatives(capped)["budget"].status == "no_route"


@pytest.mark.parametrize("kwargs", [{"budget_ceiling": Decimal("NaN")}, {"budget_ceiling": Decimal("1.001")},
                                   {"budget_ceiling": 2000}, {"budget_ceiling": Decimal(-1)},
                                   {"max_transfers": True}, {"max_transfers": 7}, {"max_transfers": -1}])
def test_invalid_configuration(kwargs):
    with pytest.raises(ValueError):
        AlternativeLimits(**kwargs)


def test_three_transfers_and_requery_without_changing_legacy_contract():
    provider = repository([train("ab", "a", "b", "08:00", "09:00", 10),
                           train("bc", "b", "c", "09:30", "10:00", 10),
                           train("ce", "c", "e", "10:30", "11:00", 10),
                           train("ed", "e", "d", "11:30", "12:00", 10)])
    query = request(budget=Decimal(100), max_transfers=2)
    plan = RoutePlanner(provider).plan(query)
    transfer = alternatives(plan)["transfers"]
    assert transfer.required_limit == 3 and transfer.increase == 1
    assert isinstance(transfer.request, ExtendedSearchRequest)
    selected = RoutePlanner(provider).plan(transfer.request)
    assert selected.original.status is SearchStatus.FOUND and not selected.alternatives
    with pytest.raises(ValueError):
        SearchRequest("A", "D", query.departure_date, max_transfers=3)


@pytest.mark.parametrize("budget", [Decimal(0), Decimal(25), Decimal(100)])
@pytest.mark.parametrize("max_transfers", [0, 1, 2])
def test_minima_match_exhaustive_without_production_pruning(budget, max_transfers):
    provider = network()
    query = request(budget=budget, max_transfers=max_transfers)
    plan = RoutePlanner(provider).plan(query)
    if plan.original.status is SearchStatus.FOUND:
        assert not plan.alternatives
        return
    snapshot = provider.timetable
    for alt in plan.alternatives:
        capped = (replace(query, budget=Decimal(2000)) if alt.direction == "budget" else
                  ExtendedSearchRequest("A", "D", query.departure_date, budget=budget, max_transfers=4))
        oracle = enumerate_reference(snapshot, capped)
        if oracle.frontier:
            index = 0 if alt.direction == "budget" else 2
            minimum = min(vector[index] for vector in oracle.frontier)
            assert alt.required_limit == minimum
            assert {(r.total_fare, duration_microseconds(r.duration), r.transfer_count)
                    for r in alt.result.pareto} == {vector for vector in oracle.frontier if vector[index] == minimum}
        else:
            assert alt.status == "no_route"


@pytest.mark.parametrize("seed", range(20))
def test_random_minimal_relaxations_and_recommendations_match_independent_reference(seed):
    random = Random(seed)
    services = [train("direct", "a", "d", "23:00", "01:00", 80, arrival_day=1)]
    for i in range(22):
        origin, destination = random.sample("abced", 2)
        departure = dt("22:00") + timedelta(minutes=random.randrange(300), microseconds=i)
        services.append(TrainService(str(i), str(i), f"MOCK-R{i}", 0, origin, destination,
                                     departure, departure + timedelta(minutes=random.randrange(1, 80)),
                                     Decimal(random.randrange(0, 50))))
    provider = repository(services)
    for cap in (3, 4, 6):
        limits = AlternativeLimits(Decimal(150), cap)
        query = request(budget=Decimal(seed % 20), max_transfers=seed % 3,
                        earliest_departure=time(22), max_journey_minutes=240,
                        min_transfer_minutes=seed % 3 * 10)
        plan = RoutePlanner(provider, limits).plan(query)
        for alt in plan.alternatives:
            capped = (replace(query, budget=limits.budget_ceiling) if alt.direction == "budget" else
                      ExtendedSearchRequest(**({f.name: getattr(query, f.name) for f in fields(query)} | {"max_transfers": cap})))
            oracle = enumerate_reference(provider.timetable, capped)
            if not oracle.frontier:
                assert alt.status == "no_route"
                continue
            index = 0 if alt.direction == "budget" else 2
            minimum = min(v[index] for v in oracle.frontier)
            frontier = frozenset(v for v in oracle.frontier if v[index] == minimum)
            assert alt.required_limit == minimum
            assert {(r.total_fare, duration_microseconds(r.duration), r.transfer_count) for r in alt.result.pareto} == frontier
            expected = independent_recommendations(frontier)
            for name, vector in expected.items():
                route = getattr(alt.result.recommendations, name)
                assert (route.total_fare, duration_microseconds(route.duration), route.transfer_count) == vector


@pytest.mark.parametrize("needed", [3, 4, 6])
def test_extended_transfer_bounds_include_six_and_exclude_beyond_config(needed):
    nodes = ["a", *list("bcefgh")[:needed], "d"]
    services = []
    for i, (origin, destination) in enumerate(zip(nodes, nodes[1:])):
        departure = dt("08:00") + timedelta(minutes=60 * i)
        services.append(TrainService(str(i), str(i), f"MOCK-CHAIN{i}", 0, origin, destination,
                                     departure, departure + timedelta(minutes=30), Decimal(10)))
    provider = repository(services)
    query = request(budget=Decimal(100), max_transfers=2)
    alt = alternatives(RoutePlanner(provider, AlternativeLimits(max_transfers=needed)).plan(query))["transfers"]
    assert alt.required_limit == needed and alt.result.recommendations.fastest.transfer_count == needed
    capped = alternatives(RoutePlanner(provider, AlternativeLimits(max_transfers=needed - 1)).plan(query))["transfers"]
    assert capped.request is None and capped.status in ("no_route", "limit_reached")
