"""Compare optimized search to independent exhaustive enumeration on small graphs.

The oracle deliberately keeps every feasible path: no event labels or shared
Pareto implementation, making this a regression check of pruning correctness.
"""

from datetime import timedelta
from decimal import Decimal
from random import Random

import pytest

from routepilot.models import SearchRequest, Station, TrainService, TransferRule
from routepilot.search import RouteSearchEngine
from tests.exhaustive_reference import duration_microseconds
from tests.helpers import DAY, dt, repository, request, train


def exhaustive_vectors(services: list[TrainService], stations: list[Station],
                       rules: list[TransferRule], query: SearchRequest) -> set[tuple]:
    station_map = {s.id: s for s in stations}
    rule_map = {(r.from_station_id, r.to_station_id): r.minimum_minutes for r in rules}
    vectors = set()
    start, end = query.departure_window

    def visit(path: tuple[TrainService, ...], fare: Decimal, transfers: int) -> None:
        last, first = path[-1], path[0]
        if query.budget is not None and fare > query.budget:
            return
        if last.arrival - first.departure > timedelta(minutes=query.max_journey_minutes):
            return
        if station_map[last.destination_station_id].city == query.destination_city:
            vectors.add((fare, duration_microseconds(last.arrival - first.departure), transfers))
            return
        for following in services:
            if following.departure < last.arrival:
                continue
            same_train = following.run_id == last.run_id
            if same_train:
                if (following.sequence != last.sequence + 1
                        or following.origin_station_id != last.destination_station_id):
                    continue
                new_transfers = transfers
            else:
                pair = (last.destination_station_id, following.origin_station_id)
                if pair[0] != pair[1] and pair not in rule_map:
                    continue
                minimum = max(query.min_transfer_minutes, rule_map.get(pair, 0))
                if following.departure - last.arrival < timedelta(minutes=minimum):
                    continue
                new_transfers = transfers + 1
            if new_transfers <= query.max_transfers:
                visit(path + (following,), fare + following.fare, new_transfers)

    for service in services:
        if (station_map[service.origin_station_id].city == query.origin_city
                and start <= service.departure <= end):
            visit((service,), service.fare, 0)
    return {v for v in vectors if not any(
        all(x <= y for x, y in zip(other, v)) and any(x < y for x, y in zip(other, v))
        for other in vectors
    )}


@pytest.mark.parametrize("seed", range(30))
def test_pruning_matches_exhaustive_oracle_on_dated_multistation_networks(seed):
    random = Random(seed)
    stations = [Station(sid, sid, sid[0].upper()) for sid in ("a", "b1", "b2", "c", "d")]
    services = [
        train("direct", "a", "d", "22:15", "02:00", 95, arrival_day=1),
        train("through0", "a", "b1", "23:10", "23:30", 20, run="through"),
        train("through1", "b1", "c", "23:32", "00:05", 15, run="through", sequence=1,
              arrival_day=1),
        train("through2", "c", "d", "00:07", "00:50", 15, run="through", sequence=2,
              departure_day=1, arrival_day=1),
    ]
    for i in range(22):
        origin, destination = random.sample(stations, 2)
        departure = dt("22:00") + timedelta(minutes=random.randrange(360))
        services.append(TrainService(
            f"r{i}", f"r{i}", f"MOCK-{i}", 0, origin.id, destination.id,
            departure, departure + timedelta(minutes=random.randrange(10, 90)),
            Decimal(random.randrange(0, 45)),
        ))
    rules = [TransferRule("b1", "b2", 25), TransferRule("b2", "b1", 40),
             TransferRule("c", "c", 15)]
    engine = RouteSearchEngine(repository(services, rules, stations))
    for max_transfers in range(3):
        query = request(departure_date=DAY, earliest_departure=dt("22:00").time(),
                        budget=random.choice([None, Decimal(40), Decimal(70), Decimal(0)]),
                        max_transfers=max_transfers, min_transfer_minutes=random.choice([0, 10, 30]),
                        max_journey_minutes=random.choice([150, 240, 480]))
        result = engine.search(query)
        actual = {(r.total_fare, duration_microseconds(r.duration), r.transfer_count)
                  for r in result.pareto}
        assert actual == exhaustive_vectors(services, stations, rules, query)
