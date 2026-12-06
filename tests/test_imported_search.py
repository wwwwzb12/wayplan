"""Cross-run routing and policy checks on synthetic imported datasets."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from itertools import product

import pytest

from routepilot.importing import DataImportError, parse_bundle
from routepilot.models import SearchRequest
from routepilot.search import RouteSearchEngine
from tests.data_fixtures import AS_OF, META, dataset
from tests.helpers import DAY
from tests.test_sqlite_data import prepare, query


def connection_dataset(cross_station=False):
    payload = dataset()
    # AB on one run, B(C) on a different run, with a cheaper explicit transfer.
    payload["offers"][2]["fare"] = "50.00"
    payload["runs"].append(dict(id="r2", train_code="MOCK-IMPORT-2", operating_date="2026-10-19", **META))
    sid = "b2" if cross_station else "b"
    if cross_station:
        payload["stations"].append(dict(id="b2", name="B二站", city="B", **META))
        payload["transfers"].append(dict(from_station_id="b", to_station_id="b2", minimum_minutes=40, **META))
    payload["stops"].extend([
        dict(run_id="r2", sequence=0, station_id=sid, arrival=None, departure="2026-10-19T01:40:00+08:00", **META),
        dict(run_id="r2", sequence=1, station_id="c", arrival="2026-10-19T02:40:00+08:00", departure=None, **META),
    ])
    payload["offers"].append(dict(id="r2-bc", run_id="r2", origin_sequence=0, destination_sequence=1,
                                   seat_class="二等座", fare="5.00", availability="AVAILABLE", **META))
    return payload


def test_imported_atomic_rides_match_independent_exhaustive_paths(tmp_path):
    _, provider = prepare(tmp_path, connection_dataset())
    request = SearchRequest("A", "C", DAY)
    start, end = request.departure_window
    snapshot = provider.get_timetable(start, end + timedelta(days=3))
    vectors = set()
    # Independent finite sequence enumeration, no production labels/continuation.
    for count in range(1, 4):
        for rides in product(snapshot.ticket_services, repeat=count):
            if rides[0].origin_station_id != "a" or rides[-1].destination_station_id != "c":
                continue
            if not start <= rides[0].departure <= end:
                continue
            if any(left.run_id == right.run_id or left.destination_station_id != right.origin_station_id
                   or right.departure - left.arrival < timedelta(minutes=20)
                   for left, right in zip(rides, rides[1:])):
                continue
            duration = rides[-1].arrival - rides[0].departure
            if duration <= timedelta(days=3):
                vectors.add((sum((r.fare for r in rides), Decimal(0)), duration, count - 1))
    expected = {v for v in vectors if not any(other != v and all(a <= b for a, b in zip(other, v))
                                             for other in vectors)}
    result = RouteSearchEngine(provider).search(request)
    assert {(r.total_fare, r.duration, r.transfer_count) for r in result.pareto} == expected
    assert result.recommendations.cheapest.total_fare == Decimal(15)
    assert result.recommendations.cheapest.transfer_count == 1


def test_cross_station_exact_boundary_and_stale_rule_do_not_fall_back(tmp_path):
    payload = connection_dataset(cross_station=True)
    store, provider = prepare(tmp_path, payload)
    assert query(provider).recommendations.cheapest.total_fare == Decimal(15)
    patch = {"schema_version": 1, "source": payload["source"], "transfers": deepcopy(payload["transfers"])}
    patch["transfers"][0].update(fetched_at="2026-10-17T11:00:00+08:00", valid_until=AS_OF.isoformat())
    store.import_bundle(parse_bundle(patch), on_conflict="update")
    assert query(provider).recommendations.cheapest.total_fare == Decimal(50)


def test_stale_same_station_rule_cannot_revert_to_shorter_user_default(tmp_path):
    payload = connection_dataset()
    payload["transfers"] = [dict(from_station_id="b", to_station_id="b", minimum_minutes=40,
                                  **(META | {"valid_until": AS_OF.isoformat()}))]
    _, provider = prepare(tmp_path, payload)
    # Falling back to the user default of 20 minutes would incorrectly admit AB + r2-BC.
    assert query(provider).recommendations.cheapest.total_fare == Decimal(50)


def test_future_observations_are_unknown_and_unavailable_quotes_not_routed(tmp_path):
    payload = dataset()
    payload["offers"][2]["fetched_at"] = "2026-10-17T13:00:00+08:00"
    _, provider = prepare(tmp_path, payload)
    assert not query(provider).pareto
    record = provider.inspect()["tables"]["offers"][2]
    assert record["not_yet_valid"] and record["effective_availability"] == "UNKNOWN"


def test_duplicate_rows_and_ignore_policy_and_natural_key_uniqueness(tmp_path):
    payload = dataset()
    payload["offers"].append(deepcopy(payload["offers"][2]))
    store, provider = prepare(tmp_path, payload)
    assert len(store.load("sample-mock").tables["offers"]) == 3
    patch = dataset()
    patch["offers"][2]["fare"] = "1.00"
    assert store.import_bundle(parse_bundle(patch), on_conflict="ignore").ignored == 1
    assert query(provider).recommendations.cheapest.total_fare == Decimal(20)
    duplicate = deepcopy(patch["offers"][2])
    duplicate["id"] = "ac-another-id"
    with pytest.raises(DataImportError, match="UNIQUE"):
        store.import_bundle(parse_bundle({"schema_version": 1, "source": payload["source"], "offers": [duplicate]}))
    assert len(store.load("sample-mock").tables["offers"]) == 3


def test_quote_exposes_earliest_expiration_of_all_dependencies(tmp_path):
    payload = dataset()
    payload["source"]["valid_until"] = "2026-10-18T00:00:00+08:00"
    _, provider = prepare(tmp_path, payload)
    ticket = query(provider).recommendations.cheapest.services[0].ticket_info
    assert ticket.effective_valid_until < ticket.metadata.valid_until
    assert ticket.checked_at == AS_OF
