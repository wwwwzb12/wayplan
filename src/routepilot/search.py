"""Chronological multi-label search over concrete timetable events.

No city shortlist, beam width, route count limit, or heuristic cost pruning.
Only safe state dominance and explicit request constraints remove labels.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from heapq import heappop, heappush
from itertools import count

from .models import RideLeg, Route, SearchRequest, Station, TrainService, TransferInfo
from .optimization import Recommendations, pareto_routes, recommend
from .repository import DataProvider, DataSource


class SearchStatus(str, Enum):
    FOUND = "found"
    NO_ROUTE = "no_route"
    UNKNOWN_CITY = "unknown_city"


@dataclass(frozen=True, slots=True)
class SearchStats:
    labels_created: int
    labels_expanded: int
    labels_pruned: int
    destination_labels: int


@dataclass(frozen=True, slots=True)
class SearchResult:
    status: SearchStatus
    message: str
    source: DataSource
    stations: tuple[Station, ...]
    pareto: tuple[Route, ...]
    recommendations: Recommendations | None
    stats: SearchStats
    notices: tuple[str, ...] = ()


@dataclass(slots=True, eq=False)
class _Label:
    service: TrainService
    first_departure: datetime
    fare: Decimal
    transfers: int
    previous: _Label | None
    connection: TransferInfo | None
    active: bool = True


def _no_worse(left: _Label, right: _Label) -> bool:
    # Both labels end on the SAME segment event, hence have identical arrival,
    # station, and onboard continuation. A later initial departure is better:
    # every possible suffix has a shorter duration and more remaining horizon.
    return (left.fare <= right.fare and left.transfers <= right.transfers
            and left.first_departure >= right.first_departure)


def _make_route(label: _Label) -> Route:
    chain: list[_Label] = []
    cursor: _Label | None = label
    while cursor is not None:
        chain.append(cursor)
        cursor = cursor.previous
    chain.reverse()
    groups: list[list[TrainService]] = []
    connections: list[TransferInfo] = []
    for item in chain:
        if not groups or item.connection is not None:
            groups.append([])
        groups[-1].append(item.service)
        if item.connection is not None:
            connections.append(item.connection)
    return Route(tuple(RideLeg(tuple(group)) for group in groups), tuple(connections))


class RouteSearchEngine:
    def __init__(self, repository: DataProvider) -> None:
        self.repository = repository

    def search(self, request: SearchRequest) -> SearchResult:
        start, end = request.departure_window
        max_duration = timedelta(minutes=request.max_journey_minutes)
        timetable = self.repository.get_timetable(start, end + max_duration)
        stations = {s.id: s for s in timetable.stations}
        cities = {s.city for s in timetable.stations}
        missing = {request.origin_city, request.destination_city} - cities
        if missing:
            return SearchResult(SearchStatus.UNKNOWN_CITY, "未知城市：" + "、".join(sorted(missing)),
                                timetable.source, timetable.stations, (), None,
                                SearchStats(0, 0, 0, 0), timetable.notices)

        outgoing: dict[str, list[TrainService]] = {}
        runs: dict[str, list[TrainService]] = {}
        all_services = timetable.services + timetable.ticket_services
        for service in all_services:
            outgoing.setdefault(service.origin_station_id, []).append(service)
        for service in timetable.services:
            runs.setdefault(service.run_id, []).append(service)
        departure_times: dict[str, list[datetime]] = {}
        for station, services in outgoing.items():
            services.sort(key=lambda s: (s.departure, s.id))
            departure_times[station] = [s.departure for s in services]
        continuation: dict[str, TrainService] = {}
        for services in runs.values():
            services.sort(key=lambda s: s.sequence)
            for left, right in zip(services, services[1:]):
                continuation[left.id] = right

        rules = {(r.from_station_id, r.to_station_id): r.minimum_minutes
                 for r in timetable.transfer_rules}
        connections: dict[str, dict[str, int]] = {
            sid: {sid: max(request.min_transfer_minutes, rules.get((sid, sid), 0))}
            for sid in stations
        }
        for (origin, destination), minimum in rules.items():
            connections[origin][destination] = max(request.min_transfer_minutes, minimum)
        for origin, destination in timetable.blocked_transfers:
            connections[origin].pop(destination, None)

        labels: dict[str, list[_Label]] = {}
        queue: list[tuple[datetime, int, _Label]] = []
        serial = count()
        created = expanded = pruned = 0
        destinations: list[Route] = []

        def offer(service: TrainService, previous: _Label | None = None,
                  connection: TransferInfo | None = None) -> None:
            nonlocal created, pruned
            first = previous.first_departure if previous else service.departure
            fare = service.fare + (previous.fare if previous else Decimal("0.00"))
            transfers = (previous.transfers if previous else 0) + (connection is not None)
            if (transfers > request.max_transfers or service.arrival - first > max_duration
                    or (request.budget is not None and fare > request.budget)):
                return
            candidate = _Label(service, first, fare, transfers, previous, connection)
            bucket = labels.setdefault(service.id, [])
            if any(_no_worse(other, candidate) for other in bucket):
                pruned += 1
                return
            remaining = []
            for other in bucket:
                if _no_worse(candidate, other):
                    other.active = False
                    pruned += 1
                else:
                    remaining.append(other)
            remaining.append(candidate)
            labels[service.id] = remaining
            created += 1
            heappush(queue, (service.arrival, next(serial), candidate))

        for service in sorted(all_services, key=lambda s: (s.departure, s.id)):
            if (stations[service.origin_station_id].city == request.origin_city
                    and start <= service.departure <= end):
                offer(service)

        while queue:
            _, _, label = heappop(queue)
            if not label.active:
                continue
            expanded += 1
            last = label.service
            arrival_station = last.destination_station_id
            if stations[arrival_station].city == request.destination_city:
                destinations.append(_make_route(label))
                continue
            # Staying aboard is valid even with zero remaining transfers or a
            # dwell shorter than the request's minimum connection time.
            if last.id in continuation:
                offer(continuation[last.id], label)
            if label.transfers == request.max_transfers:
                continue
            deadline = label.first_departure + max_duration
            for boarding_station, minimum in connections[arrival_station].items():
                earliest = last.arrival + timedelta(minutes=minimum)
                services = outgoing.get(boarding_station, [])
                clocks = departure_times.get(boarding_station, [])
                index = bisect_left(clocks, earliest)
                for service in services[index:]:
                    if service.departure >= deadline:
                        break  # Positive running duration means arrival exceeds deadline.
                    if service.run_id == last.run_id:
                        continue  # Same train can only continue through its next segment.
                    connection = TransferInfo(arrival_station, boarding_station,
                                              last.arrival, service.departure, minimum)
                    offer(service, label, connection)

        frontier = pareto_routes(destinations)
        status = SearchStatus.FOUND if frontier else SearchStatus.NO_ROUTE
        message = ("已找到可行路线" if frontier else
                   "在当前数据覆盖、预算、时间窗口、换乘与最长行程约束下，没有可行路线")
        return SearchResult(status, message, timetable.source, timetable.stations, frontier,
                            recommend(frontier, request.preference),
                            SearchStats(created, expanded, pruned, len(destinations)), timetable.notices)
