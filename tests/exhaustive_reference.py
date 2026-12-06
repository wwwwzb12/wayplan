"""Acceptance-only exhaustive baseline, using explicitly simulated timetables.

No production search, route construction, dominance or recommendation helper is
used. Every feasible dated service sequence is retained before the final skyline.
This is intentionally slow and intended for small fixtures and mock audits only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

from routepilot.models import SearchRequest, TrainService
from routepilot.repository import Timetable

Vector = tuple[Decimal, int, int]


def duration_microseconds(duration: timedelta) -> int:
    return (duration.days * 86400 + duration.seconds) * 1_000_000 + duration.microseconds


@dataclass(frozen=True)
class ReferencePath:
    services: tuple[TrainService, ...]
    fare: Decimal
    transfers: int

    @property
    def vector(self) -> Vector:
        return (self.fare,
                duration_microseconds(self.services[-1].arrival - self.services[0].departure),
                self.transfers)

    @property
    def signature(self) -> tuple[str, ...]:
        return tuple(service.id for service in self.services)


@dataclass(frozen=True)
class ReferenceResult:
    paths: tuple[ReferencePath, ...]
    frontier: frozenset[Vector]
    expanded: int


def independent_frontier(vectors: set[Vector]) -> frozenset[Vector]:
    return frozenset(candidate for candidate in vectors if not any(
        other != candidate
        and other[0] <= candidate[0]
        and other[1] <= candidate[1]
        and other[2] <= candidate[2]
        for other in vectors
    ))


def independent_recommendations(frontier: frozenset[Vector]) -> dict[str, Vector]:
    """Check policy optima with exact rational scores, independently of Decimal scoring."""
    if not frontier:
        return {}
    lower = tuple(min(Fraction(v[i]) for v in frontier) for i in range(3))
    upper = tuple(max(Fraction(v[i]) for v in frontier) for i in range(3))
    weights = (Fraction(45, 100), Fraction(45, 100), Fraction(10, 100))

    def score(vector: Vector) -> Fraction:
        return sum((weights[i] * (Fraction(vector[i]) - lower[i]) / (upper[i] - lower[i])
                    if upper[i] != lower[i] else Fraction(0) for i in range(3)), Fraction(0))

    return {
        "fastest": min(frontier, key=lambda v: (v[1], v[0], v[2])),
        "cheapest": min(frontier),
        "balanced": min(frontier, key=lambda v: (score(v), v[1], v[0], v[2])),
    }


def enumerate_reference(timetable: Timetable, query: SearchRequest) -> ReferenceResult:
    if not timetable.source.is_simulated:
        raise ValueError("Acceptance baseline accepts explicitly simulated data only")
    city = {station.id: station.city for station in timetable.stations}
    rules = {(rule.from_station_id, rule.to_station_id): rule.minimum_minutes
             for rule in timetable.transfer_rules}
    start, end = query.departure_window
    maximum_duration = timedelta(minutes=query.max_journey_minutes)
    stack = [ReferencePath((service,), service.fare, 0) for service in timetable.services
             if city[service.origin_station_id] == query.origin_city
             and start <= service.departure <= end]
    paths = []
    expanded = 0
    while stack:
        path = stack.pop()
        first, last = path.services[0], path.services[-1]
        if (query.budget is not None and path.fare > query.budget
                or last.arrival - first.departure > maximum_duration):
            continue
        expanded += 1
        if city[last.destination_station_id] == query.destination_city:
            paths.append(path)
            continue
        for following in timetable.services:
            if following.departure < last.arrival:
                continue
            transfers = path.transfers
            if last.run_id == following.run_id:
                if (following.sequence != last.sequence + 1
                        or following.origin_station_id != last.destination_station_id):
                    continue
            else:
                pair = (last.destination_station_id, following.origin_station_id)
                if pair[0] != pair[1] and pair not in rules:
                    continue
                required = max(query.min_transfer_minutes, rules.get(pair, 0))
                if following.departure - last.arrival < timedelta(minutes=required):
                    continue
                transfers += 1
            if transfers <= query.max_transfers:
                stack.append(ReferencePath(path.services + (following,),
                                           path.fare + following.fare, transfers))
    return ReferenceResult(tuple(paths), independent_frontier({p.vector for p in paths}), expanded)
