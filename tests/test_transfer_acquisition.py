"""Synthetic transfer workflow; fake transport controls never send HTTP.

Positive train combinations use SYNTHETIC offers only. Real-mode budget tests
use empty control responses (no invented real trains) or deliberately reject
synthetic data. No successful new real transfer combination is claimed.
"""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import importlib.util
import json
from pathlib import Path
import socket

import pytest

from routepilot.models import CHINA_TZ, SearchRequest, TransferRule
from routepilot.presentation import render_text
from routepilot.provenance import Availability
from routepilot.real_data.contracts import DataNature, ObservationIdentity, ObservationStamp, StandardIntervalBatch
from routepilot.real_data.single_interval import IntervalObservation, RailQueryError
from routepilot.repository import DataSource
from routepilot.transfer_acquisition import BudgetedTransferPlanner, TransferAcquisitionConfig
from routepilot.transfer_candidates import CandidateTopology, discover, pilot_topology
from routepilot.transfer_demo import DEMO_ROWS, DEMO_SOURCE, TransferDemoProvider

AT = datetime(2026, 10, 19, 12, tzinfo=CHINA_TZ)
DAY = date(2026, 10, 20)
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("JUHE_API_KEY", raising=False)
    def forbidden(*args, **kwargs):
        raise AssertionError("No external HTTP/DNS during transfer tests")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


def request(**changes):
    return replace(SearchRequest("长沙", "北京", DAY, budget=Decimal("500")), **changes)


def run(coro):
    return asyncio.run(coro)


def synthetic_plan(req=None, topology=None, rows=DEMO_ROWS, availability=Availability.AVAILABLE, config=None, limits=None):
    t = topology or pilot_topology(simulated=True)
    planner = BudgetedTransferPlanner(t, lambda: TransferDemoProvider(t, lambda: AT, rows, availability),
        DEMO_SOURCE, mode="transfer-demo", clock=lambda: AT, config=config)
    return run(planner.plan(req or request(), limits))


def test_automatic_one_transfer_discovers_hubs_and_existing_pareto():
    out = synthetic_plan(request(max_transfers=1))
    assert out["status"] == "found" and out["ok"], out.get("acquisition")
    assert [r["city"] for r in out["query_plan"]["candidates"]] == ["武汉", "郑州"]
    fastest = out["recommendations"]["fastest"]
    assert fastest["total_fare_cny"] == "420.00" and fastest["duration_minutes"] == 420
    assert [r["train_code"] for r in fastest["legs"]] == ["SYNTH-CW", "SYNTH-WB"]
    assert out["recommendations"]["cheapest"]["total_fare_cny"] == "380.00"
    assert fastest["transfer_count"] == 1
    assert out["coverage_state"] == "ROUTES_FOUND_WITHIN_SCOPE"
    assert out["data_source"]["is_simulated"] and out["supplier_call"]["external_calls_attempted"] == 0
    queries = out["query_plan"]["queries"]
    assert len({(q["origin_city"], q["destination_city"], q["departure_date"]) for q in queries}) == len(queries)


def test_existing_two_transfer_and_direct_remain_supported():
    out = synthetic_plan(request(max_transfers=2))
    assert out["recommendations"]["cheapest"]["total_fare_cny"] == "340.00"
    assert out["recommendations"]["cheapest"]["transfer_count"] == 2
    direct = synthetic_plan(request(max_transfers=0, budget=Decimal("700")))
    assert direct["recommendations"]["fastest"]["legs"][0]["train_code"] == "SYNTH-DIRECT"


def test_both_alternatives_use_same_snapshot_and_independent_constraints():
    out = synthetic_plan(request(max_transfers=0))
    assert out["status"] == "no_route" and out["alternatives"]["triggered"]
    budget, transfers = (out["alternatives"][k] for k in ("budget", "transfers"))
    assert budget["required_limit"] == "650.00" and budget["query"]["max_transfers"] == 0
    assert transfers["required_limit"] == 1 and transfers["query"]["budget"] == "500"
    assert budget["query"]["allow_live_query"] is False
    assert "cache_path" not in budget["query"]
    for entry in (budget, transfers):
        assert entry["satisfies_original_constraints"] is False
        assert all(leg["train_code"].startswith("SYNTH-") for route in entry["result"]["pareto"] for leg in route["legs"])


def test_overnight_suffix_uses_next_boarding_date_and_windows_only_first_leg():
    rows = (("SYNTH-NIGHT-A", "CSQ", "WHN", "23:00", "01:00", 1, "100"),
            ("SYNTH-NIGHT-B", "WHN", "BJP", "02:00", "07:00", 0, "200"))
    from datetime import time
    out = synthetic_plan(request(max_transfers=1, earliest_departure=time(22), latest_departure=time(23, 30)), rows=rows)
    route = out["recommendations"]["fastest"]
    assert route["arrival"].startswith("2026-10-21T07:00") and route["duration_minutes"] == 480
    assert route["legs"][1]["departure"].startswith("2026-10-21T02:00")


@pytest.mark.parametrize("gap,with_rule,feasible", [(50, False, False), (50, True, False), (100, True, True)])
def test_cross_station_requires_explicit_positive_time(gap, with_rule, feasible):
    # arrive WHN at10:00, depart HKN after gap minutes; source is SYNTHETIC.
    t = pilot_topology(simulated=True)
    if with_rule:
        t = replace(t, transfers=(TransferRule("juhe:WHN", "juhe:HKN", 90),))
    clock = datetime(2026, 10, 20, 10, tzinfo=CHINA_TZ) + timedelta(minutes=gap)
    rows = (("SYNTH-A", "CSQ", "WHN", "08:00", "10:00", 0, "100"),
            ("SYNTH-B", "HKN", "BJP", clock.strftime("%H:%M"), "16:00", 0, "200"))
    out = synthetic_plan(request(max_transfers=1, max_journey_minutes=720), t, rows)
    assert out["route_found"] == feasible
    if feasible:
        transfer = out["recommendations"]["fastest"]["transfers"][0]
        assert transfer["cross_station"] and transfer["minimum_minutes"] == 90
    elif not with_rule:
        assert "CROSS_STATION_RULE_MISSING" in out["reason_codes"]


def test_missed_connection_budget_duration_and_minimum_are_not_relaxed():
    rows = (("SYNTH-A", "CSQ", "WHN", "08:00", "10:00", 0, "100"),
            ("SYNTH-B", "WHN", "BJP", "10:10", "15:00", 0, "300"))
    out = synthetic_plan(request(max_journey_minutes=600), rows=rows)
    assert not out["route_found"]  # ten-minute gap < requested twenty, next day > horizon
    assert not synthetic_plan(request(budget=Decimal("50")))["route_found"]
    assert not synthetic_plan(request(max_journey_minutes=200))["route_found"]


@pytest.mark.parametrize("availability,want_partial", [(Availability.UNAVAILABLE, False), (Availability.UNKNOWN, True)])
def test_unavailable_and_unknown_never_become_buyable(availability, want_partial):
    out = synthetic_plan(availability=availability)
    assert not out["route_found"] and not out["pareto"]
    assert (out["status"] == "data_incomplete") == want_partial
    assert ("INVENTORY_UNKNOWN" in out["reason_codes"]) == want_partial
    if not want_partial:
        assert out["coverage_state"] == "NO_MATCH_WITHIN_QUERIED_SCOPE"


def test_same_train_adjacent_ticket_intervals_not_miscounted_as_transfer():
    rows = (("SYNTH-SAME", "CSQ", "WHN", "08:00", "10:00", 0, "100"),
            ("SYNTH-SAME", "WHN", "BJP", "10:05", "15:00", 0, "200"))
    out = synthetic_plan(request(max_journey_minutes=600), rows=rows)
    assert not out["route_found"]  # no quoted through-ticket, no fabricated stay-aboard fare


def test_candidate_caps_dedup_and_revisited_cities_keep_coverage_honest():
    t = pilot_topology(simulated=True)
    plan = discover(t, request(), 4, max_candidates=1)
    assert plan.cities == ("武汉",) and plan.omitted_candidates == 1
    assert len(plan.queries) == len(set(plan.queries))
    out = synthetic_plan(config=TransferAcquisitionConfig(max_candidates=1))
    assert out["route_found"] and out["coverage_state"] == "PARTIAL_ROUTES_FOUND"
    assert "CANDIDATE_LIMIT" in out["reason_codes"]
    cyclic = replace(t, network=replace(t.network, edges=t.network.edges + (("武汉", "长沙"),)))
    found = discover(cyclic, request(), 2)
    assert any(q.origin_city == "武汉" and q.destination_city == "长沙" for q in found.queries)
    assert any(q.origin_city == "长沙" and q.departure_date > DAY for q in found.queries)


@pytest.mark.parametrize("changes", [{"max_days": 1}, {"max_queries": 1}])
def test_schedule_limit_is_explicit_not_proof_of_no_routes(changes):
    out = synthetic_plan(config=TransferAcquisitionConfig(**changes))
    assert out["status"] == "data_incomplete" and "QUERY_PLAN_LIMIT" in out["reason_codes"]


LIVE_SOURCE = DataSource("OFFLINE EMPTY TRANSPORT CONTROL; NOT REAL TRAINS", False, "No train records in this test", "juhe-id817")


class EmptyTransportControl:
    """Simulate attempt counters only; no HTTP and no fabricated real train data."""
    source = LIVE_SOURCE
    requests_attempted = 0
    calls = []
    async def query_interval(self, req):
        from routepilot.ondemand import IntervalQuery
        self.calls.append((req.origin_city, req.destination_city, req.departure_date))
        self.requests_attempted = 1  # simulated accounting value, not a real HTTP call
        stamp = ObservationStamp(AT, AT + timedelta(minutes=5))
        batch = StandardIntervalBatch(ObservationIdentity("juhe-id817", DataNature.REAL_OBSERVED,
            "SYNTHETIC-EMPTY-CONTROL", True), IntervalQuery(req.origin_city, req.destination_city, req.departure_date),
            stamp, stamp, stamp, ())
        return IntervalObservation(batch, (), ())


def controlled_real(config, factory=EmptyTransportControl):
    EmptyTransportControl.calls = []
    t = pilot_topology(simulated=False)
    return BudgetedTransferPlanner(t, factory, LIVE_SOURCE, mode="juhe-auto", config=config, clock=lambda: AT)


@pytest.mark.parametrize("budget", [0, 1, 3])
def test_shared_real_budget_limits_fresh_one_interval_providers(budget):
    out = run(controlled_real(TransferAcquisitionConfig(max_api_requests=budget, allow_live_query=True)).plan(request()))
    assert len(EmptyTransportControl.calls) == out["supplier_call"]["external_calls_attempted"] == budget
    assert len(EmptyTransportControl.calls) == len(set(EmptyTransportControl.calls))
    trace = out["query_plan"]["queries"]
    assert sum(r["status"] == "EMPTY_RESULT" for r in trace) == budget
    assert any(r["status"] == "NOT_QUERIED_BUDGET" for r in trace)
    assert out["coverage_state"] == "INSUFFICIENT_DATA"


def test_juhe_successful_empty_array_is_empty_not_failed_or_partial():
    from routepilot.real_data.juhe import JuheRailAdapter, JuheConfig
    from routepilot.real_data.juhe_stations import JuheStationCatalog
    from routepilot.ondemand import IntervalQuery
    t = pilot_topology(simulated=False)
    catalog = JuheStationCatalog((s.id.removeprefix("juhe:"), s.name, s.city) for s in t.stations)
    class EmptyJuhe(EmptyTransportControl):
        async def query_interval(self, req):
            self.requests_attempted = 1  # offline accounting stub, never HTTP
            return JuheRailAdapter(catalog, JuheConfig()).normalize(
                {"error_code": 0, "reason": "SYNTHETIC EMPTY CONTROL", "result": []},
                IntervalQuery(req.origin_city, req.destination_city, req.departure_date), AT, DataNature.REAL_OBSERVED)
    out = run(controlled_real(TransferAcquisitionConfig(allow_live_query=True), EmptyJuhe).plan(request()))
    assert out["query_plan"]["queries"][0]["status"] == "EMPTY_RESULT"
    assert out["error"] is None


def test_empty_incomplete_observation_without_issues_is_not_complete_empty_result():
    class EmptyPartial(TransferDemoProvider):
        async def query_interval(self, req):
            observation = await super().query_interval(req)
            return replace(observation, batch=replace(observation.batch, offers=(),
                           identity=replace(observation.batch.identity, complete=False)), issues=())
    t = pilot_topology(simulated=True)
    out = run(BudgetedTransferPlanner(t, lambda: EmptyPartial(t, lambda: AT), DEMO_SOURCE,
              mode="transfer-demo", clock=lambda: AT).plan(request()))
    assert out["status"] == "data_incomplete"
    assert out["coverage_state"] == "INSUFFICIENT_DATA"
    assert "PARTIAL_RESPONSE" in out["reason_codes"]
    assert all(row["status"] == "PARTIAL_RESPONSE" for row in out["query_plan"]["queries"])
    assert not out["route_found"] and not out["pareto"]


def test_quota_error_after_received_data_keeps_supplier_numeric_code_in_summary():
    class EmptyThenQuota(EmptyTransportControl):
        count = 0

        async def query_interval(self, req):
            type(self).count += 1
            if self.count > 1:
                self.requests_attempted = 1  # offline accounting, never HTTP
                raise RailQueryError("QUOTA_EXCEEDED", 10013)
            return await super().query_interval(req)
    out = run(controlled_real(TransferAcquisitionConfig(max_api_requests=3, allow_live_query=True),
                             EmptyThenQuota).plan(request()))
    assert out["supplier_call"]["status"] == "partial"
    assert out["supplier_call"]["external_calls_attempted"] == 2
    assert out["supplier_call"]["provider_error_code"] == 10013
    assert "QUOTA_EXCEEDED" in out["reason_codes"]
    assert "错误码：10013" in render_text(out, width=200)
    assert out["error"] is None  # retain usable acquired snapshot, not a total failure


@pytest.mark.parametrize("budget", [1, 3])
def test_live_confirmation_never_inferred_from_configuration(budget):
    def forbidden_factory():
        raise AssertionError("factory must not be called")
    out = run(controlled_real(TransferAcquisitionConfig(max_api_requests=budget), forbidden_factory).plan(request()))
    assert out["error"]["code"] == "LIVE_CONFIRMATION_REQUIRED"
    assert f"最多{budget}次" in out["error"]["message"]
    assert out["supplier_call"]["external_calls_attempted"] == 0
    assert all(r["status"] == "NOT_QUERIED_CONFIRMATION" for r in out["query_plan"]["queries"])


@pytest.mark.parametrize("code", ["QUOTA_EXCEEDED", "SUPPLIER_RATE_LIMITED", "MISSING_CREDENTIAL", "SUPPLIER_TIMEOUT"])
def test_fatal_provider_errors_stop_instead_of_spending_remaining_budget(code):
    class Failed(EmptyTransportControl):
        async def query_interval(self, req):
            self.calls.append((req.origin_city, req.destination_city, req.departure_date))
            self.requests_attempted = 0 if code == "MISSING_CREDENTIAL" else 1
            raise RailQueryError(code, 10012 if code == "QUOTA_EXCEEDED" else None)
    out = run(controlled_real(TransferAcquisitionConfig(max_api_requests=10, allow_live_query=True), Failed).plan(request()))
    assert len(EmptyTransportControl.calls) == 1 and out["error"]["code"] == code
    assert any(r["status"] == "NOT_QUERIED_ABORTED" for r in out["query_plan"]["queries"])
    assert not out["route_found"] and code in out["reason_codes"]


def test_live_mode_rejects_synthetic_observations_and_topology():
    t = pilot_topology(simulated=True)
    with pytest.raises(ValueError):
        BudgetedTransferPlanner(t, EmptyTransportControl, LIVE_SOURCE, mode="juhe-auto")
    class Mixed(EmptyTransportControl):
        async def query_interval(self, req):
            o = await super().query_interval(req)
            return replace(o, batch=replace(o.batch, identity=replace(o.batch.identity, nature=DataNature.SYNTHETIC)))
    out = run(controlled_real(TransferAcquisitionConfig(allow_live_query=True), Mixed).plan(request()))
    assert out["error"]["code"] == "INVALID_RESPONSE" and not out["pareto"]


def test_expired_data_never_used_or_refreshed():
    class Expired(TransferDemoProvider):
        async def query_interval(self, req):
            o = await super().query_interval(req)
            old = ObservationStamp(AT - timedelta(hours=2), AT - timedelta(hours=1))
            return replace(o, batch=replace(o.batch, inventory=old))
    t = pilot_topology(simulated=True)
    out = run(BudgetedTransferPlanner(t, lambda: Expired(t, lambda: AT), DEMO_SOURCE,
        mode="transfer-demo", clock=lambda: AT).plan(request()))
    assert "DATA_EXPIRED" in out["reason_codes"] and not out["route_found"]


def test_missing_suffix_is_incomplete_even_if_original_has_no_route():
    # Only direct and first leg acquired; never synthesize the missing suffix.
    out = synthetic_plan(config=TransferAcquisitionConfig(max_queries=2))
    assert out["coverage_state"] == "INSUFFICIENT_DATA" and not out["route_found"]
    assert out["alternatives"]["budget"]["status"] == "found"  # quoted direct650 exists
    assert out["alternatives"]["transfers"]["status"] == "data_incomplete"
    assert "最小" in out["alternatives"]["budget"]["optimality_scope"]


def test_all_collected_legs_must_match_original_query_and_station_catalog():
    class WrongDate(TransferDemoProvider):
        async def query_interval(self, req):
            return await super().query_interval(replace(req, departure_date=req.departure_date + timedelta(days=1)))
    t = pilot_topology(simulated=True)
    out = run(BudgetedTransferPlanner(t, lambda: WrongDate(t, lambda: AT), DEMO_SOURCE,
        mode="transfer-demo", clock=lambda: AT).plan(request()))
    assert not out["pareto"] and out["error"]["code"] == "INVALID_RESPONSE"


def test_cross_query_offer_id_collisions_cannot_create_a_cheaper_fake_route():
    class Collision(TransferDemoProvider):
        async def query_interval(self, req):
            o = await super().query_interval(req)
            return replace(o, batch=replace(o.batch, offers=tuple(replace(row, offer_id="SYNTH-COLLISION") for row in o.batch.offers)))
    t = pilot_topology(simulated=True)
    out = run(BudgetedTransferPlanner(t, lambda: Collision(t, lambda: AT), DEMO_SOURCE,
        mode="transfer-demo", clock=lambda: AT).plan(request()))
    assert "DUPLICATE_CONFLICT" in out["reason_codes"] and not out["route_found"]


def test_acquisition_timeout_no_retry_or_leaked_pending_loop():
    class Slow(EmptyTransportControl):
        async def query_interval(self, req):
            self.requests_attempted = 1
            await asyncio.sleep(1)
    out = run(controlled_real(TransferAcquisitionConfig(allow_live_query=True, total_timeout_seconds=.01), Slow).plan(request()))
    assert out["error"]["code"] == "ACQUISITION_TIMEOUT"
    assert out["supplier_call"]["external_calls_attempted"] == 1


def test_local_topology_loader_requires_source_and_positive_cross_station(tmp_path):
    t = pilot_topology(simulated=True)
    from dataclasses import asdict
    data = {"source": "SYNTHETIC TEST TOPOLOGY", "is_simulated": True,
        "network": {"cities": t.network.cities, "edges": t.network.edges, "start_date": "2026-10-01",
                    "end_date": "2026-11-01", "complete": True, "version": "TEST"},
        "stations": [asdict(s) for s in t.stations], "transfers": []}
    path = tmp_path / "topology.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert CandidateTopology.from_file(path).is_simulated
    invalid = deepcopy(data)
    invalid["transfers"] = [{"from_station_id": "juhe:WHN", "to_station_id": "juhe:HKN", "minimum_minutes": 0, "source": "TEST"}]
    path.write_text(json.dumps(invalid), encoding="utf-8")
    with pytest.raises(ValueError):
        CandidateTopology.from_file(path)


@pytest.mark.parametrize("changes", [{"max_api_requests": 11}, {"max_api_requests": True}, {"max_candidates": -1},
                                   {"total_timeout_seconds": float("nan")}, {"max_queries": 0}])
def test_invalid_budget_and_resource_settings(changes):
    with pytest.raises(ValueError):
        TransferAcquisitionConfig(**changes)


def test_zero_call_cli_skill_and_human_output(monkeypatch, capsys):
    from routepilot.cli import main
    args = ["长沙", "北京", "2026-10-20", "--provider", "transfer-demo", "--max-api-requests", "0",
            "--budget", "500", "--max-transfers", "1", "--show-coverage", "--format", "json"]
    assert main(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["route_found"] and out["supplier_call"]["external_calls_attempted"] == 0
    text = render_text(out)
    assert "模拟数据，仅用于测试" in text and "自动候选：武汉、郑州" in text and "SYNTH-CW" in text
    assert "未自动追加中转查询" not in text
    spec = importlib.util.spec_from_file_location("transfer_skill", ROOT / ".codeartsdoer/skills/routepilot/scripts/plan_route.py")
    skill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(skill)
    payload = {"provider": "transfer-demo", "origin_city": "长沙", "destination_city": "北京", "departure_date": "2026-10-20",
               "max_transfers": 1, "budget": "500", "max_api_requests": 0}
    result = skill.handle_request(payload, root=ROOT)
    assert result["ok"] and result["supplier_call"]["external_calls_attempted"] == 0
    assert skill.handle_request({**payload, "max_api_requests": 11}, root=ROOT)["status"] == "invalid_request"
    assert skill.handle_request({**payload, "allow_live_query": True}, root=ROOT)["status"] == "invalid_request"
    preview = skill.handle_request({**payload, "provider": "juhe-auto"}, root=ROOT)
    assert preview["status"] == "data_incomplete" and not preview["pareto"]
    assert preview["supplier_call"]["external_calls_attempted"] == 0
