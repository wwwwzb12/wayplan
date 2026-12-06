"""Immutable domain models. All datetimes use timezone-aware instants."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import ClassVar

from .models_time import CHINA_TZ
from .provenance import TicketInfo

ZERO = Decimal("0.00")


def local_datetime(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, CHINA_TZ)


def _aware(value: datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() is not None


class Preference(str, Enum):
    FASTEST = "fastest"
    CHEAPEST = "cheapest"
    BALANCED = "balanced"


@dataclass(frozen=True, slots=True)
class Station:
    id: str
    name: str
    city: str

    def __post_init__(self) -> None:
        if not all((self.id.strip(), self.name.strip(), self.city.strip())):
            raise ValueError("车站编号、名称、城市不能为空")


@dataclass(frozen=True, slots=True)
class TrainService:
    """One dated train interval, either legacy segment or explicit ticket offer.

    run_id must distinguish different dates/directions, even for the same code.
    Legacy segment fares are additive. With ticket_info, fare is an explicit
    boarding-to-alighting quote and must not be added to infer another quote.
    """

    id: str
    run_id: str
    train_code: str
    sequence: int
    origin_station_id: str
    destination_station_id: str
    departure: datetime
    arrival: datetime
    fare: Decimal
    ticket_info: TicketInfo | None = None

    def __post_init__(self) -> None:
        if not all((self.id, self.run_id, self.train_code,
                    self.origin_station_id, self.destination_station_id)):
            raise ValueError("车次与站点标识不能为空")
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("区间序号必须为非负整数")
        if not _aware(self.departure) or not _aware(self.arrival):
            raise ValueError("时刻必须包含时区")
        # Normalize offsets once, avoiding wall-clock arithmetic across DST in
        # adapters that supply another zone. China uses a fixed UTC+08:00 here.
        object.__setattr__(self, "departure", self.departure.astimezone(CHINA_TZ))
        object.__setattr__(self, "arrival", self.arrival.astimezone(CHINA_TZ))
        if self.arrival <= self.departure:
            raise ValueError("到达时间必须晚于发车时间（跨日请使用正确日期）")
        if self.origin_station_id == self.destination_station_id:
            raise ValueError("区间起终站不能相同")
        if not isinstance(self.fare, Decimal) or not self.fare.is_finite():
            raise ValueError("票价必须是有限 Decimal")
        # Inspect fractional digits directly; validation must not round prices.
        parts = self.fare.as_tuple()
        exponent = parts.exponent
        assert isinstance(exponent, int)  # Guaranteed by the finite check above.
        excess_digits = parts.digits[max(0, len(parts.digits) + exponent + 2):]
        if self.fare < ZERO or (exponent < -2 and any(excess_digits)):
            raise ValueError("票价必须非负且最多两位小数")


@dataclass(frozen=True, slots=True)
class TransferRule:
    """Directed minimum total connection time, including station travel."""

    from_station_id: str
    to_station_id: str
    minimum_minutes: int

    def __post_init__(self) -> None:
        if not self.from_station_id or not self.to_station_id:
            raise ValueError("换乘规则必须包含起终站")
        if type(self.minimum_minutes) is not int or self.minimum_minutes < 0:
            raise ValueError("最短换乘时间必须为非负整数")


@dataclass(frozen=True, slots=True)
class SearchRequest:
    _transfer_ceiling: ClassVar[int] = 2
    origin_city: str
    destination_city: str
    departure_date: date
    preference: Preference = Preference.BALANCED
    budget: Decimal | None = None
    earliest_departure: time = time(0, 0)
    latest_departure: time = time(23, 59, 59, 999999)
    max_transfers: int = 2
    min_transfer_minutes: int = 20
    max_journey_minutes: int = 72 * 60

    def __post_init__(self) -> None:
        if not self.origin_city.strip() or not self.destination_city.strip():
            raise ValueError("出发与到达城市不能为空")
        if self.origin_city == self.destination_city:
            raise ValueError("出发与到达城市必须不同")
        if type(self.departure_date) is not date:
            raise ValueError("出发日期必须是 date")
        if not isinstance(self.preference, Preference):
            raise ValueError("无效偏好")
        if self.budget is not None and (
            not isinstance(self.budget, Decimal) or not self.budget.is_finite()
            or self.budget < ZERO
        ):
            raise ValueError("预算必须是非负有限 Decimal")
        if self.earliest_departure.tzinfo or self.latest_departure.tzinfo:
            raise ValueError("出发窗口使用不含时区的中国本地时间")
        if self.earliest_departure > self.latest_departure:
            raise ValueError("出发窗口必须在同一天内且起点不晚于终点")
        if type(self.max_transfers) is not int or not 0 <= self.max_transfers <= self._transfer_ceiling:
            raise ValueError(f"最大中转次数必须在 0～{self._transfer_ceiling} 内")
        if type(self.min_transfer_minutes) is not int or self.min_transfer_minutes < 0:
            raise ValueError("最短换乘时间必须为非负整数")
        if type(self.max_journey_minutes) is not int or self.max_journey_minutes <= 0:
            raise ValueError("最长行程分钟数必须为正整数")

    @property
    def departure_window(self) -> tuple[datetime, datetime]:
        return (local_datetime(self.departure_date, self.earliest_departure),
                local_datetime(self.departure_date, self.latest_departure))


@dataclass(frozen=True, slots=True)
class ExtendedSearchRequest(SearchRequest):
    """Explicitly bounded planning requests; legacy SearchRequest stays 0..2."""

    _transfer_ceiling: ClassVar[int] = 6


@dataclass(frozen=True, slots=True)
class RideLeg:
    services: tuple[TrainService, ...]

    def __post_init__(self) -> None:
        if not self.services:
            raise ValueError("一次乘车必须至少包含一个区间")
        for left, right in zip(self.services, self.services[1:]):
            if (left.run_id != right.run_id or left.train_code != right.train_code
                    or right.sequence != left.sequence + 1
                    or left.destination_station_id != right.origin_station_id
                    or right.departure < left.arrival):
                raise ValueError("一次乘车内的区间必须是同一列车连续运行")

    @property
    def fare(self) -> Decimal:
        return sum((s.fare for s in self.services), ZERO)


@dataclass(frozen=True, slots=True)
class TransferInfo:
    from_station_id: str
    to_station_id: str
    arrival: datetime
    departure: datetime
    minimum_minutes: int

    def __post_init__(self) -> None:
        if not self.from_station_id or not self.to_station_id:
            raise ValueError("换乘信息必须包含车站")
        if type(self.minimum_minutes) is not int or self.minimum_minutes < 0:
            raise ValueError("换乘最短时间必须为非负整数")
        if not _aware(self.arrival) or not _aware(self.departure):
            raise ValueError("换乘时刻必须包含时区")
        object.__setattr__(self, "arrival", self.arrival.astimezone(CHINA_TZ))
        object.__setattr__(self, "departure", self.departure.astimezone(CHINA_TZ))
        if self.departure - self.arrival < timedelta(minutes=self.minimum_minutes):
            raise ValueError("换乘时间不足")

    @property
    def cross_station(self) -> bool:
        return self.from_station_id != self.to_station_id

    @property
    def available_minutes(self) -> float:
        return (self.departure - self.arrival).total_seconds() / 60


@dataclass(frozen=True, slots=True)
class Route:
    legs: tuple[RideLeg, ...]
    transfers: tuple[TransferInfo, ...]

    def __post_init__(self) -> None:
        if not self.legs or len(self.transfers) != len(self.legs) - 1:
            raise ValueError("路线必须有乘车区间且换乘数量正确")
        for left, transfer, right in zip(self.legs, self.transfers, self.legs[1:]):
            last, first = left.services[-1], right.services[0]
            if (transfer.from_station_id != last.destination_station_id
                    or transfer.to_station_id != first.origin_station_id
                    or transfer.arrival != last.arrival or transfer.departure != first.departure
                    or last.run_id == first.run_id):
                raise ValueError("换乘信息与乘车区间不一致")

    @property
    def services(self) -> tuple[TrainService, ...]:
        return tuple(s for leg in self.legs for s in leg.services)

    @property
    def departure(self) -> datetime:
        return self.legs[0].services[0].departure

    @property
    def arrival(self) -> datetime:
        return self.legs[-1].services[-1].arrival

    @property
    def duration(self) -> timedelta:
        return self.arrival - self.departure

    @property
    def total_fare(self) -> Decimal:
        return sum((leg.fare for leg in self.legs), ZERO)

    @property
    def transfer_count(self) -> int:
        return len(self.transfers)

    @property
    def signature(self) -> tuple[str, ...]:
        return tuple(s.id for s in self.services)
