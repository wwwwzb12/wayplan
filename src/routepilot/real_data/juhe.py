"""Juhe ID817 mapping, verified against official docs + user-supplied response.

Only the documented query endpoint; no booking/account APIs, retries or fan-out.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
import os
import re
from typing import Any, Callable

from ..models import CHINA_TZ, SearchRequest
from ..ondemand import IntervalQuery
from ..provenance import Availability, aware_instant
from ..repository import DataSource
from .config import EnvironmentCredential, RealDataError
from .contracts import (DataNature, ObservationIdentity, ObservationStamp, StandardIntervalBatch, StandardOffer)
from .juhe_stations import JuheStationCatalog
from .rail_http import FormTransport, HttpsFormTransport
from .single_interval import IntervalObservation, RailQueryError

DOCUMENTATION = "https://www.juhe.cn/docs/api/id/817"
ENDPOINT = "https://apis.juhe.cn/fapigw/train/query"
SOURCE_ID = "juhe-id817"


@dataclass(frozen=True)
class JuheConfig:
    timeout_seconds: float = 15
    snapshot_ttl_seconds: int = 30

    def __post_init__(self) -> None:
        if (isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, (int, float))
                or not math.isfinite(self.timeout_seconds)
                or not 0 < self.timeout_seconds <= 60 or type(self.snapshot_ttl_seconds) is not int
                or not 1 <= self.snapshot_ttl_seconds <= 60):
            raise RailQueryError("CONFIG_ERROR")

    @classmethod
    def from_environment(cls) -> JuheConfig:
        try:
            return cls(float(os.environ.get("JUHE_TIMEOUT_SECONDS", "15")),
                       int(os.environ.get("JUHE_SNAPSHOT_TTL_SECONDS", "30")))
        except (ValueError, OverflowError):
            raise RailQueryError("CONFIG_ERROR") from None


def text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 100 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise RailQueryError("INVALID_RESPONSE")
    return value.strip()


def inventory(value: Any, booking: Any) -> Availability:
    state = Availability.UNKNOWN
    if type(value) is int and value >= 0:
        state = Availability.AVAILABLE if value else Availability.UNAVAILABLE
    elif isinstance(value, str):
        token = value.strip()
        if token == "有" or (token.isascii() and token.isdigit() and int(token) > 0):
            state = Availability.AVAILABLE
        elif token == "无" or (token.isascii() and token.isdigit() and int(token) == 0):
            state = Availability.UNAVAILABLE
    if booking == "N":
        return Availability.UNAVAILABLE
    if booking != "Y" and state is Availability.AVAILABLE:
        return Availability.UNKNOWN
    return state


def timings(query: IntervalQuery, row: dict[str, Any]) -> tuple[datetime, datetime, int]:
    try:
        departure, arrival, duration = (text(row[k]) for k in ("departure_time", "arrival_time", "duration"))
        if (not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", departure)
                or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", arrival)
                or not re.fullmatch(r"\d{1,3}:[0-5]\d", duration)):
            raise ValueError
        hours, minutes = map(int, duration.split(":"))
        total = hours * 60 + minutes
        if not 0 < total <= 7 * 24 * 60:
            raise ValueError
        dep = datetime.combine(query.departure_date, time.fromisoformat(departure), CHINA_TZ)
        arr = dep + timedelta(minutes=total)
        if arr.strftime("%H:%M") != arrival:
            raise ValueError
        return dep, arr, total
    except (ValueError, KeyError, TypeError, RailQueryError):
        raise RailQueryError("INVALID_RESPONSE") from None


def fare(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise RailQueryError("INVALID_RESPONSE")
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result != result.quantize(Decimal(".01")):
            raise ValueError
        return result.quantize(Decimal(".01"))
    except (InvalidOperation, ValueError):
        raise RailQueryError("INVALID_RESPONSE") from None


class JuheRailAdapter:
    mapping_version = "juhe-id817-query-v1"
    mapping_evidence = DOCUMENTATION

    def __init__(self, catalog: JuheStationCatalog, config: JuheConfig) -> None:
        self.catalog, self.config = catalog, config

    def normalize(self, payload: dict[str, Any], query: IntervalQuery, fetched: datetime,
                  nature: DataNature, *, replay: bool = False) -> IntervalObservation:
        code = payload.get("error_code")
        if type(code) is not int or not isinstance(payload.get("reason"), str):
            raise RailQueryError("INVALID_RESPONSE")
        if code:
            category = ("QUOTA_EXCEEDED" if code in (10012, 10013) else "SUPPLIER_RATE_LIMITED" if code == 10011
                else "SUPPLIER_AUTH_ERROR" if code in (10001, 10002, 10003, 10005, 10009)
                else "SUPPLIER_QUERY_FAILED")
            raise RailQueryError(category, code)
        rows = payload.get("result")
        if not isinstance(rows, list):
            raise RailQueryError("INVALID_RESPONSE")
        issues: list[dict[str, str]] = []
        offers: dict[str, StandardOffer] = {}
        quotes: dict[str, dict[str, Any]] = {}
        conflicts: set[str] = set()
        def issue(code: str, message: str) -> None:
            if not any(i["code"] == code for i in issues):
                issues.append({"code": code, "message": message})
        if not rows:
            issue("EMPTY_RESULT", "供应商查询成功但返回空数组；不代表全市或现实无车")
        for row in rows:
            try:
                if not isinstance(row, dict):
                    raise RailQueryError("INVALID_RESPONSE")
                train = text(row["train_no"])
                origin = self.catalog.resolve(text(row["departure_station_code"]), text(row["departure_station"]))
                destination = self.catalog.resolve(text(row["arrival_station_code"]), text(row["arrival_station"]))
                if origin.city != query.origin_city or destination.city != query.destination_city:
                    raise RailQueryError("STATION_MAPPING_MISSING")
                dep, arr, minutes = timings(query, row)
                prices = row.get("prices")
                if not isinstance(prices, list) or not prices:
                    raise RailQueryError("INVALID_RESPONSE")
            except (RailQueryError, KeyError, TypeError, ValueError) as error:
                issue(error.code if isinstance(error, RailQueryError) else "INVALID_RESPONSE", "车次的车站/日期/历时/席别结构不完整或矛盾，已排除")
                continue
            for price in prices:
                try:
                    if not isinstance(price, dict):
                        raise RailQueryError("INVALID_RESPONSE")
                    seat, seat_code = text(price["seat_name"]), text(price["seat_type_code"])
                    cost = fare(price.get("price"))
                    state = inventory(price.get("num"), row.get("enable_booking"))
                    if cost is None:
                        issue("MISSING_PRICE", "席别缺失区间票价，不以零元补齐")
                    if state is Availability.UNKNOWN or row.get("enable_booking") not in ("Y", "N"):
                        issue("INVENTORY_UNKNOWN", "存在未知余票或未知班次可预订标记，不按有票处理")
                    # No global operating date is supplied. Keep it UNKNOWN and
                    # scope run IDs to this boarding interval, never merge stops.
                    identity = [query.departure_date.isoformat(), train, origin.id, destination.id, dep.isoformat(), arr.isoformat()]
                    run = "juhe-interval:" + sha256(json.dumps(identity).encode()).hexdigest()[:32]
                    oid = "juhe-offer:" + sha256(json.dumps([*identity, seat_code, seat]).encode()).hexdigest()
                    offer = StandardOffer(oid, run, train, None, origin, destination, dep, arr, seat, cost, state)
                    quote = {"offer_id": oid, "train_code": train, "origin_station": origin.name,
                        "destination_station": destination.name, "origin_station_code": row["departure_station_code"],
                        "destination_station_code": row["arrival_station_code"], "departure": dep.isoformat(),
                        "arrival": arr.isoformat(), "duration_minutes": minutes, "seat_class": seat,
                        "seat_type_code": seat_code, "fare_cny": str(cost) if cost is not None else None,
                        "availability": state.value, "inventory_raw": price.get("num") if type(price.get("num")) in (str, int) else None,
                        "enable_booking": row.get("enable_booking") if row.get("enable_booking") in ("Y", "N") else None,
                        "discount_info": str(price["discount"]) if type(price.get("discount")) in (str, int, float, Decimal) else None,
                        "train_flags": [f for f in row.get("train_flags", []) if isinstance(f, str)]
                            if isinstance(row.get("train_flags", []), list) else [],
                        "operating_date": None, "source_id": SOURCE_ID, "fetched_at": fetched.isoformat()}
                    if oid in conflicts:
                        continue
                    if oid in offers and offers[oid] != offer:
                        offers.pop(oid)
                        quotes.pop(oid)
                        conflicts.add(oid)
                        issue("DUPLICATE_CONFLICT", "同一区间/席别出现冲突记录，已排除冲突区间")
                    else:
                        offers[oid], quotes[oid] = offer, quote
                except (RailQueryError, RealDataError, KeyError, TypeError, ValueError):
                    issue("INVALID_RESPONSE", "席别/价格字段异常，已排除该记录")
        stamp = ObservationStamp(fetched, fetched + timedelta(seconds=self.config.snapshot_ttl_seconds))
        complete = not issues
        batch = StandardIntervalBatch(ObservationIdentity(SOURCE_ID, nature, "receipt-" + fetched.isoformat(), complete),
            query, stamp, stamp, stamp, tuple(offers.values()))
        stations = tuple(s for s in self.catalog.by_code.values() if s.city in (query.origin_city, query.destination_city))
        return IntervalObservation(batch, tuple(quotes.values()), tuple(issues), replay, stations)


class JuheRailProvider:
    """Query-only supplier plug-in. One instance/plan, max one request, no cache."""
    provider_id = "juhe"

    def __init__(self, *, allow_live_query: bool = False, max_api_requests: int = 1,
                 transport: FormTransport | None = None, catalog: JuheStationCatalog | None = None,
                 config: JuheConfig | None = None, clock: Callable[[], datetime] | None = None) -> None:
        if type(allow_live_query) is not bool or type(max_api_requests) is not int or not 0 <= max_api_requests <= 1:
            raise RailQueryError("CALL_LIMIT")
        self.allow_live_query, self.max_api_requests = allow_live_query, max_api_requests
        self.transport = transport or HttpsFormTransport()
        self.clock = clock or (lambda: datetime.now(CHINA_TZ))
        self.config = config or JuheConfig.from_environment()
        station_file = os.environ.get("JUHE_STATIONS_FILE")
        self.catalog = catalog or (JuheStationCatalog.from_file(station_file) if station_file else JuheStationCatalog())
        self.adapter = JuheRailAdapter(self.catalog, self.config)
        self.requests_attempted = 0
        self._slots_used = 0
        suffix = "（合成测试）" if self.transport.nature is DataNature.SYNTHETIC else "（本地样本回放）" if self.transport.is_replay else ""
        self.source = DataSource("聚合数据ID817" + suffix,
            self.transport.nature is DataNature.SYNTHETIC, "仅查询；非12306官方直连接口；不提供购票保证", SOURCE_ID, DOCUMENTATION)

    async def query_interval(self, request: SearchRequest) -> IntervalObservation:
        now = aware_instant(self.clock())
        if not 0 <= (request.departure_date - now.date()).days < 15:
            raise RailQueryError("DATE_OUT_OF_RANGE")
        if not self.allow_live_query:
            raise RailQueryError("LIVE_CONFIRMATION_REQUIRED")
        if not self.catalog.knows_city(request.origin_city) or not self.catalog.knows_city(request.destination_city):
            raise RailQueryError("STATION_MAPPING_MISSING")
        if self._slots_used >= self.max_api_requests:
            raise RailQueryError("CALL_LIMIT")
        credential = EnvironmentCredential("JUHE_API_KEY")
        try:
            secret = credential.read().reveal_for_transport()
        except RealDataError:
            raise RailQueryError("MISSING_CREDENTIAL") from None
        self._slots_used += 1  # before any await, no races; no automatic retries
        self.requests_attempted += int(not self.transport.is_replay and self.transport.nature is DataNature.REAL_OBSERVED)
        parameters = {"search_type": "1", "departure_station": request.origin_city,
            "arrival_station": request.destination_city, "date": request.departure_date.isoformat(), "enable_booking": "2"}
        try:
            payload = await self.transport.post_form(ENDPOINT, parameters, credential, self.config.timeout_seconds)
            if secret in json.dumps(payload, ensure_ascii=False, default=str):
                raw_code = payload.get("error_code")
                raise RailQueryError("SECRET_IN_DATA", raw_code if type(raw_code) is int else None)
            return self.adapter.normalize(payload, IntervalQuery(request.origin_city, request.destination_city,
                request.departure_date), aware_instant(self.clock()), self.transport.nature, replay=self.transport.is_replay)
        except RailQueryError:
            raise
        except TimeoutError:
            raise RailQueryError("SUPPLIER_TIMEOUT") from None
        except Exception:
            raise RailQueryError("SUPPLIER_ERROR") from None
