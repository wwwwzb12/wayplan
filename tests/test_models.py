from datetime import date, datetime, time, timezone
from decimal import Decimal

import pytest

from routepilot.models import (
    CHINA_TZ, RideLeg, Route, SearchRequest, TrainService, TransferInfo, TransferRule,
)


def service(**changes):
    values = dict(id="s1", run_id="run", train_code="MOCK1", sequence=0,
                  origin_station_id="a", destination_station_id="b",
                  departure=datetime(2026, 10, 18, 23, tzinfo=CHINA_TZ),
                  arrival=datetime(2026, 10, 19, 1, tzinfo=CHINA_TZ),
                  fare=Decimal("20.00"))
    values.update(changes)
    return TrainService(**values)


def test_concrete_overnight_times():
    assert (service().arrival - service().departure).total_seconds() == 7200


@pytest.mark.parametrize("changes", [
    {"fare": Decimal("-1")}, {"fare": Decimal("NaN")}, {"fare": 1.5},
    {"fare": Decimal("1.001")}, {"sequence": -1},
    {"departure": datetime(2026, 10, 18, 23)},
    {"arrival": datetime(2026, 10, 18, 22, tzinfo=CHINA_TZ)},
])
def test_invalid_services(changes):
    with pytest.raises(ValueError):
        service(**changes)


@pytest.mark.parametrize("changes", [
    {"max_transfers": 3}, {"max_transfers": True}, {"budget": Decimal("NaN")},
    {"budget": Decimal("-1")}, {"min_transfer_minutes": -1},
    {"earliest_departure": time(20), "latest_departure": time(8)},
    {"max_journey_minutes": 0}, {"origin_city": "B", "destination_city": "B"},
])
def test_invalid_requests(changes):
    values = dict(origin_city="A", destination_city="B", departure_date=date(2026, 10, 18))
    values.update(changes)
    with pytest.raises(ValueError):
        SearchRequest(**values)


def test_transfer_rule_validation():
    with pytest.raises(ValueError):
        TransferRule("a", "b", -1)


def test_aware_input_is_normalized_to_china_time():
    segment = service(departure=datetime(2026, 10, 18, 15, tzinfo=timezone.utc))
    assert segment.departure.hour == 23
    assert segment.departure.tzinfo is CHINA_TZ


def test_model_rejects_empty_and_inconsistent_ride_or_route():
    with pytest.raises(ValueError):
        RideLeg(())
    with pytest.raises(ValueError):
        Route((), ())
    with pytest.raises(ValueError):
        RideLeg((service(), service(id="different", run_id="other")))
    with pytest.raises(ValueError):
        Route((RideLeg((service(),)), RideLeg((service(),))), ())


def test_model_rejects_infeasible_or_mismatched_transfer():
    first = service()
    with pytest.raises(ValueError, match="不足"):
        TransferInfo("b", "b", first.arrival, first.arrival, 20)
    second = service(id="second", run_id="other", origin_station_id="b", destination_station_id="d",
                     departure=datetime(2026, 10, 19, 2, tzinfo=CHINA_TZ),
                     arrival=datetime(2026, 10, 19, 3, tzinfo=CHINA_TZ))
    mismatch = TransferInfo("wrong", "b", first.arrival, second.departure, 20)
    with pytest.raises(ValueError, match="不一致"):
        Route((RideLeg((first,)), RideLeg((second,))), (mismatch,))


def test_price_validation_allows_trailing_zeroes_but_never_rounds_subcent_fares():
    assert service(fare=Decimal("1.000")).fare == Decimal("1.00")
    with pytest.raises(ValueError):
        service(fare=Decimal("0.00001"))
