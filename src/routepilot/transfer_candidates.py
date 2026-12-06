"""Sourced candidate hints, never evidence of trains on a requested date."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .models import SearchRequest, Station, TransferRule
from .ondemand import IntervalQuery
from .real_data.juhe_stations import CATALOG_URL, JuheStationCatalog, SEED
from .topology import NetworkTopology


@dataclass(frozen=True)
class CandidateTopology:
    network: NetworkTopology
    stations: tuple[Station, ...]
    transfers: tuple[TransferRule, ...]
    source: str
    is_simulated: bool
    priority: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.source, str) or not self.source.strip() or type(self.is_simulated) is not bool:
            raise ValueError("候选拓扑必须声明来源及是否测试数据")
        lookup = {s.id: s for s in self.stations}
        if len(lookup) != len(self.stations) or set(self.network.cities) != {s.city for s in self.stations}:
            raise ValueError("候选拓扑城市、车站或重复编号不一致")
        pairs = set()
        for rule in self.transfers:
            a, b = lookup[rule.from_station_id], lookup[rule.to_station_id]
            if (a.city != b.city or (a.id != b.id and rule.minimum_minutes <= 0)
                    or (a.id, b.id) in pairs):
                raise ValueError("跨站规则必须同城、有明确正换乘时间且不重复")
            pairs.add((a.id, b.id))

    @classmethod
    def from_file(cls, path: str | Path) -> CandidateTopology:
        # Reject duplicate JSON keys via the existing strict parser.
        from .real_data.rail_http import strict_json
        try:
            data = strict_json(Path(path).read_text(encoding="utf-8-sig"))
            n = data["network"]
            if type(n["complete"]) is not bool:
                raise ValueError
            for row in data.get("transfers", []):
                if not isinstance(row.get("source"), str) or not row["source"].strip():
                    raise ValueError
            return cls(NetworkTopology(tuple(n["cities"]), tuple(tuple(e) for e in n["edges"]),
                date.fromisoformat(n["start_date"]), date.fromisoformat(n["end_date"]), n["complete"], n["version"]),
                tuple(Station(**r) for r in data["stations"]),
                tuple(TransferRule(r["from_station_id"], r["to_station_id"], r["minimum_minutes"])
                      for r in data.get("transfers", [])),
                data["source"], data["is_simulated"], tuple(data.get("priority", [])))
        except Exception:
            raise ValueError("候选拓扑文件无效：检查来源、日期、车站及明确换乘规则") from None


@dataclass(frozen=True)
class CandidatePlan:
    cities: tuple[str, ...]
    queries: tuple[IntervalQuery, ...]
    omitted_candidates: int
    required_days: int
    limited: bool


def _distance(edges: tuple[tuple[str, str], ...], start: str) -> dict[str, int]:
    result = {start: 0}
    queue = deque([start])
    while queue:
        a = queue.popleft()
        for origin, b in edges:
            if origin == a and b not in result:
                result[b] = result[a] + 1
                queue.append(b)
    return result


def discover(topology: CandidateTopology, request: SearchRequest, transfer_ceiling: int,
             *, max_candidates: int = 4, max_days: int = 8, max_queries: int = 300) -> CandidatePlan:
    """Rank by hop distance, configured hub priority, connectivity, then name.

    Keep bounded-walk edges via the EXISTING topology implementation (including
    city revisits). Truncation is explicit and never a completeness certificate.
    """
    graph = topology.network
    forward = _distance(graph.edges, request.origin_city)
    backward = _distance(tuple((b, a) for a, b in graph.edges), request.destination_city)
    priority = {c: i for i, c in enumerate(topology.priority)}
    cities = [c for c in graph.cities if c not in (request.origin_city, request.destination_city)
              and c in forward and c in backward and forward[c] + backward[c] <= transfer_ceiling + 1]
    cities.sort(key=lambda c: (forward[c] + backward[c], priority.get(c, len(priority)),
                              -sum(c in e for e in graph.edges), c))
    selected = tuple(cities[:max_candidates])
    allowed = {request.origin_city, request.destination_city, *selected}
    subgraph = NetworkTopology(tuple(sorted(allowed)), tuple(e for e in graph.edges if set(e) <= allowed),
                               graph.start_date, graph.end_date, graph.complete, graph.version)
    edges = set(subgraph.candidate_intervals(request.origin_city, request.destination_city, transfer_ceiling))
    # Direct probe is allowed even if hints have no edge; the API decides service.
    edges.add((request.origin_city, request.destination_city))
    order = [(request.origin_city, request.destination_city)]
    for c in selected:
        order.extend([(request.origin_city, c), (c, request.destination_city)])
    order = [e for e in dict.fromkeys(order) if e in edges] + sorted(edges - set(order))
    start, end = request.departure_window
    end += timedelta(minutes=request.max_journey_minutes)
    days = (end.date() - start.date()).days + 1
    limited = days > max_days or len(order) * days > max_queries
    queries = tuple(IntervalQuery(a, b, start.date() + timedelta(days=offset))
                    for offset in range(min(days, max_days)) for a, b in order)[:max_queries]
    return CandidatePlan(selected, queries, max(0, len(cities) - len(selected)), days, limited)


def pilot_topology(*, simulated: bool) -> CandidateTopology:
    # Hand-configured CANDIDATE corridor, NOT a claim of dated service/through fare.
    cities = ("长沙", "武汉", "郑州", "北京")
    rows = {code: (code, name, city) for code, name, city in SEED if city == "长沙"}
    rows.update({c: (c, n, city) for c, n, city in (
        ("WHN", "武汉", "武汉"), ("HKN", "汉口", "武汉"), ("WCN", "武昌", "武汉"),
        ("LFN", "武汉东", "武汉"), ("ZZF", "郑州", "郑州"), ("ZAF", "郑州东", "郑州"),
        ("BJP", "北京", "北京"), ("BXP", "北京西", "北京"), ("VNP", "北京南", "北京"))})
    local = Path(__file__).resolve().parents[2] / "data/reference/juhe_changsha_wuhan_stations.json"
    if local.is_file():
        for code, station in JuheStationCatalog.from_file(str(local)).by_code.items():
            if station.city in cities:
                rows[code] = (code, station.name, station.city)
    stations = tuple(Station("juhe:" + c, name, city) for c, name, city in rows.values())
    network = NetworkTopology(cities, (("长沙", "北京"), ("长沙", "武汉"), ("武汉", "北京"),
        ("长沙", "郑州"), ("郑州", "北京"), ("武汉", "郑州")), date(2000, 1, 1), date(2099, 12, 31),
        simulated, "synthetic-daily-network-v1" if simulated else "manual-candidate-corridor-v1")
    return CandidateTopology(network, stations, (),
        ("SYNTHETIC完整日循环测试网络；无真实车次" if simulated else
         "RoutePilot人工配置候选通道；并非完整铁路拓扑，不证明当日有车") + "；站点参考：" + CATALOG_URL,
        simulated, ("武汉", "郑州"))
