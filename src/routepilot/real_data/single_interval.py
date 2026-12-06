"""Supplier-independent ONE-interval port and orchestration; no search algorithm."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable, Protocol

from ..cli import plan_to_dict, request_to_dict
from ..models import CHINA_TZ, SearchRequest, Station, TrainService
from ..planning import AlternativeLimits, RoutePlanner
from ..provenance import Availability, RecordMetadata, TicketInfo, aware_instant
from ..repository import DataSource, InMemoryRepository, Timetable
from .contracts import DataNature, StandardIntervalBatch

ERROR_MESSAGES = {
    "CONFIG_ERROR": "请求超时或本地有效期配置无效；未发送请求",
    "LIVE_CONFIRMATION_REQUIRED": "尚未确认本次真实调用；需显式允许最多1次外部请求，不会读取Key或联网",
    "MISSING_CREDENTIAL": "供应商所需凭据环境变量未设置或无效，请检查接入说明",
    "DATE_OUT_OF_RANGE": "查询日期不在含今天的15天窗口内；未发送请求，请明确选择有效日期",
    "STATION_MAPPING_MISSING": "本地站名/编码/城市映射缺失或不一致；不会猜测城市或查询其他站补齐",
    "INVALID_RESPONSE": "供应商响应结构或关键字段无效",
    "SUPPLIER_TIMEOUT": "供应商请求超时；未自动重试，可能已消耗额度",
    "HTTP_ERROR": "供应商HTTP请求失败；未重试或跟随重定向",
    "QUOTA_EXCEEDED": "供应商调用次数/测试额度限制；请检查聚合控制台，不会自动重试",
    "SUPPLIER_RATE_LIMITED": "供应商请求频率受限；不会自动重试",
    "SUPPLIER_AUTH_ERROR": "供应商Key无效、无权限、过期或被禁用",
    "SUPPLIER_QUERY_FAILED": "供应商业务查询失败；请结合返回的供应商错误码核查控制台",
    "SUPPLIER_ERROR": "供应商处理失败；未输出原始异常、请求正文或密钥",
    "CALL_LIMIT": "本次最多允许1次外部请求；拒绝追加区间或重试",
    "SECRET_IN_DATA": "供应商响应含凭据，已阻止输出和持久化",
}


class RailQueryError(Exception):
    def __init__(self, code: str, provider_code: int | None = None) -> None:
        self.code = code if code in ERROR_MESSAGES else "SUPPLIER_ERROR"
        self.provider_code = provider_code
        super().__init__(ERROR_MESSAGES[self.code])


@dataclass(frozen=True)
class IntervalObservation:
    batch: StandardIntervalBatch
    quotes: tuple[dict[str, Any], ...]
    issues: tuple[dict[str, str], ...]
    is_replay: bool = False
    stations: tuple[Station, ...] = ()


class SingleIntervalDataProvider(Protocol):
    provider_id: str
    source: DataSource
    requests_attempted: int

    async def query_interval(self, request: SearchRequest) -> IntervalObservation: ...


class SingleIntervalPlanningService:
    """Future ApiHz etc. implement this port without changing the core planner.

    No cache writes and no fan-out. Provider must enforce opt-in and budget
    before transmitting. Each plan call needs a new provider from the factory.
    """
    def __init__(self, factory: Callable[[], SingleIntervalDataProvider],
                 clock: Callable[[], datetime] | None = None, *, provider_id: str = "unknown") -> None:
        self.factory = factory
        self.provider_id = provider_id
        self.clock = clock or (lambda: datetime.now(CHINA_TZ))

    async def plan(self, request: SearchRequest, limits: AlternativeLimits | None = None) -> dict[str, Any]:
        provider = None
        try:
            provider = self.factory()
            observation = await provider.query_interval(request)
            batch = observation.batch
            now = aware_instant(self.clock())
            source = provider.source
            if (batch.identity.supplier_id != source.id or batch.identity.nature is DataNature.UNKNOWN
                    or source.is_simulated != (batch.identity.nature is DataNature.SYNTHETIC)):
                raise RailQueryError("INVALID_RESPONSE")
            expiry = min(aware_instant(s.valid_until) for s in (batch.timetable, batch.fare, batch.inventory))
            if not all(aware_instant(s.fetched_at) <= now < expiry for s in (batch.timetable, batch.fare, batch.inventory)):
                raise RailQueryError("INVALID_RESPONSE")
            stations = {s.id: s for s in observation.stations}
            stations.update({s.id: s for offer in batch.offers for s in (offer.origin, offer.destination)})
            services = []
            for offer in batch.offers:
                if offer.fare is not None and offer.availability is Availability.AVAILABLE:
                    info = TicketInfo(offer.offer_id, offer.seat_class, offer.availability,
                        RecordMetadata(batch.identity.supplier_id, batch.inventory.fetched_at, expiry), expiry, now)
                    services.append(TrainService(offer.offer_id, offer.run_id, offer.train_code, 0,
                        offer.origin.id, offer.destination.id, offer.departure, offer.arrival, offer.fare, info))
            snapshot = Timetable(tuple(stations.values()), (), (), source, tuple(services), (
                "仅对本次供应商返回的直达区间优化；没有搜索或补齐全国中转网络。",
                "余票为查询响应报告状态，源端观测时刻及有效期未提供；本地短有效期不是供应商保证。",
                "列车始发运行日期未知；内部运行编号仅在本次上车日和区间内有效，不用于跨区间拼接。"))
            plan = RoutePlanner(InMemoryRepository(snapshot), limits or AlternativeLimits()).plan(request)
            output = plan_to_dict(plan)
            issues = list(observation.issues)
            if not batch.identity.complete:
                issues.append({"code": "PARTIAL_RESPONSE", "message": "返回数据包含缺失或未知字段"})
            issues.append({"code": "CITY_STATION_COVERAGE_UNCONFIRMED",
                           "message": "官方文档未保证一个站名查询覆盖全市车站；仅优化本次实际返回的站对"})
            if request.max_transfers > 0 or (not plan.original.pareto and plan.limits.max_transfers > 0):
                issues.append({"code": "TRANSFER_DATA_NOT_FETCHED", "message": "仅获取一个区间，没有查询中转所需区间"})
            if observation.is_replay:
                issues.append({"code": "OFFLINE_REPLAY", "message": "离线响应回放：测试日期只是解析锚点，不代表该日真实车次或当前有票"})
            found = bool(plan.original.pareto)
            output.update({"schema_version": 1, "ok": False, "status": "data_incomplete",
                "engine_status": plan.original.status.value, "route_found": found, "error": None,
                "message": ("找到本次返回区间内的可行直达候选。" if found else "原始条件下，本次返回记录中未找到可行路线。")
                    + "DATA_INCOMPLETE：城市全站覆盖及中转覆盖未确认；不代表现实无车，不保证当前可购。",
                "reason_codes": sorted({i["code"] for i in issues}),
                "supplier_call": {"status": "success", "provider": provider.provider_id, "provider_error_code": 0,
                                  "external_calls_attempted": provider.requests_attempted,
                                  "max_external_requests": 1, "automatic_retries": 0,
                                  "persistent_cache": False, "remaining_account_quota": None,
                                  "is_live": not observation.is_replay and not source.is_simulated},
                "real_data": {"data_nature": batch.identity.nature.value, "authorization_status": "USER_CONFIRMED_QUERY_ONLY",
                              "mock_fallback": False, "is_replay": observation.is_replay,
                              "redistribution_license": "UNCONFIRMED", "persistent_cache": False},
                "acquisition": {"status": "DATA_INCOMPLETE", "issues": issues, "dated_queries": 1,
                                "max_transfers_covered": 0, "scope": "RETURNED_DIRECT_INTERVALS_ONLY"},
                "data_freshness": {"state": "HISTORICAL_REPLAY" if observation.is_replay else "RECEIVED_NOT_VENDOR_TIME_VERIFIED",
                    "checked_at": now.isoformat(), "fetched_at": batch.inventory.fetched_at.isoformat(),
                    "valid_until": expiry.isoformat(), "provider_observed_at": None, "provider_valid_until": None,
                    "expiry_basis": "LOCAL_CONSERVATIVE_POLICY_NOT_VENDOR_GUARANTEE", "is_simulated": source.is_simulated},
                "interval_quotes": [{**q, "within_budget": None if q["fare_cny"] is None else
                    (request.budget is None or Decimal(q["fare_cny"]) <= request.budget)} for q in observation.quotes]})
            output["request"]["provider"] = provider.provider_id
            output["budget_filter"] = {"budget_cny": str(request.budget) if request.budget is not None else None,
                "returned_seat_quotes": len(observation.quotes),
                "available_within_budget": sum(o.availability is Availability.AVAILABLE and o.fare is not None
                    and (request.budget is None or o.fare <= request.budget) for o in batch.offers),
                "eligible_routes": len(plan.original.pareto)}
            for direction in ("budget", "transfers"):
                entry = output["alternatives"][direction]
                if entry:
                    entry["data_status"] = "DATA_INCOMPLETE"
                    entry["optimality_scope"] = "仅本次已返回的有效记录，不保证全网最小放宽"
                    if entry["query"]:
                        entry["query"]["provider"] = provider.provider_id
                    if entry["status"] != "found":
                        entry["status"] = "data_incomplete"
                        entry["message"] = ("该方向在已返回数据中无可行候选；中转区间未获取，不能证明现实无解")
            return output
        except RailQueryError as error:
            return self.failure(request, provider, error, self.provider_id)
        except Exception:
            return self.failure(request, provider, RailQueryError("SUPPLIER_ERROR"), self.provider_id)

    @staticmethod
    def failure(request: SearchRequest, provider: SingleIntervalDataProvider | None, error: RailQueryError,
                provider_id: str = "unknown") -> dict[str, Any]:
        source = provider.source if provider else DataSource("真实供应商（初始化失败）", False, "")
        provider_id = provider.provider_id if provider else provider_id
        attempted = provider.requests_attempted if provider else 0
        return {"schema_version": 1, "ok": False, "status": "data_incomplete", "engine_status": None,
            "route_found": False, "request": {**request_to_dict(request), "provider": provider_id},
            "error": {"code": error.code, "message": ERROR_MESSAGES[error.code], "provider_error_code": error.provider_code},
            "message": "DATA_INCOMPLETE：" + ERROR_MESSAGES[error.code] + "；不能据此断言现实无车。",
            "reason_codes": [error.code], "pareto": [], "recommendations": None, "interval_quotes": [],
            "data_source": {"name": source.name, "id": source.id,
                            "is_simulated": source.is_simulated, "reference": source.reference},
            "real_data": {"data_nature": "UNKNOWN", "mock_fallback": False, "persistent_cache": False},
            "supplier_call": {"status": "not_sent" if not attempted else "failed",
                "provider": provider_id, "provider_error_code": error.provider_code,
                "external_calls_attempted": attempted, "max_external_requests": 1,
                "automatic_retries": 0, "persistent_cache": False},
            "acquisition": {"status": "DATA_INCOMPLETE", "issues": [{"code": error.code, "message": str(error)}]},
            "notices": [], "alternatives": {"triggered": False, "budget": None, "transfers": None}}
