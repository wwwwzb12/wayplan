from decimal import Decimal

from routepilot.models import Preference, RideLeg, Route
from routepilot.optimization import dominates, pareto_routes, recommend
from tests.helpers import train


def direct(sid, arrival, fare):
    return Route((RideLeg((train(sid, "a", "d", "08:00", arrival, fare),)),), ())


def test_pareto_removes_only_strictly_dominated_routes():
    fast, cheap = direct("fast", "09:00", 100), direct("cheap", "10:00", 50)
    dominated = direct("bad", "11:00", 100)
    equivalent = direct("equivalent", "09:00", 100)
    assert not dominates(fast, equivalent)
    assert dominates(cheap, dominated)
    frontier = pareto_routes([dominated, fast, cheap, equivalent, fast])
    assert {r.signature for r in frontier} == {fast.signature, cheap.signature, equivalent.signature}


def test_balanced_normalization_and_preference():
    fast = direct("fast", "09:00", 100)
    middle = direct("middle", "09:20", 60)
    cheap = direct("cheap", "10:00", 50)
    recommendations = recommend(pareto_routes([fast, middle, cheap]), Preference.CHEAPEST)
    assert recommendations.fastest == fast
    assert recommendations.cheapest == cheap
    assert recommendations.balanced == middle
    assert recommendations.preferred == cheap


def test_empty_and_singleton_frontiers():
    assert recommend((), Preference.BALANCED) is None
    route = direct("single", "09:00", Decimal("0.01"))
    assert recommend((route,), Preference.BALANCED).balanced == route
