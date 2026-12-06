import pytest

from routepilot.models import Station, TransferRule
from tests.helpers import dt, repository, train


def test_repository_filters_concrete_departures_inclusively():
    repo = repository([train("one", "a", "b", "08:00", "09:00", 10),
                       train("two", "b", "d", "10:00", "11:00", 10)])
    assert [s.id for s in repo.get_timetable(dt("08:00"), dt("08:00")).services] == ["one"]


@pytest.mark.parametrize("services", [
    [train("one", "a", "b", "08:00", "09:00", 10),
     train("one", "b", "d", "10:00", "11:00", 10)],
    [train("one", "a", "b", "08:00", "09:00", 10, run="r"),
     train("two", "b", "d", "10:00", "11:00", 10, run="r", sequence=2)],
    [train("one", "a", "b", "08:00", "09:00", 10, run="r"),
     train("two", "b", "d", "08:59", "11:00", 10, run="r", sequence=1)],
])
def test_invalid_run_or_ids_are_rejected(services):
    with pytest.raises(ValueError):
        repository(services)


def test_unknown_station_and_cross_city_transfer_rejected():
    services = [train("one", "a", "b", "08:00", "09:00", 10)]
    with pytest.raises(ValueError, match="未知车站"):
        repository(services, stations=[Station("a", "a", "A")])
    with pytest.raises(ValueError, match="同一城市"):
        repository(services, [TransferRule("a", "b", 20)])


def test_directional_rules_must_be_unique():
    with pytest.raises(ValueError, match="重复"):
        repository([train("one", "a", "b", "08:00", "09:00", 10)],
                   [TransferRule("a", "a", 20), TransferRule("a", "a", 30)])
