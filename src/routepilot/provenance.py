"""Source and freshness semantics shared by file/API adapters and stored records."""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from .models_time import CHINA_TZ


class Availability(str, Enum):
    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    UNKNOWN = "UNKNOWN"


def aware_instant(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("时间必须包含时区")
    return value.astimezone(CHINA_TZ)


@dataclass(frozen=True, slots=True)
class RecordMetadata:
    source_id: str
    fetched_at: datetime
    valid_until: datetime

    def __post_init__(self) -> None:
        if not self.source_id.strip():
            raise ValueError("来源编号不能为空")
        object.__setattr__(self, "fetched_at", aware_instant(self.fetched_at))
        object.__setattr__(self, "valid_until", aware_instant(self.valid_until))
        if self.valid_until <= self.fetched_at:
            raise ValueError("有效期必须晚于获取时间")

    def is_fresh(self, at: datetime) -> bool:
        return self.fetched_at <= aware_instant(at) < self.valid_until


@dataclass(frozen=True, slots=True)
class TicketInfo:
    offer_id: str
    seat_class: str
    availability: Availability
    metadata: RecordMetadata
    effective_valid_until: datetime | None = None
    checked_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.offer_id or not self.seat_class:
            raise ValueError("区间票记录必须有编号和席别")
