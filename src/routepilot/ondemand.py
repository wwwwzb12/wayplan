"""On-demand acquisition builds an immutable snapshot for the EXISTING planner.

No network transport is implemented. An authorized adapter must supply explicit
through-interval quotes, complete topology, cancellation and documented quotas.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from typing import Any, Callable, Protocol
from uuid import uuid4

from .models import CHINA_TZ, SearchRequest, Station, TrainService, TransferRule
from .ondemand_cache import OnDemandCache
from .planning import AlternativeLimits, RoutePlanner
from .provenance import Availability, RecordMetadata, TicketInfo, aware_instant
from .repository import DataSource, InMemoryRepository, Timetable
from .topology import NetworkTopology

KINDS = ("timetable", "fare", "inventory")


@dataclass(frozen=True)
class ProviderPolicy:
    requests_per_second: float
    max_concurrency: int
    authorization: str

    def __post_init__(self) -> None:
        import math
        if (isinstance(self.requests_per_second, bool)
                or not isinstance(self.requests_per_second, (int, float))
                or not math.isfinite(self.requests_per_second) or self.requests_per_second <= 0
                or type(self.max_concurrency) is not int or self.max_concurrency < 1
                or not self.authorization.strip()):
            raise ValueError("提供器必须声明有效频率、并发上限和授权依据（Mock须声明模拟）")


@dataclass(frozen=True)
class IntervalQuery:
    origin_city: str
    destination_city: str
    departure_date: date

    def __post_init__(self) -> None:
        if (not self.origin_city.strip() or not self.destination_city.strip()
                or type(self.departure_date) is not date):
            raise ValueError("按需查询必须提供城市和具体上车日期")

    @property
    def key(self) -> str:
        return json.dumps([self.origin_city, self.destination_city, self.departure_date.isoformat()], ensure_ascii=False)


@dataclass(frozen=True)
class DataBatch:
    source_id: str
    fetched_at: datetime
    valid_until: datetime
    complete: bool
    data: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        metadata = RecordMetadata(self.source_id, self.fetched_at, self.valid_until)
        if type(self.complete) is not bool:
            raise ValueError("批次必须明确声明覆盖是否完整")
        return {"source_id": metadata.source_id, "fetched_at": metadata.fetched_at.isoformat(),
                "valid_until": metadata.valid_until.isoformat(), "complete": self.complete, "data": self.data}


class OnDemandDataProvider(Protocol):
    source: DataSource
    cache_namespace: str
    policy: ProviderPolicy

    async def get_topology(self) -> DataBatch:
        """Supply dated topology, stations and explicit directed transfer rules.

        Topology edges mean purchasable through intervals, not just rail links.
        """
        ...

    async def query_trains(self, origin_city: str, destination_city: str,
                           departure_date: date, kind: str) -> DataBatch:
        """kind=timetable/fare/inventory. Return independent source observations.

        Honor cancellation, supplier quotas and a transport timeout. Never infer
        a through fare or availability by adding adjacent segment observations.
        Fare/inventory IDs must match timetable offer IDs, including seat class.
        """
        ...


@dataclass(frozen=True)
class AcquisitionConfig:
    timeout_seconds: float = 5
    total_timeout_seconds: float = 30
    concurrency: int = 4
    max_queries: int = 600  # component calls, not intervals; no silent truncation
    max_days: int = 8
    topology_ttl: int = 7 * 86400
    timetable_ttl: int = 86400
    fare_ttl: int = 6 * 3600
    inventory_ttl: int = 45
    empty_ttl: int = 15

    def __post_init__(self) -> None:
        import math
        for name, value in vars(self).items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} 必须为正有限数")
        for name in ("concurrency", "max_queries", "max_days", "topology_ttl", "timetable_ttl", "fare_ttl", "inventory_ttl", "empty_ttl"):
            if type(getattr(self, name)) is not int:
                raise ValueError(f"{name} 必须为整数")
        if self.inventory_ttl >= self.timetable_ttl:
            raise ValueError("余票缓存有效期必须短于时刻表")


def _topology(data: dict[str, Any]) -> tuple[NetworkTopology, tuple[Station, ...], tuple[TransferRule, ...]]:
    n = data["network"]
    if type(n["complete"]) is not bool:
        raise ValueError("拓扑完整性必须是布尔值")
    topology = NetworkTopology(tuple(n["cities"]), tuple(tuple(e) for e in n["edges"]),
                               date.fromisoformat(n["start_date"]), date.fromisoformat(n["end_date"]),
                               n["complete"], n["version"])
    stations = tuple(Station(**r) for r in data["stations"])
    rules = tuple(TransferRule(**r) for r in data["transfers"])
    Timetable(stations, (), rules, DataSource("topology validation", True, "validation only"))
    if set(topology.cities) != {s.city for s in stations}:
        raise ValueError("拓扑城市与车站城市不一致")
    return topology, stations, rules


def _validate(kind: str, data: dict[str, Any]) -> None:
    if kind == "topology":
        _topology(data)
        return
    rows = data["journeys" if kind == "timetable" else "offers"]
    if not isinstance(rows, list) or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("响应记录不是列表或编号重复")
    for r in rows:
        if not isinstance(r["id"], str) or not r["id"].strip():
            raise ValueError("记录编号为空")
        if kind == "timetable":
            for key in ("run_id", "train_code", "origin_station_id", "destination_station_id", "seat_class"):
                if not isinstance(r[key], str) or not r[key].strip():
                    raise ValueError(f"车次字段无效：{key}")
            if type(r["sequence"]) is not int or r["sequence"] < 0:
                raise ValueError("区间序号无效")
            departure = aware_instant(datetime.fromisoformat(r["departure"]))
            if aware_instant(datetime.fromisoformat(r["arrival"])) <= departure:
                raise ValueError("到达时间必须晚于发车时间；跨日必须填写真实日期")
        elif kind == "fare":
            fare = Decimal(r["fare"])
            exponent = fare.as_tuple().exponent
            if not fare.is_finite() or fare < 0 or not isinstance(exponent, int) or exponent < -2:
                raise ValueError("区间票价必须为非负有限金额且最多两位小数")
        else:
            Availability(r["availability"])


@dataclass
class Acquisition:
    timetable: Timetable
    issues: list[dict[str, Any]]
    observations: list[dict[str, Any]]
    queries: tuple[IntervalQuery, ...]
    checked_at: datetime
    stats: dict[str, int]
    transfer_ceiling: int


class OnDemandCollector:
    def __init__(self, provider: OnDemandDataProvider, cache: OnDemandCache,
                 config: AcquisitionConfig | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:
        if not provider.source.id or not provider.cache_namespace:
            raise ValueError("按需来源编号和缓存命名空间不能为空")
        self.provider, self.cache = provider, cache
        # Provenance category remains isolated even if a future adapter reuses
        # an identifier/namespace. Mock data must never become a real cache hit.
        self.namespace = ("simulated:" if provider.source.is_simulated else "real:") + provider.cache_namespace
        self.config = config or AcquisitionConfig()
        self.clock = clock or (lambda: datetime.now(CHINA_TZ))
        self.pending: dict[tuple[str, str], asyncio.Task[dict[str, Any]]] = {}
        self.stats = {"cache_hits": 0, "provider_calls": 0, "deduplicated": 0,
                      "inventory_available": 0, "inventory_unavailable": 0, "inventory_unknown": 0}
        self.semaphore = asyncio.Semaphore(min(self.config.concurrency, provider.policy.max_concurrency))

    async def fetch(self, kind: str, query: IntervalQuery | None = None) -> dict[str, Any]:
        if kind not in ("topology", *KINDS) or (kind == "topology") != (query is None):
            raise ValueError("查询类型或区间参数无效")
        key = query.key if query else "topology"
        identity = (kind, key)
        if identity in self.pending:
            self.stats["deduplicated"] += 1
            return await asyncio.shield(self.pending[identity])
        task = asyncio.create_task(self._fetch(kind, key, query))
        self.pending[identity] = task
        try:
            return await asyncio.shield(task)
        finally:
            if task.done():
                self.pending.pop(identity, None)

    async def _fetch(self, kind: str, key: str, query: IntervalQuery | None) -> dict[str, Any]:
        identity = json.dumps([self.provider.source.id, self.namespace, kind, key])
        token, waited = uuid4().hex, False
        try:
            async with asyncio.timeout(self.config.total_timeout_seconds):
                while not self.cache.acquire_flight(identity, token, self.config.total_timeout_seconds + 1):
                    waited = True
                    await asyncio.sleep(.01)
                if waited:
                    self.stats["deduplicated"] += 1
                # Re-check cache AFTER the shared lease: concurrent requests in
                # other collectors/processes may have just filled this entry.
                return await self._fetch_once(kind, key, query)
        finally:
            self.cache.release_flight(token)

    async def _fetch_once(self, kind: str, key: str, query: IntervalQuery | None) -> dict[str, Any]:
        source = self.provider.source.id
        assert source is not None
        try:
            cached = self.cache.get(source, self.namespace, key, kind)
        except (ValueError, TypeError):
            cached = None
        if cached:
            try:
                _validate(kind, cached["data"])
                ttl = getattr(self.config, f"{kind}_ttl")
                if kind != "topology" and not cached["data"]["journeys" if kind == "timetable" else "offers"]:
                    ttl = min(ttl, self.config.empty_ttl)
                cached["valid_until"] = min(datetime.fromisoformat(cached["valid_until"]),
                                             datetime.fromisoformat(cached["fetched_at"]) + timedelta(seconds=ttl)).isoformat()
                if (type(cached["complete"]) is bool and cached["source_id"] == source and datetime.fromisoformat(cached["fetched_at"])
                        <= aware_instant(self.clock()) < datetime.fromisoformat(cached["valid_until"])):
                    self.stats["cache_hits"] += 1
                    return cached
            except (ValueError, TypeError, KeyError):
                pass  # invalid cache is never a fallback; fetch anew
        async with self.semaphore:
            token = uuid4().hex
            try:
                async with asyncio.timeout(self.config.total_timeout_seconds):
                    while delay := self.cache.acquire(source, token, 1 / self.provider.policy.requests_per_second,
                                                      self.provider.policy.max_concurrency,
                                                      self.config.timeout_seconds + 1):
                        await asyncio.sleep(delay)
                    self.stats["provider_calls"] += 1
                    async with asyncio.timeout(self.config.timeout_seconds):
                        batch = await (self.provider.get_topology() if query is None else
                                       self.provider.query_trains(query.origin_city, query.destination_city,
                                                                  query.departure_date, kind))
            finally:
                self.cache.release(token)
        output = batch.to_dict()
        if batch.source_id != source or not RecordMetadata(source, batch.fetched_at, batch.valid_until).is_fresh(self.clock()):
            raise ValueError("来源不匹配、数据过期或获取时间在未来")
        _validate(kind, output["data"])
        ttl = getattr(self.config, f"{kind}_ttl")
        if kind != "topology" and not output["data"]["journeys" if kind == "timetable" else "offers"]:
            ttl = min(ttl, self.config.empty_ttl)
        # Re-reading a cached batch NEVER extends its observation time / expiry.
        output["valid_until"] = min(aware_instant(batch.valid_until),
                                     aware_instant(batch.fetched_at) + timedelta(seconds=ttl)).isoformat()
        if output["complete"]:
            self.cache.put(source, self.namespace, key, kind, output)
        return output

    async def collect(self, request: SearchRequest, limits: AlternativeLimits) -> Acquisition:
        started = asyncio.get_running_loop().time()
        issues: list[dict[str, Any]] = []
        observations: list[dict[str, Any]] = []
        ceiling = max(request.max_transfers, limits.max_transfers)
        queries: tuple[IntervalQuery, ...] = ()
        stations: tuple[Station, ...] = ()
        rules: tuple[TransferRule, ...] = ()
        services: list[TrainService] = []

        def issue(code: str, message: str, **extra: Any) -> None:
            issues.append({"code": code, "message": message, **extra})

        def observe(kind: str, batch: dict[str, Any], key: str) -> None:
            observations.append({"kind": kind, "query": key, **{k: batch[k] for k in
                                 ("source_id", "fetched_at", "valid_until", "complete")}})
            if not batch["complete"]:
                issue("PARTIAL_RESPONSE", "来源声明区间数据未完整覆盖", query=key, kind=kind)

        try:
            topo = await self.fetch("topology")
            observe("topology", topo, "topology")
            network, stations, rules = _topology(topo["data"])
            start, end = request.departure_window
            end += timedelta(minutes=request.max_journey_minutes)
            days = (end.date() - start.date()).days + 1
            if (not network.complete or request.origin_city not in network.cities
                    or request.destination_city not in network.cities
                    or not network.start_date <= start.date() <= end.date() <= network.end_date):
                issue("TOPOLOGY_INCOMPLETE", "拓扑覆盖、城市或日期范围不足；不代表现实无车")
            intervals = network.candidate_intervals(request.origin_city, request.destination_city, ceiling)
            if days > self.config.max_days or len(intervals) * days * len(KINDS) > self.config.max_queries:
                issue("QUERY_LIMIT", "所需日期或请求数量超过配置上限；未截取后冒充完整搜索",
                      required_days=days, required_component_calls=len(intervals)*days*len(KINDS))
            else:
                queries = tuple(IntervalQuery(a, b, start.date() + timedelta(days=i))
                                for a, b in intervals for i in range(days))
                async def obtain(query: IntervalQuery) -> None:
                    results = await asyncio.gather(*(self.fetch(kind, query) for kind in KINDS), return_exceptions=True)
                    if any(isinstance(r, BaseException) for r in results):
                        for kind, result in zip(KINDS, results):
                            if isinstance(result, BaseException):
                                issue("QUERY_TIMEOUT" if isinstance(result, TimeoutError) else "QUERY_FAILED",
                                      f"{type(result).__name__}: {result}", query=query.key, kind=kind)
                        return
                    schedule, prices, inventory = results
                    assert isinstance(schedule, dict) and isinstance(prices, dict) and isinstance(inventory, dict)
                    for kind, batch in zip(KINDS, (schedule, prices, inventory)):
                        observe(kind, batch, query.key)
                    fares = {r["id"]: r["fare"] for r in prices["data"]["offers"]}
                    seats = {r["id"]: r["availability"] for r in inventory["data"]["offers"]}
                    for state in seats.values():
                        self.stats[f"inventory_{state.lower()}"] += 1
                    journeys = schedule["data"]["journeys"]
                    ids = {r["id"] for r in journeys}
                    if set(fares) != ids or set(seats) != ids:
                        issue("INCONSISTENT_QUOTES", "时刻、区间报价和余票记录不完整或版本不一致", query=query.key)
                        self.cache.invalidate(self.provider.source.id or "", self.namespace, query.key)
                    lookup = {s.id: s for s in stations}
                    for row in journeys:
                        try:
                            dep = aware_instant(datetime.fromisoformat(row["departure"]))
                            if (dep.date() != query.departure_date
                                    or lookup[row["origin_station_id"]].city != query.origin_city
                                    or lookup[row["destination_station_id"]].city != query.destination_city):
                                raise ValueError("返回车次的区间或上车日期与查询不符")
                            if row["id"] not in fares or row["id"] not in seats:
                                continue
                            availability = Availability(seats[row["id"]])
                            if availability is Availability.UNKNOWN:
                                issue("INVENTORY_UNKNOWN", "余票未知，不能按有票处理", offer_id=row["id"])
                            if availability is not Availability.AVAILABLE:
                                continue
                            batches = (topo, schedule, prices, inventory)
                            fetched = max(datetime.fromisoformat(b["fetched_at"]) for b in batches)
                            expires = min(datetime.fromisoformat(b["valid_until"]) for b in batches)
                            now = aware_instant(self.clock())
                            if not fetched <= now < expires:
                                issue("DATA_EXPIRED", "获取过程中数据已过期，未加入搜索快照", offer_id=row["id"])
                                continue
                            info = TicketInfo(row["id"], row["seat_class"], availability,
                                              RecordMetadata(inventory["source_id"], fetched, expires), expires, now)
                            services.append(TrainService(row["id"], row["run_id"], row["train_code"], row["sequence"],
                                                         row["origin_station_id"], row["destination_station_id"], dep,
                                                         aware_instant(datetime.fromisoformat(row["arrival"])),
                                                         Decimal(fares[row["id"]]), info))
                        except (KeyError, ValueError, TypeError) as error:
                            issue("INVALID_INTERVAL", str(error), query=query.key)
                            self.cache.invalidate(self.provider.source.id or "", self.namespace, query.key)

                try:
                    remaining = max(0, self.config.total_timeout_seconds - (asyncio.get_running_loop().time() - started))
                    async with asyncio.timeout(remaining):
                        await asyncio.gather(*(obtain(q) for q in queries))
                except TimeoutError:
                    issue("ACQUISITION_TIMEOUT", "按需查询总时限已到，覆盖不完整")
        except Exception as error:
            issue("TOPOLOGY_FAILED", f"{type(error).__name__}: {error}")
        finally:
            # A cancelled waiter must not leave shielded provider calls running.
            tasks = list(self.pending.values())
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self.pending.clear()
        now = aware_instant(self.clock())
        for observation in observations:
            if not datetime.fromisoformat(observation["fetched_at"]) <= now < datetime.fromisoformat(observation["valid_until"]):
                issue("DATA_EXPIRED", "数据在本次获取完成前过期", query=observation["query"])
        services = [s for s in services if s.ticket_info and s.ticket_info.metadata.is_fresh(now)]
        # Re-check at snapshot time; engine never receives expired availability.
        from dataclasses import replace
        services = [replace(s, ticket_info=replace(s.ticket_info, checked_at=now)) for s in services if s.ticket_info]
        if len({s.id for s in services}) != len(services):
            issue("DUPLICATE_INTERVAL", "多个查询返回冲突区间编号，拒绝生成快照")
            services = []
        snapshot = Timetable(stations, (), rules, self.provider.source, tuple(services),
                             ("按需数据仅覆盖所声明拓扑、日期和有限中转范围；无实时订票保证",))
        return Acquisition(snapshot, issues, observations, queries, now, dict(self.stats), ceiling)


async def plan_on_demand(provider: OnDemandDataProvider, cache_path: str | Path, request: SearchRequest,
                         limits: AlternativeLimits | None = None, config: AcquisitionConfig | None = None,
                         clock: Callable[[], datetime] | None = None) -> dict[str, Any]:
    limits = limits or AlternativeLimits()
    try:
        acquisition = await OnDemandCollector(provider, OnDemandCache(cache_path), config, clock).collect(request, limits)
    except (OSError, sqlite3.Error, ValueError) as error:
        acquisition = Acquisition(Timetable((), (), (), provider.source),
                                  [{"code": "CACHE_ERROR", "message": str(error)}], [], (),
                                  aware_instant(clock() if clock else datetime.now(CHINA_TZ)), {},
                                  max(request.max_transfers, limits.max_transfers))
    return plan_acquisition(acquisition, request, limits, cache_path=cache_path,
                            authorization=provider.policy.authorization)


def plan_acquisition(acquisition: Acquisition, request: SearchRequest, limits: AlternativeLimits,
                     *, cache_path: str | Path, authorization: str, provider_mode: str = "ondemand") -> dict[str, Any]:
    """Reuse the same snapshot planner/JSON contract for independently acquired data."""
    from .cli import plan_to_dict

    plan = RoutePlanner(InMemoryRepository(acquisition.timetable), limits).plan(request)
    output = plan_to_dict(plan)
    output.update({"schema_version": 1, "ok": plan.original.status.value == "found" and not acquisition.issues,
                   "engine_status": plan.original.status.value, "route_found": bool(plan.original.pareto),
                   "error": None, "reason_codes": sorted({i["code"] for i in acquisition.issues})})
    output["acquisition"] = {"status": "DATA_INCOMPLETE" if acquisition.issues else "COMPLETE_WITHIN_SCOPE",
                             "issues": acquisition.issues, "stats": acquisition.stats,
                             "candidate_intervals": sorted({(q.origin_city, q.destination_city) for q in acquisition.queries}),
                             "dated_queries": len(acquisition.queries), "max_transfers_covered": acquisition.transfer_ceiling,
                             "authorization": authorization,
                             "optimality_scope": "仅相对于本次已获取、有效且明确有票的数据；不是全国全网最优"}
    output["data_freshness"] = {"state": "INCOMPLETE" if acquisition.issues else "FRESH",
                                "is_simulated": acquisition.timetable.source.is_simulated,
                                "checked_at": acquisition.checked_at.isoformat(),
                                "observations": acquisition.observations,
                                "message": "各类型独立有效期；未知/失效余票不作为有票，未使用失效缓存兜底"}
    if acquisition.issues:
        output["status"] = "data_incomplete"
        prefix = "原始条件下，当前有效记录中未找到可行路线。" if not output["route_found"] else "已找到当前有效记录中的候选路线。"
        output["message"] = prefix + "DATA_INCOMPLETE：按需数据获取失败、覆盖不足、余票未知或过期；不能据此断言现实无车或确认无可购车票。候选仅供当前有效数据范围内参考。"
        output["alternatives"]["optimality_scope"] = "数据覆盖不完整，无法证明最小放宽；仅比较本次有效快照内候选"
    elif output["status"] != "found":
        output["message"] = "原始条件下，当前获取的数据范围内未找到可行路线；不代表现实不存在路线或确认无可购车票。"
    if acquisition.timetable.source.is_simulated:
        output["notices"].insert(0, ("全部为 MockOnDemandProvider 模拟数据；时刻、票价、余票均非12306真实信息"
                                    if provider_mode == "ondemand" else
                                    "全部为合成测试数据；时刻、票价、余票均非12306真实信息"))
    for direction in ("budget", "transfers"):
        entry = output["alternatives"][direction]
        if entry is not None:
            entry["data_freshness"] = output["data_freshness"]
            entry["data_status"] = output["acquisition"]["status"]
            if entry["query"] is not None:
                entry["query"].update({"provider": provider_mode, "cache_path": str(cache_path),
                                       "alternative_budget_ceiling": str(limits.budget_ceiling),
                                       "alternative_max_transfers": max(request.max_transfers, limits.max_transfers)})
            if acquisition.issues:
                entry["optimality_scope"] = "数据不完整，仅为已获取有效数据中的放宽候选，不能证明最小放宽"
                if entry["status"] == "found":
                    entry["message"] = "数据不完整：该方向找到基于有效记录的替代候选，不满足原始约束，尚不能证明最小放宽"
                if entry["status"] == "no_route":
                    entry["status"] = "data_incomplete"
                    entry["message"] = "该方向数据覆盖不完整，尚不能确认是否存在替代路线"
    return output
