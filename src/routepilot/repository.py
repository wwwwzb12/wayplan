"""Data access contract and validated in-memory timetable snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .models import Station, TrainService, TransferRule
from .provenance import Availability


@dataclass(frozen=True, slots=True)
class DataSource:
    name: str
    is_simulated: bool
    description: str
    id: str | None = None
    reference: str | None = None


@dataclass(frozen=True, slots=True)
class Timetable:
    stations: tuple[Station, ...]
    services: tuple[TrainService, ...]
    transfer_rules: tuple[TransferRule, ...]
    source: DataSource
    # Atomic purchased intervals; never derive through fares/inventory by
    # chaining these. Legacy services retain the phase-one additive semantics.
    ticket_services: tuple[TrainService, ...] = ()
    notices: tuple[str, ...] = ()
    blocked_transfers: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        stations = {s.id: s for s in self.stations}
        if len(stations) != len(self.stations):
            raise ValueError("车站编号重复")
        all_services = self.services + self.ticket_services
        if len({s.id for s in all_services}) != len(all_services):
            raise ValueError("区间编号重复")
        for service in self.ticket_services:
            info = service.ticket_info
            if info is None:
                raise ValueError("独立票区间必须包含票价及余票来源信息")
            if info.metadata.source_id != self.source.id:
                raise ValueError("独立票区间来源必须与快照来源一致")
            if (info.availability is not Availability.AVAILABLE or info.checked_at is None
                    or info.effective_valid_until is None
                    or not info.metadata.is_fresh(info.checked_at)
                    or not info.checked_at < info.effective_valid_until <= info.metadata.valid_until):
                raise ValueError("独立票区间快照仅接受查询时有效且明确 AVAILABLE 的记录")
            if (service.origin_station_id not in stations
                    or service.destination_station_id not in stations):
                raise ValueError("车次引用了未知车站")
        if {s.run_id for s in self.services} & {s.run_id for s in self.ticket_services}:
            raise ValueError("同一运行不能混用相加区间与独立票区间")
        if any(sid not in stations for pair in self.blocked_transfers for sid in pair):
            raise ValueError("禁止换乘对引用了未知车站")
        runs: dict[str, list[TrainService]] = {}
        for service in self.services:
            if (service.origin_station_id not in stations
                    or service.destination_station_id not in stations):
                raise ValueError("车次引用了未知车站")
            runs.setdefault(service.run_id, []).append(service)
        for segments in runs.values():
            segments.sort(key=lambda s: s.sequence)
            if len({s.train_code for s in segments}) != 1:
                raise ValueError("同一运行的车次代码必须一致")
            for previous, following in zip(segments, segments[1:]):
                if (following.sequence != previous.sequence + 1
                        or previous.destination_station_id != following.origin_station_id
                        or following.departure < previous.arrival):
                    raise ValueError("同一运行的区间必须序号连续、站点衔接且时序正确")
        pairs: set[tuple[str, str]] = set()
        for rule in self.transfer_rules:
            pair = (rule.from_station_id, rule.to_station_id)
            if pair in pairs:
                raise ValueError("同方向换乘规则重复")
            pairs.add(pair)
            if any(sid not in stations for sid in pair):
                raise ValueError("换乘规则引用了未知车站")
            if stations[pair[0]].city != stations[pair[1]].city:
                raise ValueError("第一阶段仅支持同一城市内的车站换乘")


class DataProvider(Protocol):
    def get_timetable(self, departure_start: datetime, departure_end: datetime) -> Timetable:
        """Return the complete eligible event set in the inclusive departure range.

        Include all cities; never shortlist or silently truncate. Legacy data
        uses additive services; imported OD quotes use atomic ticket_services.
        Inventory/freshness exclusions must be disclosed in notices. The caller
        uses aware instants. Implementations do not imply a live API connection.
        """
        ...


class TimetableRepository(DataProvider, Protocol):
    """Backwards-compatible phase-one name for the unified provider contract."""


class InMemoryRepository:
    def __init__(self, timetable: Timetable) -> None:
        self.timetable = timetable

    def get_timetable(self, departure_start: datetime, departure_end: datetime) -> Timetable:
        return Timetable(
            self.timetable.stations,
            tuple(s for s in self.timetable.services
                  if departure_start <= s.departure <= departure_end),
            self.timetable.transfer_rules,
            self.timetable.source,
            tuple(s for s in self.timetable.ticket_services
                  if departure_start <= s.departure <= departure_end),
            self.timetable.notices,
            self.timetable.blocked_transfers,
        )
