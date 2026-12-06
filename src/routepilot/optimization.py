"""Pareto filtering and deterministic, explainable recommendation policies."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .models import Preference, Route


def objectives(route: Route) -> tuple[Decimal, int, int]:
    duration = route.duration
    microseconds = ((duration.days * 86400 + duration.seconds) * 1_000_000
                    + duration.microseconds)
    return route.total_fare, microseconds, route.transfer_count


def dominates(left: Route, right: Route) -> bool:
    a, b = objectives(left), objectives(right)
    return (a[0] <= b[0] and a[1] <= b[1] and a[2] <= b[2]
            and (a[0] < b[0] or a[1] < b[1] or a[2] < b[2]))


def _decimal_objectives(route: Route) -> tuple[Decimal, Decimal, Decimal]:
    fare, duration, transfers = objectives(route)
    return fare, Decimal(duration), Decimal(transfers)


def pareto_routes(routes: list[Route]) -> tuple[Route, ...]:
    """Keep nondominated routes; equal objectives do not imply strict dominance."""
    frontier: list[Route] = []
    seen: set[tuple[str, ...]] = set()
    for route in sorted(routes, key=lambda r: (*objectives(r), r.signature)):
        if route.signature in seen:
            continue
        seen.add(route.signature)
        if any(dominates(other, route) for other in frontier):
            continue
        frontier = [other for other in frontier if not dominates(route, other)]
        frontier.append(route)
    return tuple(frontier)


@dataclass(frozen=True, slots=True)
class Recommendations:
    fastest: Route
    cheapest: Route
    balanced: Route
    preferred: Route


def recommend(frontier: tuple[Route, ...], preference: Preference) -> Recommendations | None:
    if not frontier:
        return None
    vectors = [_decimal_objectives(r) for r in frontier]
    lower = tuple(min(v[i] for v in vectors) for i in range(3))
    upper = tuple(max(v[i] for v in vectors) for i in range(3))
    weights = (Decimal("0.45"), Decimal("0.45"), Decimal("0.10"))

    def balance_score(route: Route) -> Decimal:
        vector = _decimal_objectives(route)
        return sum(((weight * (value - lo) / (hi - lo) if hi != lo else Decimal(0))
                    for value, lo, hi, weight in zip(vector, lower, upper, weights)), Decimal(0))

    fastest = min(frontier, key=lambda r: (r.duration, r.total_fare, r.transfer_count,
                                         r.departure, r.signature))
    cheapest = min(frontier, key=lambda r: (r.total_fare, r.duration, r.transfer_count,
                                          r.departure, r.signature))
    balanced = min(frontier, key=lambda r: (balance_score(r), r.duration, r.total_fare,
                                          r.transfer_count, r.departure, r.signature))
    preferred = {Preference.FASTEST: fastest, Preference.CHEAPEST: cheapest,
                 Preference.BALANCED: balanced}[preference]
    return Recommendations(fastest, cheapest, balanced, preferred)
