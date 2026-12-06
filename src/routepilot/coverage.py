"""Presentation-level coverage assessment; never invent missing events or seats."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from .models import SearchRequest
from .provenance import aware_instant

PILOT_CITIES = ("长沙", "武汉", "郑州", "北京")


def assess_coverage(view: dict[str, Any], request: SearchRequest) -> dict[str, Any]:
    declaration = view.get("coverage")
    tables = view["tables"]
    start, end = request.departure_window
    end += timedelta(minutes=request.max_journey_minutes)
    at = datetime.fromisoformat(view["as_of"])
    reasons: list[str] = []
    if declaration is None:
        reasons.append("NO_COVERAGE_DECLARATION")
    else:
        if declaration["completeness"] != "DECLARED_COMPLETE":
            reasons.append("PARTIAL_COLLECTION")
        if not {request.origin_city, request.destination_city} <= set(declaration["cities"]):
            reasons.append("CITY_OUTSIDE_DECLARED_SCOPE")
        if date.fromisoformat(declaration["start_date"]) > start.date() or date.fromisoformat(declaration["end_date"]) < end.date():
            reasons.append("DATE_HORIZON_NOT_COVERED")
        if not datetime.fromisoformat(declaration["fetched_at"]) <= at < datetime.fromisoformat(declaration["valid_until"]):
            reasons.append("COVERAGE_DECLARATION_NOT_FRESH")
        if set(declaration["cities"]) - {s["city"] for s in tables["stations"]}:
            reasons.append("DECLARED_CITY_STATIONS_MISSING")
    if not {request.origin_city, request.destination_city} <= {s["city"] for s in tables["stations"]}:
        reasons.append("REQUEST_CITY_STATIONS_MISSING")
    stops = {(s["run_id"], s["sequence"]): s for s in tables["stops"]}
    offers = [o for o in tables["offers"] if start <= datetime.fromisoformat(
        stops[(o["run_id"], o["origin_sequence"])]["departure"]) <= end]
    if not offers:
        reasons.append("NO_QUOTES_IN_HORIZON")
    if any(not o["dependencies_fresh"] for o in offers) or not view["source"]["fresh"]:
        reasons.append("STALE_OR_FUTURE_DEPENDENCIES")
    if any(o["effective_availability"] == "UNKNOWN" for o in offers):
        reasons.append("UNKNOWN_INVENTORY")
    # A run without any quote must not silently disappear from an asserted
    # complete collection. Full national completeness remains a source claim.
    active_runs = {s["run_id"] for s in tables["stops"] if s["departure"]
                   and start <= datetime.fromisoformat(s["departure"]) <= end}
    if active_runs - {o["run_id"] for o in offers}:
        reasons.append("RUNS_WITHOUT_QUOTES")
    if declaration is not None:
        station_cities = {s["id"]: s["city"] for s in tables["stations"]}
        permitted = set(declaration["cities"])
        quoted = {(o["run_id"], o["origin_sequence"], o["destination_sequence"]) for o in offers}
        missing_intervals = 0
        for run in active_runs:
            group = sorted((s for s in tables["stops"] if s["run_id"] == run), key=lambda s: s["sequence"])
            for i, first in enumerate(group[:-1]):
                if station_cities[first["station_id"]] not in permitted or not start <= datetime.fromisoformat(first["departure"]) <= end:
                    continue
                for last in group[i + 1:]:
                    if (station_cities[last["station_id"]] in permitted
                            and (run, first["sequence"], last["sequence"]) not in quoted):
                        missing_intervals += 1
        if missing_intervals:
            reasons.append("OD_INTERVAL_QUOTES_MISSING")
    return {"status": "DATA_INCOMPLETE" if reasons else "DECLARED_COMPLETE",
            "reason_codes": reasons, "declaration": declaration,
            "checked_at": aware_instant(at).isoformat(),
            "search_start": start.isoformat(), "search_end": end.isoformat(),
            "completeness_verified_by_software": False,
            "message": "仅依据已导入数据及来源声明，不证明全国完整；来源真实性和授权需人工核验"}


def apply_imported_coverage(output: dict[str, Any], view: dict[str, Any], request: SearchRequest) -> None:
    """Apply the same policy to CLI and Skill, preserving actual candidates."""
    if view["source"]["is_simulated"]:
        return  # Preserve existing simulated workflows and their status contract.
    coverage = assess_coverage(view, request)
    output["coverage"] = coverage
    output["data_source"]["authorization_note"] = view["source"]["authorization_note"]
    output["data_source"]["verification"] = "IMPORTER_DECLARED_NOT_AUTOMATICALLY_VERIFIED"
    output["engine_status"] = output.get("engine_status", output["status"])
    output["route_found"] = output["recommendations"] is not None
    output["recommendation_scope"] = "仅已导入有效区间的候选路线；不保证真实全国最优，不保证实时可购"
    if coverage["status"] == "DATA_INCOMPLETE":
        output["data_status"] = output["status"]
        if not output["route_found"]:
            start, end = request.departure_window
            end += timedelta(minutes=request.max_journey_minutes)
            stops = {(s["run_id"], s["sequence"]): s for s in view["tables"]["stops"]}
            relevant = [o for o in view["tables"]["offers"] if start <= datetime.fromisoformat(
                stops[o["run_id"], o["origin_sequence"]]["departure"]) <= end]
            at = datetime.fromisoformat(view["as_of"])
            if view["source"]["expired"]:
                output["data_status"] = "data_expired"
            elif view["source"]["not_yet_valid"]:
                output["data_status"] = "data_not_yet_valid"
            elif not relevant:
                output["data_status"] = "data_missing"
            elif not any(o["eligible"] for o in relevant):
                if all(datetime.fromisoformat(o["effective_valid_until"]) <= at for o in relevant):
                    output["data_status"] = "data_expired"
                elif all(not o["dependencies_fresh"] and datetime.fromisoformat(o["effective_valid_until"]) > at for o in relevant):
                    output["data_status"] = "data_not_yet_valid"
                elif all(o["effective_availability"] == "UNAVAILABLE" for o in relevant):
                    output["data_status"] = "inventory_unavailable"
                else:
                    output["data_status"] = "inventory_unknown"
        output["status"], output["ok"] = "data_incomplete", False
        output["message"] = ("DATA_INCOMPLETE：数据覆盖或时效不足；"
                             + ("已找到仅基于导入记录的候选路线，不能证明全网最优" if output["route_found"] else
                                "在已导入数据内未找到原条件路线，不能据此判断现实无路线或无票"))
        output["reason_codes"] = list(dict.fromkeys(["DATA_INCOMPLETE", *output.get("reason_codes", [])]))
        if output["data_status"] not in ("found", "no_route"):
            output["reason_codes"] = list(dict.fromkeys([*output["reason_codes"], output["data_status"].upper()]))
    for direction in ("budget", "transfers"):
        item = output["alternatives"][direction]
        if item is None:
            continue
        item["coverage"] = coverage
        if item["status"] == "no_route" and coverage["status"] == "DATA_INCOMPLETE":
            item["status"], item["message"] = "data_incomplete", "DATA_INCOMPLETE：仅在当前导入集内未找到本方向替代，不能推断现实无解"
        if item["result"]:
            item["result"]["recommendation_scope"] = output["recommendation_scope"]
