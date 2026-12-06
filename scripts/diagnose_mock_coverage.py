"""Read-only, reproducible mock-network diagnostics; never alters request/data.

The four-ride city-chain witness diagnoses timetables and fares ONLY. It is
explicitly NOT returned as a solution to the user's two-transfer request.
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from routepilot.cli import route_to_dict
from routepilot.mock_data import MockTimetableRepository
from routepilot.models import SearchRequest
from routepilot.search import RouteSearchEngine
from scripts.acceptance_audit import optimistic_ride_lower_bound
from tests.exhaustive_reference import duration_microseconds, enumerate_reference

ROOT = Path(__file__).resolve().parents[1]
REQUEST_FILE = ROOT / ".codeartsdoer/skills/routepilot/examples/nov1_changsha_beijing.json"


def fingerprint(services) -> str:
    rows = [(s.id, s.run_id, s.sequence, s.origin_station_id, s.destination_station_id,
             s.departure.isoformat(), s.arrival.isoformat(), str(s.fare)) for s in services]
    return hashlib.sha256(json.dumps(sorted(rows), ensure_ascii=True).encode()).hexdigest()


def four_ride_witness(timetable, request):
    """Enumerate only CSN-WH-ZZD-SJZ-BJX to separate time/fare from boardings."""
    chain = ("CSN", "WH", "ZZD", "SJZ", "BJX")
    candidates = [tuple(s for s in timetable.services
                        if s.origin_station_id == left and s.destination_station_id == right)
                  for left, right in zip(chain, chain[1:])]
    start, end = request.departure_window
    complete = []
    stack = [((), Decimal(0))]
    while stack:
        path, fare = stack.pop()
        if len(path) == 4:
            complete.append((path, fare))
            continue
        for service in candidates[len(path)]:
            if not path:
                if not start <= service.departure <= end:
                    continue
            elif service.departure - path[-1].arrival < timedelta(minutes=request.min_transfer_minutes):
                continue
            first = path[0].departure if path else service.departure
            if service.arrival - first <= timedelta(minutes=request.max_journey_minutes):
                stack.append((path + (service,), fare + service.fare))
    if not complete:
        return {"temporal_chain_count": 0}
    path, fare = min(complete, key=lambda item: (item[1], item[0][-1].arrival - item[0][0].departure))
    return {
        "is_user_feasible": False, "why_not": "四次上车即三次中转，超过用户最多两次中转；仅作时间/费用诊断",
        "temporal_chain_count": len(complete), "minimum_chain_fare_cny": str(fare),
        "within_user_budget": fare <= request.budget,
        "duration_minutes": (path[-1].arrival - path[0].departure).total_seconds() / 60,
        "segments": [{"train_code": s.train_code, "run_id": s.run_id,
                      "origin": s.origin_station_id, "destination": s.destination_station_id,
                      "departure": s.departure.isoformat(), "arrival": s.arrival.isoformat(),
                      "fare_cny": str(s.fare)} for s in path],
        "connections": [{"station": a.destination_station_id,
                         "available_minutes": (b.departure - a.arrival).total_seconds() / 60,
                         "minimum_minutes": request.min_transfer_minutes} for a, b in zip(path, path[1:])],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="真实执行生成器和 Skill，记录全部模拟数据的覆盖诊断")
    parser.add_argument("--label", choices=("before", "after", "current"), default="current")
    args = parser.parse_args()
    output_path = ROOT / f"reports/mock_coverage_{args.label}.json"
    if args.label == "before" and output_path.exists():
        raise FileExistsError("已存在修改前证据，不覆盖历史记录")
    query = SearchRequest("长沙", "北京", date(2026, 11, 1), budget=Decimal("500.00"),
                          max_transfers=2)
    start, end = query.departure_window
    timetable = MockTimetableRepository().get_timetable(start, end + timedelta(minutes=query.max_journey_minutes))
    result = RouteSearchEngine(MockTimetableRepository()).search(query)
    reference = enumerate_reference(timetable, query)
    vectors = {(r.total_fare, duration_microseconds(r.duration), r.transfer_count) for r in result.pareto}
    assert vectors == reference.frontier
    path = optimistic_ride_lower_bound(timetable, query.origin_city, query.destination_city)
    cities = sorted({s.city for s in timetable.stations})
    reachable = [city for city in cities if optimistic_ride_lower_bound(timetable, "长沙", city)]
    process = subprocess.run([sys.executable, str(ROOT / ".codeartsdoer/skills/routepilot/scripts/plan_route.py"),
                              "--input", str(REQUEST_FILE)], capture_output=True, text=True,
                             encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    skill = json.loads(process.stdout)
    assert skill["request"]["budget"] == "500.00" and skill["request"]["max_transfers"] == 2
    assert skill["data_source"]["is_simulated"]
    station_map = {s.id: s for s in timetable.stations}
    payload = {
        "all_data_simulated": True, "label": args.label,
        "request_file_sha256": hashlib.sha256(REQUEST_FILE.read_bytes()).hexdigest(),
        "request": skill["request"], "graph": {"city_count": len(cities), "reachable_from_changsha": len(reachable),
            "optimistic_city_path": path, "minimum_boardings": len(path) - 1,
            "minimum_transfers": max(0, len(path) - 2)},
        "time_and_fare_diagnostic": four_ride_witness(timetable, query),
        "inventory": {"mode": "LEGACY_SIMULATION_WITHOUT_INVENTORY_GATING",
                      "legacy_segments": len(timetable.services), "atomic_tickets": len(timetable.ticket_services),
                      "message": "模拟网络无真实余票状态，不是因 UNKNOWN/UNAVAILABLE 被过滤，也不能称真实有票"},
        "original_request_reference_paths": len(reference.paths), "pareto_matches_reference": True,
        "core_recommendations": {name: route_to_dict(getattr(result.recommendations, name), station_map)
                                 for name in ("fastest", "cheapest", "balanced")} if result.recommendations else None,
        "skill_exit_code": process.returncode, "skill_result": skill,
        "service_fingerprint": fingerprint(timetable.services),
        "preexisting_service_fingerprint": fingerprint(s for s in timetable.services
                                                        if not s.train_code.startswith("MOCK-NORTH-")),
        "protected_source_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                    for p in sorted((ROOT / "src/routepilot").glob("*.py")) if p.name != "mock_data.py"},
        "skill_script_sha256": hashlib.sha256((ROOT / ".codeartsdoer/skills/routepilot/scripts/plan_route.py").read_bytes()).hexdigest(),
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"file": str(output_path.relative_to(ROOT)), "status": skill["status"],
                      "graph": payload["graph"], "four_ride_witness_fare": payload["time_and_fare_diagnostic"].get("minimum_chain_fare_cny"),
                      "reference_paths": len(reference.paths)}, ensure_ascii=True))


if __name__ == "__main__":
    main()
