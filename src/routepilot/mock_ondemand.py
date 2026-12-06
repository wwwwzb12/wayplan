"""Local, explicitly synthetic on-demand adapter; contains NO HTTP client."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Callable

from .mock_data import build_mock_timetable
from .models import CHINA_TZ, TrainService
from .ondemand import DataBatch, ProviderPolicy
from .repository import DataSource, Timetable

MOCK_ONDEMAND_SOURCE = DataSource(
    "RoutePilot 按需试点 MOCK / 全部模拟数据", True,
    "复用模拟网络中长沙、武汉、郑州、北京的可购区间；所有时刻、价格与余票均为模拟，不接入12306",
    "routepilot-ondemand-mock-v1", "local:routepilot/mock_data.py",
)


class MockOnDemandProvider:
    source = MOCK_ONDEMAND_SOURCE
    cache_namespace = "mock-pilot-v1"
    policy = ProviderPolicy(1000, 4, "仅本地模拟，未调用任何外部API，未取得真实铁路API授权")

    def __init__(self, clock: Callable[[], datetime] | None = None,
                 timetable: Timetable | None = None) -> None:
        self.clock = clock or (lambda: datetime.now(CHINA_TZ))
        self.fixture = timetable
        self.cities = (tuple(sorted({s.city for s in timetable.stations})) if timetable else
                       ("长沙", "武汉", "郑州", "北京"))
        self.calls: list[tuple[str, str, str, date] | tuple[str]] = []
        self._days: dict[date, list[dict[str, Any]]] = {}
        self.base = timetable or build_mock_timetable(date(2026, 11, 1), days=1)

    def batch(self, data: dict[str, Any], seconds: int = 86400) -> DataBatch:
        now = self.clock()
        return DataBatch(self.source.id or "", now, now + timedelta(seconds=seconds), True, data)

    def intervals(self, timetable: Timetable) -> list[dict[str, Any]]:
        """Mock-only additive fare model; never a pricing rule for real APIs.

        Derive every contiguous through interval, so the existing atomic ticket
        engine need not count staying aboard as a transfer or infer through fares.
        """
        stations = {s.id: s for s in timetable.stations}
        runs: dict[str, list[TrainService]] = defaultdict(list)
        for segment in timetable.services:
            runs[segment.run_id].append(segment)
        result: list[dict[str, Any]] = []
        for segments in runs.values():
            segments.sort(key=lambda s: s.sequence)
            for i, first in enumerate(segments):
                for j in range(i, len(segments)):
                    last = segments[j]
                    if (stations[first.origin_station_id].city not in self.cities
                            or stations[last.destination_station_id].city not in self.cities):
                        continue
                    result.append({"id": f"{first.run_id}:{first.sequence}:{last.sequence}:MOCK-SEAT",
                                   "run_id": first.run_id, "train_code": first.train_code,
                                   "sequence": first.sequence, "origin_station_id": first.origin_station_id,
                                   "destination_station_id": last.destination_station_id,
                                   "departure": first.departure.isoformat(), "arrival": last.arrival.isoformat(),
                                   "seat_class": "MOCK-模拟席别", "fare": str(sum(s.fare for s in segments[i:j+1])),
                                   "availability": "AVAILABLE"})
        return result

    async def get_topology(self) -> DataBatch:
        self.calls.append(("topology",))
        station_map = {s.id: s for s in self.base.stations}
        stations = [s for s in self.base.stations if s.city in self.cities]
        ids = {s.id for s in stations}
        edges = sorted({(station_map[r["origin_station_id"]].city,
                         station_map[r["destination_station_id"]].city) for r in self.intervals(self.base)})
        return self.batch({
            "network": {"cities": list(self.cities), "edges": edges,
                        "start_date": "2000-01-01", "end_date": "2099-12-31",
                        "complete": True, "version": self.cache_namespace},
            "stations": [{"id": s.id, "name": s.name, "city": s.city} for s in stations],
            "transfers": [{"from_station_id": r.from_station_id, "to_station_id": r.to_station_id,
                           "minimum_minutes": r.minimum_minutes} for r in self.base.transfer_rules
                          if r.from_station_id in ids and r.to_station_id in ids],
        }, 7 * 86400)

    async def query_trains(self, origin_city: str, destination_city: str,
                           departure_date: date, kind: str) -> DataBatch:
        self.calls.append((kind, origin_city, destination_city, departure_date))
        if kind not in ("timetable", "fare", "inventory"):
            raise ValueError("未知数据类型")
        if departure_date not in self._days:
            timetable = self.fixture or build_mock_timetable(departure_date - timedelta(days=1), days=2)
            self._days[departure_date] = self.intervals(timetable)
        stations = {s.id: s for s in self.base.stations}
        rows = [r for r in self._days[departure_date]
                if stations[r["origin_station_id"]].city == origin_city
                and stations[r["destination_station_id"]].city == destination_city
                and datetime.fromisoformat(r["departure"]).date() == departure_date]
        if kind == "timetable":
            return self.batch({"journeys": [{k: v for k, v in r.items() if k not in ("fare", "availability")}
                                            for r in rows]})
        field = "fare" if kind == "fare" else "availability"
        return self.batch({"offers": [{"id": r["id"], field: r[field]} for r in rows]},
                          300 if kind == "inventory" else 86400)
