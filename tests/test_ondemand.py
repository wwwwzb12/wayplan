"""Synthetic only: acquisition, freshness, quotas and existing engine integration."""

import asyncio
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import sqlite3
import time

import pytest

from routepilot.mock_ondemand import MockOnDemandProvider
from routepilot.models import CHINA_TZ, SearchRequest, Station, TransferRule
from routepilot.ondemand import (AcquisitionConfig, IntervalQuery, OnDemandCollector,
                                ProviderPolicy, plan_on_demand)
from routepilot.ondemand_cache import OnDemandCache
from routepilot.planning import AlternativeLimits
from routepilot.topology import NetworkTopology
from tests.helpers import DAY, repository, train

AT = datetime(2026, 10, 17, 12, tzinfo=CHINA_TZ)
DAY_NOV = date(2026, 11, 1)


def run(coro):
    return asyncio.run(coro)


def test_topology_walks_do_not_prune_city_revisits():
    graph = NetworkTopology(("A", "B", "C", "X"),
                            (("A", "B"), ("B", "A"), ("A", "C"), ("X", "C")), DAY, DAY, True, "v1")
    assert graph.candidate_intervals("A", "C", 0) == (("A", "C"),)
    assert graph.candidate_intervals("A", "C", 1) == (("A", "C"),)
    assert graph.candidate_intervals("A", "C", 2) == (("A", "B"), ("A", "C"), ("B", "A"))


def test_direct_one_two_transfers_candidates():
    edges = (("A", "D"), ("A", "B"), ("B", "D"), ("B", "C"), ("C", "D"))
    graph = NetworkTopology(("A", "B", "C", "D"), edges, DAY, DAY, True, "test")
    assert set(graph.candidate_intervals("A", "D", 0)) == {edges[0]}
    assert set(graph.candidate_intervals("A", "D", 1)) == set(edges[:3])
    assert set(graph.candidate_intervals("A", "D", 2)) == set(edges)


def test_mock_end_to_end_and_persistent_cache(tmp_path):
    path = tmp_path / "cache.sqlite"
    request = SearchRequest("长沙", "北京", DAY_NOV, budget=Decimal("500"))
    provider = MockOnDemandProvider(lambda: AT)
    first = run(plan_on_demand(provider, path, request, clock=lambda: AT))
    assert first["status"] == "found", first.get("acquisition")
    assert first["data_source"]["is_simulated"]
    assert first["recommendations"]["fastest"]["total_fare_cny"] == "480.00"
    assert first["recommendations"]["fastest"]["duration_minutes"] == 390
    assert not first["alternatives"]["triggered"]
    assert first["acquisition"]["max_transfers_covered"] == 4
    assert len(provider.calls) == len(set(provider.calls))
    second_provider = MockOnDemandProvider(lambda: AT)
    second = run(plan_on_demand(second_provider, path, request, clock=lambda: AT))
    assert second["pareto"] == first["pareto"]
    assert not second_provider.calls
    assert second["acquisition"]["stats"]["cache_hits"] > 0
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT source_id,fetched_at,valid_until FROM od_cache").fetchone()


def test_single_flight_concurrent_queries(tmp_path):
    provider = MockOnDemandProvider(lambda: AT)
    collector = OnDemandCollector(provider, OnDemandCache(tmp_path / "c.sqlite"), clock=lambda: AT)
    q = IntervalQuery("长沙", "武汉", DAY_NOV)

    async def scenario():
        return await asyncio.gather(*(collector.fetch("timetable", q) for _ in range(12)))

    results = run(scenario())
    assert all(r == results[0] for r in results)
    assert len(provider.calls) == 1 and collector.stats["deduplicated"] == 11


def test_inventory_expires_before_static_no_stale_fallback(tmp_path):
    clock = [AT]
    provider = MockOnDemandProvider(lambda: clock[0])
    cache = OnDemandCache(tmp_path / "c.sqlite")
    q = IntervalQuery("长沙", "北京", DAY_NOV)
    collector = OnDemandCollector(provider, cache, clock=lambda: clock[0])
    for kind in ("timetable", "fare", "inventory"):
        run(collector.fetch(kind, q))
    clock[0] += timedelta(seconds=46)
    for kind in ("timetable", "fare", "inventory"):
        run(collector.fetch(kind, q))
    assert [c[0] for c in provider.calls].count("inventory") == 2
    assert [c[0] for c in provider.calls].count("timetable") == 1
    assert [c[0] for c in provider.calls].count("fare") == 1


class FaultProvider(MockOnDemandProvider):
    fault = "timeout"

    async def query_trains(self, a, b, d, kind):
        if self.fault == "timeout":
            await asyncio.sleep(1)
        if self.fault == "exception":
            raise RuntimeError("synthetic failure")
        batch = await super().query_trains(a, b, d, kind)
        if self.fault == "expired":
            return replace(batch, fetched_at=AT-timedelta(hours=1), valid_until=AT-timedelta(minutes=1))
        if self.fault == "partial":
            return replace(batch, complete=False)
        if self.fault == "unknown" and kind == "inventory":
            for row in batch.data["offers"]:
                row["availability"] = "UNKNOWN"
        if self.fault == "missing" and kind == "fare":
            return replace(batch, data={"offers": []})
        if self.fault == "unavailable" and kind == "inventory":
            for row in batch.data["offers"]:
                row["availability"] = "UNAVAILABLE"
        if self.fault == "wrong_date" and kind == "timetable" and batch.data["journeys"]:
            for field in ("departure", "arrival"):
                row = batch.data["journeys"][0]
                row[field] = (datetime.fromisoformat(row[field]) + timedelta(days=1)).isoformat()
        return batch


@pytest.mark.parametrize("fault,code", [("timeout", "QUERY_TIMEOUT"), ("exception", "QUERY_FAILED"),
                                       ("expired", "QUERY_FAILED"), ("partial", "PARTIAL_RESPONSE"),
                                       ("unknown", "INVENTORY_UNKNOWN"), ("missing", "INCONSISTENT_QUOTES"),
                                       ("wrong_date", "INVALID_INTERVAL")])
def test_faults_are_incomplete_not_proof_of_no_trains(tmp_path, fault, code):
    provider = FaultProvider(lambda: AT)
    provider.fault = fault
    config = AcquisitionConfig(timeout_seconds=.01, total_timeout_seconds=3, concurrency=4)
    result = run(plan_on_demand(provider, tmp_path / "c.sqlite",
                               SearchRequest("长沙", "北京", DAY_NOV, max_transfers=0, max_journey_minutes=600),
                               AlternativeLimits(max_transfers=0), config, clock=lambda: AT))
    assert result["status"] == "data_incomplete", result
    assert code in result["reason_codes"]
    assert not result["ok"]


def test_unavailable_is_not_unknown(tmp_path):
    provider = FaultProvider(lambda: AT)
    provider.fault = "unavailable"
    result = run(plan_on_demand(provider, tmp_path / "c.sqlite", SearchRequest("长沙", "北京", DAY_NOV),
                               clock=lambda: AT))
    assert result["status"] == "no_route"
    assert result["recommendations"] is None and not result["reason_codes"]
    assert "现实" in result["message"]


@pytest.mark.parametrize("config", [AcquisitionConfig(max_queries=1), AcquisitionConfig(max_days=1)])
def test_resource_limits_fail_closed(tmp_path, config):
    result = run(plan_on_demand(MockOnDemandProvider(lambda: AT), tmp_path / "c.sqlite",
                               SearchRequest("长沙", "北京", DAY_NOV), config=config, clock=lambda: AT))
    assert result["status"] == "data_incomplete" and "QUERY_LIMIT" in result["reason_codes"]
    assert result["acquisition"]["stats"]["provider_calls"] == 1


def test_unknown_city_is_data_incomplete(tmp_path):
    result = run(plan_on_demand(MockOnDemandProvider(lambda: AT), tmp_path / "c.sqlite",
                               SearchRequest("广州", "北京", DAY_NOV), clock=lambda: AT))
    assert result["status"] == "data_incomplete" and "TOPOLOGY_INCOMPLETE" in result["reason_codes"]


def test_cache_rejects_import_database(tmp_path):
    path = tmp_path / "real.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sources (id TEXT)")
    with pytest.raises(ValueError, match="独立数据库"):
        OnDemandCache(path)
    with sqlite3.connect(path) as db:
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='od_cache'").fetchone()


def test_rate_limit_and_concurrency_enforced(tmp_path):
    class Observed(MockOnDemandProvider):
        policy = ProviderPolicy(50, 2, "synthetic quota")

        def __init__(self):
            super().__init__(lambda: AT)
            self.starts, self.active, self.peak = [], 0, 0

        async def query_trains(self, a, b, d, kind):
            self.starts.append(time.monotonic())
            self.active += 1
            self.peak = max(self.active, self.peak)
            try:
                await asyncio.sleep(.045)
                return await super().query_trains(a, b, d, kind)
            finally:
                self.active -= 1

    provider = Observed()
    collector = OnDemandCollector(provider, OnDemandCache(tmp_path / "c.sqlite"), clock=lambda: AT)

    async def scenario():
        await asyncio.gather(*(collector.fetch(kind, IntervalQuery("长沙", "北京", DAY_NOV))
                               for kind in ("timetable", "fare", "inventory")))
    run(scenario())
    assert provider.peak == 2
    assert all(b-a >= .019 for a, b in zip(provider.starts, provider.starts[1:]))


def test_cache_expiry_not_extended_on_hit(tmp_path):
    clock = [AT]
    collector = OnDemandCollector(MockOnDemandProvider(lambda: clock[0]), OnDemandCache(tmp_path / "c.sqlite"),
                                  clock=lambda: clock[0])
    q = IntervalQuery("长沙", "北京", DAY_NOV)
    first = run(collector.fetch("inventory", q))
    clock[0] += timedelta(seconds=20)
    second = run(collector.fetch("inventory", q))
    assert first["valid_until"] == second["valid_until"]


def test_static_mock_through_train_not_counted_as_transfer(tmp_path):
    fixture = repository([train("ab", "A", "B", "08:00", "09:00", 20, run="r", sequence=0),
                          train("bc", "B", "C", "09:02", "10:00", 30, run="r", sequence=1)]).timetable
    result = run(plan_on_demand(MockOnDemandProvider(lambda: AT, fixture), tmp_path / "c.sqlite",
                               SearchRequest("A", "C", DAY, max_transfers=0, max_journey_minutes=240),
                               AlternativeLimits(max_transfers=0), clock=lambda: AT))
    assert result["engine_status"] == "found"
    assert result["recommendations"]["fastest"]["transfer_count"] == 0
    assert result["recommendations"]["fastest"]["total_fare_cny"] == "50.00"


def test_cross_day_second_train_is_queried_by_boarding_date(tmp_path):
    fixture = repository([train("ab", "A", "B", "23:00", "00:30", 20, arrival_day=1),
                          train("bc", "B", "C", "01:00", "03:00", 30, departure_day=1, arrival_day=1)]).timetable
    provider = MockOnDemandProvider(lambda: AT, fixture)
    result = run(plan_on_demand(provider, tmp_path / "c.sqlite",
                               SearchRequest("A", "C", DAY, budget=Decimal(50), max_journey_minutes=300),
                               clock=lambda: AT))
    assert result["engine_status"] == "found"
    route = result["recommendations"]["fastest"]
    assert route["duration_minutes"] == 240 and route["transfer_count"] == 1
    assert route["transfers"][0]["available_minutes"] == 30
    assert any(c[1:4] == ("B", "C", DAY+timedelta(days=1)) for c in provider.calls if len(c) == 4)


def test_cross_station_missing_rule_stays_infeasible(tmp_path):
    stations = (Station("A", "A", "A"), Station("B1", "B1", "B"),
                Station("B2", "B2", "B"), Station("C", "C", "C"))
    trains = [train("ab", "A", "B1", "08:00", "09:00", 20), train("bc", "B2", "C", "09:45", "11:00", 30)]
    for minutes, expected in ((None, "no_route"), (60, "no_route"), (40, "found")):
        rules = () if minutes is None else (TransferRule("B1", "B2", minutes),)
        fixture = repository(trains, rules, stations).timetable
        result = run(plan_on_demand(MockOnDemandProvider(lambda: AT, fixture), tmp_path / f"{minutes}.sqlite",
                                   SearchRequest("A", "C", DAY, max_journey_minutes=240), clock=lambda: AT))
        assert result["engine_status"] == expected


def test_both_alternatives_use_only_fetched_trains_and_independent_bounds(tmp_path):
    fixture = repository([train("direct", "A", "D", "08:00", "10:00", 100),
                          train("ab", "A", "B", "08:00", "09:00", 20),
                          train("bc", "B", "C", "09:30", "10:30", 20),
                          train("cd", "C", "D", "11:00", "12:00", 20)]).timetable
    result = run(plan_on_demand(MockOnDemandProvider(lambda: AT, fixture), tmp_path / "c.sqlite",
                               SearchRequest("A", "D", DAY, budget=Decimal(60), max_transfers=0, max_journey_minutes=240),
                               AlternativeLimits(Decimal(150), 2), clock=lambda: AT))
    assert result["engine_status"] == "no_route" and result["alternatives"]["triggered"]
    budget, transfers = (result["alternatives"][d] for d in ("budget", "transfers"))
    assert budget["required_limit"] == "100.00" and budget["query"]["max_transfers"] == 0
    assert transfers["required_limit"] == 2 and transfers["query"]["budget"] == "60"
    assert transfers["result"]["recommendations"]["fastest"]["transfer_count"] == 2


@pytest.mark.parametrize("kwargs", [{"inventory_ttl": 86400}, {"concurrency": 0}, {"timeout_seconds": float("nan")}, {"max_days": 1.5}])
def test_invalid_config(kwargs):
    with pytest.raises(ValueError):
        AcquisitionConfig(**kwargs)


def test_single_flight_across_collectors_sharing_cache(tmp_path):
    class Slow(MockOnDemandProvider):
        async def query_trains(self, *args):
            await asyncio.sleep(.04)
            return await super().query_trains(*args)

    provider = Slow(lambda: AT)
    collectors = [OnDemandCollector(provider, OnDemandCache(tmp_path / "shared.sqlite"), clock=lambda: AT)
                  for _ in range(3)]
    q = IntervalQuery("长沙", "北京", DAY_NOV)

    async def scenario():
        return await asyncio.gather(*(c.fetch("inventory", q) for c in collectors))
    assert len(run(scenario())) == 3
    assert len(provider.calls) == 1
    assert sum(c.stats["deduplicated"] for c in collectors) == 2


def test_refresh_failure_never_reuses_expired_inventory(tmp_path):
    clock = [AT]
    provider = FaultProvider(lambda: clock[0])
    provider.fault = "none"
    request = SearchRequest("长沙", "北京", DAY_NOV, max_transfers=0, max_journey_minutes=600)
    limits = AlternativeLimits(max_transfers=0)
    path = tmp_path / "cache.sqlite"
    assert run(plan_on_demand(provider, path, request, limits, clock=lambda: clock[0]))["status"] == "found"
    clock[0] += timedelta(seconds=46)
    provider.fault = "exception"
    output = run(plan_on_demand(provider, path, request, limits, clock=lambda: clock[0]))
    assert output["status"] == "data_incomplete"
    assert output["recommendations"] is None and not output["pareto"]
    assert "QUERY_FAILED" in output["reason_codes"]


def test_shorter_config_ttl_applies_to_existing_cache(tmp_path):
    clock = [AT]
    provider = MockOnDemandProvider(lambda: clock[0])
    cache = OnDemandCache(tmp_path / "c.sqlite")
    q = IntervalQuery("长沙", "北京", DAY_NOV)
    run(OnDemandCollector(provider, cache, clock=lambda: clock[0]).fetch("inventory", q))
    clock[0] += timedelta(seconds=10)
    run(OnDemandCollector(provider, cache, AcquisitionConfig(inventory_ttl=5), clock=lambda: clock[0]).fetch("inventory", q))
    assert len(provider.calls) == 2


@pytest.mark.parametrize("fault", ["exception", "expired", "partial"])
def test_topology_faults_are_incomplete(tmp_path, fault):
    class BadTopology(MockOnDemandProvider):
        async def get_topology(self):
            if fault == "exception":
                raise RuntimeError("synthetic topology failure")
            batch = await super().get_topology()
            if fault == "expired":
                return replace(batch, fetched_at=AT-timedelta(hours=2), valid_until=AT-timedelta(hours=1))
            batch.data["network"]["complete"] = False
            return batch

    output = run(plan_on_demand(BadTopology(lambda: AT), tmp_path / "c.sqlite",
                               SearchRequest("长沙", "北京", DAY_NOV), clock=lambda: AT))
    assert output["status"] == "data_incomplete" and not output["ok"]
    if fault == "partial":
        assert output["recommendations"] is not None  # valid candidates may still be shown


def test_total_deadline_cancels_pending_and_releases_leases(tmp_path):
    provider = FaultProvider(lambda: AT)
    output = run(plan_on_demand(provider, tmp_path / "c.sqlite", SearchRequest("长沙", "北京", DAY_NOV),
                               config=AcquisitionConfig(timeout_seconds=1, total_timeout_seconds=.1), clock=lambda: AT))
    assert output["status"] == "data_incomplete"
    assert "ACQUISITION_TIMEOUT" in output["reason_codes"]
    with sqlite3.connect(tmp_path / "c.sqlite") as db:
        assert db.execute("SELECT COUNT(*) FROM od_leases").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM od_flights").fetchone()[0] == 0


def test_date_boundary_year_end(tmp_path):
    request = SearchRequest("长沙", "北京", date(2026, 12, 31), max_journey_minutes=180)
    provider = MockOnDemandProvider(lambda: AT)
    output = run(plan_on_demand(provider, tmp_path / "c.sqlite", request, clock=lambda: AT))
    assert output["status"] == "no_route"  # all trip durations exceed 180; no false route
    assert any(c[-1] == date(2027, 1, 1) for c in provider.calls if len(c) == 4)


def test_empty_responses_use_short_ttl(tmp_path):
    provider = MockOnDemandProvider(lambda: AT)
    collector = OnDemandCollector(provider, OnDemandCache(tmp_path / "c.sqlite"), clock=lambda: AT)
    batch = run(collector.fetch("timetable", IntervalQuery("北京", "不存在", DAY_NOV)))
    assert not batch["data"]["journeys"]
    assert datetime.fromisoformat(batch["valid_until"]) - AT == timedelta(seconds=15)


def test_query_cache_does_not_mix_sources(tmp_path):
    from routepilot.mock_ondemand import MOCK_ONDEMAND_SOURCE

    first = MockOnDemandProvider(lambda: AT)
    second = MockOnDemandProvider(lambda: AT)
    second.source = replace(MOCK_ONDEMAND_SOURCE, id="another-synthetic-source")
    cache = OnDemandCache(tmp_path / "c.sqlite")
    q = IntervalQuery("长沙", "北京", DAY_NOV)
    run(OnDemandCollector(first, cache, clock=lambda: AT).fetch("inventory", q))
    run(OnDemandCollector(second, cache, clock=lambda: AT).fetch("inventory", q))
    assert len(first.calls) == len(second.calls) == 1


def test_cache_isolates_provenance_category_even_with_same_source_id(tmp_path):
    # Both providers are synthetic test fixtures. False here tests only a
    # conflicting declaration; no genuine railway data or API is involved.
    first = MockOnDemandProvider(lambda: AT)
    second = MockOnDemandProvider(lambda: AT)
    second.source = replace(second.source, is_simulated=False)
    cache = OnDemandCache(tmp_path / "c.sqlite")
    q = IntervalQuery("长沙", "北京", DAY_NOV)
    run(OnDemandCollector(first, cache, clock=lambda: AT).fetch("inventory", q))
    run(OnDemandCollector(second, cache, clock=lambda: AT).fetch("inventory", q))
    assert len(first.calls) == len(second.calls) == 1
    with sqlite3.connect(cache.path) as db:
        assert db.execute("SELECT COUNT(DISTINCT namespace) FROM od_cache").fetchone()[0] == 2
