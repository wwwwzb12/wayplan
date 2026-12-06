from copy import deepcopy
from datetime import timedelta
from decimal import Decimal

import pytest

from routepilot.importing import DataImportError, parse_bundle
from routepilot.models import SearchRequest
from routepilot.search import RouteSearchEngine
from routepilot.sqlite_data import SQLiteDataProvider, SQLiteStore
from tests.data_fixtures import AS_OF, dataset
from tests.helpers import DAY


def prepare(tmp_path, payload=None):
    path = tmp_path / "rail.sqlite"
    store = SQLiteStore(path)
    store.import_bundle(parse_bundle(payload or dataset()))
    return store, SQLiteDataProvider(path, "sample-mock", clock=lambda: AS_OF)


def query(provider, origin="A", destination="C", day=DAY):
    return RouteSearchEngine(provider).search(SearchRequest(origin, destination, day))


def test_nonadditive_through_price_is_one_ride_and_overnight(tmp_path):
    store, provider = prepare(tmp_path)
    route = query(provider).recommendations.cheapest
    assert route.total_fare == Decimal("20.00")  # Explicit AC, never AB + BC = 25.
    assert route.transfer_count == 0 and len(route.legs) == 1
    assert route.arrival.day == 19 and route.duration == timedelta(hours=4)
    assert route.services[0].ticket_info.offer_id == "ac"
    assert query(provider, "B", "C", DAY + timedelta(days=1)).recommendations.cheapest.total_fare == Decimal(15)
    assert len(store.load("sample-mock").tables["stops"]) == 3


@pytest.mark.parametrize("status", ["UNKNOWN", "UNAVAILABLE"])
def test_inventory_is_not_inferred_from_available_adjacent_intervals(tmp_path, status):
    payload = dataset()
    payload["offers"][2]["availability"] = status
    _, provider = prepare(tmp_path, payload)
    result = query(provider)
    assert not result.pareto
    assert any(status in notice for notice in result.notices)
    assert provider.inspect()["tables"]["offers"][2]["effective_availability"] == status


@pytest.mark.parametrize("table", ["source", "stations", "runs", "stops", "offers"])
def test_stale_dependencies_exclude_tickets_and_remain_visible(tmp_path, table):
    payload = dataset()
    row = payload[table] if table == "source" else payload[table][0 if table != "offers" else 2]
    row["valid_until"] = AS_OF.isoformat()  # Expired exactly at boundary.
    _, provider = prepare(tmp_path, payload)
    assert not query(provider).pareto
    view = provider.inspect()
    assert view["tables"]["offers"][2]["effective_availability"] == "UNKNOWN"


def test_duplicates_updates_old_updates_and_conflicts_are_atomic(tmp_path):
    store, provider = prepare(tmp_path)
    original = dataset()
    report = store.import_bundle(parse_bundle(original))
    assert report.unchanged == 11 and report.inserted == 0
    patch = {"schema_version": 1, "source": original["source"], "offers": [deepcopy(original["offers"][2])]}
    patch["offers"][0].update(fare="12.00", fetched_at="2026-10-17T11:00:00+08:00")
    with pytest.raises(DataImportError):
        store.import_bundle(parse_bundle(patch))
    assert query(provider).recommendations.cheapest.total_fare == Decimal(20)
    assert store.import_bundle(parse_bundle(patch), on_conflict="update").updated == 1
    assert query(provider).recommendations.cheapest.total_fare == Decimal(12)
    assert store.import_bundle(parse_bundle(original), on_conflict="update").stale_ignored == 1
    assert query(provider).recommendations.cheapest.total_fare == Decimal(12)
    patch["offers"][0]["fare"] = "13.00"  # Same timestamp, conflicting content.
    with pytest.raises(DataImportError, match="相同获取时间"):
        store.import_bundle(parse_bundle(patch), on_conflict="update")


def test_bad_update_rolls_back_previous_successful_rows(tmp_path):
    store, provider = prepare(tmp_path)
    patch = dataset()
    patch["offers"][2].update(fare="5.00", fetched_at="2026-10-17T11:00:00+08:00")
    patch["stops"][1].update(arrival="2026-10-18T00:00:00+08:00", fetched_at="2026-10-17T11:00:00+08:00")
    with pytest.raises(DataImportError):
        store.import_bundle(parse_bundle(patch), on_conflict="update")
    assert query(provider).recommendations.cheapest.total_fare == Decimal(20)


def test_sources_are_namespaced_and_cannot_be_reclassified(tmp_path):
    store, simulated = prepare(tmp_path)
    declared_external = dataset()  # Synthetic fixture testing metadata isolation only.
    declared_external["source"].update(id="external-test", is_simulated=False,
                                       name="非模拟分类隔离测试（内容仍为虚构测试数据）")
    store.import_bundle(parse_bundle(declared_external))
    external = SQLiteDataProvider(store.path, "external-test", clock=lambda: AS_OF)
    assert query(simulated).source.is_simulated
    assert query(external).source.is_simulated is False
    changed = dataset()
    changed["source"].update(is_simulated=False, fetched_at="2026-10-17T11:00:00+08:00")
    with pytest.raises(DataImportError, match="不能修改来源"):
        store.import_bundle(parse_bundle(changed), on_conflict="update")


def test_snapshot_contract_rejects_unknown_or_wrong_source_even_from_custom_provider(tmp_path):
    from dataclasses import replace
    from routepilot.provenance import Availability

    _, provider = prepare(tmp_path)
    start, end = SearchRequest("A", "C", DAY).departure_window
    snapshot = provider.get_timetable(start, end + timedelta(days=3))
    service = snapshot.ticket_services[0]
    info = service.ticket_info
    unknown = replace(service, ticket_info=replace(info, availability=Availability.UNKNOWN))
    with pytest.raises(ValueError, match="AVAILABLE"):
        replace(snapshot, ticket_services=(unknown,))
    other_source = replace(info.metadata, source_id="other")
    with pytest.raises(ValueError, match="来源"):
        replace(snapshot, ticket_services=(replace(service, ticket_info=replace(info, metadata=other_source)),))
