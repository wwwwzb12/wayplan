"""Budgeted multi-interval acquisition -> existing immutable snapshot planner.

No persistent cache, no retries, no invented offers and no path-search rewrite.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time
import math
from typing import Any, Callable

from .models import CHINA_TZ, SearchRequest, TrainService
from .ondemand import Acquisition, IntervalQuery, plan_acquisition
from .planning import AlternativeLimits, extended_request
from .provenance import Availability, RecordMetadata, TicketInfo, aware_instant
from .real_data.contracts import DataNature, StandardOffer
from .real_data.single_interval import IntervalObservation, RailQueryError, SingleIntervalDataProvider
from .repository import DataSource, Timetable
from .transfer_candidates import CandidateTopology, discover, pilot_topology


@dataclass(frozen=True)
class TransferAcquisitionConfig:
    max_api_requests: int = 1
    max_candidates: int = 4
    max_days: int = 8
    max_queries: int = 300
    total_timeout_seconds: float = 60
    allow_live_query: bool = False

    def __post_init__(self) -> None:
        for name, upper in (("max_api_requests", 10), ("max_candidates", 20), ("max_days", 8), ("max_queries", 300)):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= upper or (name in ("max_days", "max_queries") and value == 0):
                raise ValueError(f"{name}必须为有效范围内的整数，上限{upper}")
        if (type(self.allow_live_query) is not bool or isinstance(self.total_timeout_seconds, bool)
                or not isinstance(self.total_timeout_seconds, (int, float))
                or not math.isfinite(self.total_timeout_seconds) or not 0 < self.total_timeout_seconds <= 300):
            raise ValueError("必须明确本次调用确认并配置正有限获取超时（最高300秒）")


class BudgetedTransferPlanner:
    def __init__(self, topology: CandidateTopology, factory: Callable[[], SingleIntervalDataProvider],
                 source: DataSource, *, mode: str, config: TransferAcquisitionConfig | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:
        self.topology, self.factory, self.source, self.mode = topology, factory, source, mode
        self.config = config or TransferAcquisitionConfig()
        self.clock = clock or (lambda: datetime.now(CHINA_TZ))
        if not source.id or source.is_simulated != topology.is_simulated:
            raise ValueError("真实模式禁止使用合成拓扑或混入合成来源；离线模式必须明确模拟")

    async def plan(self, request: SearchRequest, limits: AlternativeLimits | None = None) -> dict[str, Any]:
        limits = limits or AlternativeLimits()
        ceiling = max(request.max_transfers, limits.max_transfers)
        c = self.config
        candidates = discover(self.topology, request, ceiling, max_candidates=c.max_candidates,
                              max_days=c.max_days, max_queries=c.max_queries)
        issues: list[dict[str, str]] = []
        def issue(code: str, message: str) -> None:
            if not any(row["code"] == code for row in issues):
                issues.append({"code": code, "message": message})
        if not self.topology.network.complete:
            issue("TOPOLOGY_INCOMPLETE", "静态候选通道不完整，不证明当日有车或已覆盖全国中转")
        if not self.source.is_simulated:
            issue("CITY_STATION_COVERAGE_UNCONFIRMED", "供应商站名查询不保证覆盖全市所有站对")
        if candidates.omitted_candidates:
            issue("CANDIDATE_LIMIT", "候选数量上限截取了候选；未查询部分不可视为无车")
        if candidates.limited:
            issue("QUERY_PLAN_LIMIT", "日期或查询计划超出有限范围；已保留覆盖不足状态")
        window_start, window_end = request.departure_window
        from datetime import timedelta
        horizon = window_end + timedelta(minutes=request.max_journey_minutes)
        if (not self.topology.network.start_date <= window_start.date() <= horizon.date() <= self.topology.network.end_date
                or not {request.origin_city, request.destination_city} <= set(self.topology.network.cities)):
            issue("TOPOLOGY_INCOMPLETE", "请求城市或行程日期超出拓扑声明范围")
        trace: list[dict[str, Any]] = []
        observations: list[dict[str, Any]] = []
        received: list[IntervalObservation] = []
        http_attempts, reservations = 0, 0
        started = asyncio.get_running_loop().time()
        stop_reason: str | None = None
        expected_nature = DataNature.SYNTHETIC if self.source.is_simulated else DataNature.REAL_OBSERVED
        seen: set[IntervalQuery] = set()
        for query in candidates.queries:
            if query in seen:
                continue
            seen.add(query)
            record: dict[str, Any] = {"origin_city": query.origin_city, "destination_city": query.destination_city,
                "departure_date": query.departure_date.isoformat(), "status": "NOT_QUERIED", "external_calls_attempted": 0}
            trace.append(record)
            if stop_reason:
                record.update(status="NOT_QUERIED_ABORTED", reason=stop_reason)
                continue
            remaining = c.total_timeout_seconds - (asyncio.get_running_loop().time() - started)
            if remaining <= 0:
                record.update(status="NOT_QUERIED_TIMEOUT", reason="ACQUISITION_TIMEOUT")
                continue
            if not self.source.is_simulated:
                if not c.allow_live_query:
                    record.update(status="NOT_QUERIED_CONFIRMATION", reason="LIVE_CONFIRMATION_REQUIRED")
                    continue
                if reservations >= c.max_api_requests:
                    record.update(status="NOT_QUERIED_BUDGET", reason="HTTP_BUDGET_EXHAUSTED")
                    continue
                reservations += 1  # shared reservation BEFORE invoking a fresh one-call provider
            provider = None
            try:
                provider = self.factory()
                if provider.source.id != self.source.id or provider.source.is_simulated != self.source.is_simulated:
                    raise _InvalidObservation
                # Collect a full dated interval: original first-departure window
                # and budget are applied by the engine, not to connecting trains.
                query_request = extended_request(request, origin_city=query.origin_city,
                    destination_city=query.destination_city, departure_date=query.departure_date,
                    budget=None, earliest_departure=time.min, latest_departure=time.max)
                async with asyncio.timeout(remaining):
                    observation = await provider.query_interval(query_request)
                self._validate(observation, query, expected_nature)
                batch = observation.batch
                issue_codes = {i["code"] for i in observation.issues}
                empty_success = not batch.offers and (issue_codes == {"EMPTY_RESULT"}
                    or (batch.identity.complete and not issue_codes))
                record.update(status=("EMPTY_RESULT" if empty_success else
                                      "PARTIAL_RESPONSE" if not batch.identity.complete or observation.issues else
                                      "SUCCESS_WITH_DATA" if batch.offers else "EMPTY_RESULT"),
                              offers=len(batch.offers), source_id=batch.identity.supplier_id,
                              fetched_at=batch.inventory.fetched_at.isoformat())
                received.append(observation)
                for item in observation.issues:
                    # Supplier parser exposes bounded safe issue messages, never raw errors.
                    if item["code"] != "EMPTY_RESULT":
                        issue(item["code"], item["message"])
                if not batch.identity.complete and not empty_success:
                    issue("PARTIAL_RESPONSE", "存在缺失或未知字段；只使用有效报价")
                if observation.is_replay:
                    issue("OFFLINE_REPLAY", "历史响应回放不能证明当前日期车次或余票")
                observations.append({"kind": "interval", "query": query.key, "source_id": batch.identity.supplier_id,
                    "data_nature": batch.identity.nature.value, "response_id": batch.identity.response_id,
                    "fetched_at": batch.inventory.fetched_at.isoformat(),
                    "valid_until": min(s.valid_until for s in (batch.timetable, batch.fare, batch.inventory)).isoformat(),
                    "complete": batch.identity.complete})
            except RailQueryError as error:
                record.update(status="FAILED", reason=error.code, message=str(error), provider_error_code=error.provider_code)
                issue(error.code, str(error))
                if error.code in {"QUOTA_EXCEEDED", "SUPPLIER_RATE_LIMITED", "SUPPLIER_AUTH_ERROR", "MISSING_CREDENTIAL",
                                  "SECRET_IN_DATA", "LIVE_CONFIRMATION_REQUIRED", "DATE_OUT_OF_RANGE", "HTTP_ERROR", "SUPPLIER_TIMEOUT"}:
                    stop_reason = error.code
            except TimeoutError:
                record.update(status="FAILED", reason="ACQUISITION_TIMEOUT")
                issue("ACQUISITION_TIMEOUT", "获取超时；未重试，未使用过期记录")
                stop_reason = "ACQUISITION_TIMEOUT"
            except Exception:
                record.update(status="FAILED", reason="INVALID_RESPONSE")
                issue("INVALID_RESPONSE", "来源、区间、日期、车站或数据结构校验失败；未输出原始异常")
                stop_reason = "INVALID_RESPONSE"
            finally:
                attempts = provider.requests_attempted if provider is not None else 0
                record["external_calls_attempted"] = attempts
                http_attempts += attempts
        missing = [r for r in trace if r["status"].startswith("NOT_QUERIED")]
        if missing:
            issue("UNQUERIED_INTERVALS", "仍有未查询区间/日期，不能把它们视为无车或确认最优")
        now = aware_instant(self.clock())
        stations = {s.id: s for s in self.topology.stations}
        services: dict[str, TrainService] = {}
        offer_facts: dict[str, StandardOffer] = {}
        conflicting: set[str] = set()
        inventory_counts: Counter[str] = Counter()
        for observation in received:
            batch = observation.batch
            stamps = (batch.timetable, batch.fare, batch.inventory)
            expiry = min(aware_instant(s.valid_until) for s in stamps)
            fetched = max(aware_instant(s.fetched_at) for s in stamps)
            if not fetched <= now < expiry:
                issue("DATA_EXPIRED", "部分记录在快照完成时过期；已排除，不刷新或重试")
                continue
            for offer in batch.offers:
                inventory_counts[offer.availability.value] += 1
                if offer.availability is Availability.UNKNOWN:
                    issue("INVENTORY_UNKNOWN", "存在未知余票，不按有票处理")
                if offer.fare is None:
                    issue("MISSING_PRICE", "缺失区间票价，不以零价补齐")
                if offer.offer_id in conflicting:
                    continue
                if offer.offer_id in offer_facts and offer_facts[offer.offer_id] != offer:
                    issue("DUPLICATE_CONFLICT", "不同查询返回冲突报价编号，已排除冲突记录")
                    conflicting.add(offer.offer_id)
                    services.pop(offer.offer_id, None)
                    continue
                offer_facts[offer.offer_id] = offer
                if offer.fare is None or offer.availability is not Availability.AVAILABLE:
                    continue
                # Juhe does not expose a global operating run. Conservatively
                # disallow buying adjacent same-code intervals as a transfer.
                # A through ride requires its own explicitly returned OD quote.
                run = f"{self.source.id}:{offer.train_code}:" + (
                    offer.operating_date.isoformat() if offer.operating_date else "UNKNOWN-OPERATING-DATE")
                info = TicketInfo(offer.offer_id, offer.seat_class, offer.availability,
                                  RecordMetadata(self.source.id or "", fetched, expiry), expiry, now)
                services[offer.offer_id] = TrainService(offer.offer_id, run, offer.train_code, 0,
                    offer.origin.id, offer.destination.id, offer.departure, offer.arrival, offer.fare, info)
        unknown_runs = [o for o in offer_facts.values() if o.operating_date is None]
        if unknown_runs:
            issue("RUN_IDENTITY_UNKNOWN", "供应商未提供全局运行日/别名；同编号区间保守不拼接，不能推算通票或认证完整运行身份")
        rules = {(r.from_station_id, r.to_station_id) for r in self.topology.transfers}
        arrivals: dict[str, datetime] = {}
        departures: dict[str, datetime] = {}
        for service in services.values():
            a, b = service.destination_station_id, service.origin_station_id
            arrivals[a] = min(arrivals.get(a, service.arrival), service.arrival)
            departures[b] = max(departures.get(b, service.departure), service.departure)
        for a, arrival in arrivals.items():
            for b, departure in departures.items():
                if (a != b and stations[a].city == stations[b].city and arrival <= departure
                        and (a, b) not in rules):
                    issue("CROSS_STATION_RULE_MISSING", "同城不同站缺少明确换乘时间；不允许零分钟跨站")
        snapshot = Timetable(tuple(stations.values()), (), self.topology.transfers, self.source, tuple(services.values()), (
            "静态候选只是查询线索；当日路线仅使用已获取、有效且明确有票的区间。",
            "未查询、查询失败、成功空结果分别记录；无全国覆盖或实时购票保证。"))
        stats = {"external_calls_attempted": http_attempts, "logical_queries": len(received),
                 "unqueried": len(missing), "failed_queries": sum(r["status"] == "FAILED" for r in trace)}
        output = plan_acquisition(Acquisition(snapshot, issues, observations, candidates.queries, now, stats, ceiling),
            request, limits, cache_path="", authorization="用户本次明确查询预算；缓存和公开再展示许可未确认",
            provider_mode=self.mode)
        found = output["route_found"]
        output["request"]["provider"] = self.mode
        incomplete = bool(issues)
        output["coverage_state"] = ("PARTIAL_ROUTES_FOUND" if found and incomplete else "INSUFFICIENT_DATA" if incomplete
                                    else "ROUTES_FOUND_WITHIN_SCOPE" if found else "NO_MATCH_WITHIN_QUERIED_SCOPE")
        output["query_plan"] = {"topology_source": self.topology.source,
            "topology_is_simulated": self.topology.is_simulated, "candidates": [
                {"city": city, "rank": index + 1, "stations": [s.name for s in self.topology.stations if s.city == city]}
                for index, city in enumerate(candidates.cities)],
            "omitted_candidates": candidates.omitted_candidates, "required_days": candidates.required_days,
            "planned_intervals": len(candidates.queries), "queries": trace, "persistent_cache": False,
            "ranking": "最少拓扑跳数、配置枢纽顺序、连接度、城市名；不代表实际车次优劣"}
        output["supplier_call"] = {"status": "partial" if incomplete and received else "success" if received else "not_sent" if not http_attempts else "failed",
            "provider": self.mode, "external_calls_attempted": http_attempts, "max_external_requests": c.max_api_requests,
            "provider_error_code": next((r["provider_error_code"] for r in trace
                if r.get("provider_error_code") is not None), None),
            "automatic_retries": 0, "persistent_cache": False, "remaining_account_quota": None,
            "logical_intervals_received": len(received), "budget_reservations": reservations,
            "auto_transfer_plan": True}
        output["real_data"] = {"data_nature": expected_nature.value if received else "UNKNOWN",
            "mock_fallback": False, "is_replay": any(o.is_replay for o in received), "persistent_cache": False}
        output["acquisition"]["max_transfers_planned"] = ceiling
        output["acquisition"]["max_transfers_covered"] = None if incomplete else ceiling
        output["data_freshness"]["message"] = "按各响应短有效期在快照结束时复核；不刷新缓存或过期余票"
        for direction in ("budget", "transfers"):
            entry = output["alternatives"][direction]
            if entry and entry["query"]:
                entry["query"].pop("cache_path", None)
                entry["query"].update(provider=self.mode, max_api_requests=c.max_api_requests,
                                      allow_live_query=False)
        if not received and not self.source.is_simulated and not c.allow_live_query and c.max_api_requests:
            output["error"] = {"code": "LIVE_CONFIRMATION_REQUIRED",
                "message": f"尚未确认本次最多{c.max_api_requests}次真实请求；不读取Key或联网，不能将一次许可扩大为多次"}
        elif not received:
            failed = next((r for r in trace if r["status"] == "FAILED"), None)
            if failed:
                output["error"] = {"code": failed["reason"], "message": failed.get("message", "区间获取失败，未补齐数据"),
                                   "provider_error_code": failed.get("provider_error_code")}
        return output

    def _validate(self, observation: IntervalObservation, query: IntervalQuery, nature: DataNature) -> None:
        batch = observation.batch
        if (batch.query != query or batch.identity.supplier_id != self.source.id or batch.identity.nature is not nature):
            raise _InvalidObservation
        lookup = {s.id: s for s in self.topology.stations}
        for offer in batch.offers:
            if (lookup.get(offer.origin.id) != offer.origin or lookup.get(offer.destination.id) != offer.destination
                    or offer.origin.city != query.origin_city or offer.destination.city != query.destination_city
                    or aware_instant(offer.departure).date() != query.departure_date):
                raise _InvalidObservation


class _InvalidObservation(ValueError):
    pass


def make_transfer_planner(mode: str, *, config: TransferAcquisitionConfig | None = None,
                          topology_file: str | None = None, clock=None) -> BudgetedTransferPlanner:
    config = config or TransferAcquisitionConfig()
    simulated = mode == "transfer-demo"
    if mode not in ("transfer-demo", "juhe-auto"):
        raise ValueError("自动中转模式只能为transfer-demo或juhe-auto")
    topology = CandidateTopology.from_file(topology_file) if topology_file else pilot_topology(simulated=simulated)
    if simulated:
        from .transfer_demo import DEMO_SOURCE, TransferDemoProvider
        return BudgetedTransferPlanner(topology, lambda: TransferDemoProvider(topology, clock), DEMO_SOURCE,
            mode=mode, config=config, clock=clock)
    from .real_data.juhe import DOCUMENTATION, SOURCE_ID, JuheRailProvider
    from .real_data.juhe_stations import JuheStationCatalog
    if any(not s.id.startswith("juhe:") for s in topology.stations):
        raise ValueError("juhe-auto真实拓扑车站ID必须为juhe:供应商站码；未发送请求")
    catalog = JuheStationCatalog((s.id.removeprefix("juhe:"), s.name, s.city) for s in topology.stations)
    source = DataSource("聚合数据ID817自动中转（仅已取数据）", False, "用户限定预算的顺序查询，无Mock补齐", SOURCE_ID, DOCUMENTATION)
    return BudgetedTransferPlanner(topology, lambda: JuheRailProvider(allow_live_query=config.allow_live_query,
        max_api_requests=1, catalog=catalog, clock=clock), source, mode=mode, config=config, clock=clock)
