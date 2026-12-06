"""Read-only validation via the existing transactional importer in a temp store."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .coverage import PILOT_CITIES
from .importing import load_bundle
from .models_time import CHINA_TZ
from .provenance import aware_instant
from .sqlite_data import SQLiteDataProvider, SQLiteStore


def validate_file(path: str | Path, *, as_of: datetime | None = None) -> dict[str, Any]:
    bundle = load_bundle(path)
    at = aware_instant(as_of) if as_of is not None else datetime.now(CHINA_TZ)
    # Reuse exactly the deployed duplicate, money, chronology, relation and
    # transaction validation, without touching the user's actual database.
    with TemporaryDirectory(prefix="routepilot-validate-") as temp:
        db = Path(temp) / "validation.sqlite"
        report = SQLiteStore(db).import_bundle(bundle)
        view = SQLiteDataProvider(db, bundle.source["id"], clock=lambda: at).inspect()
    warnings: list[dict[str, Any]] = []
    tables = view["tables"]
    for table, rows in {"source": [view["source"]], **tables}.items():
        for index, row in enumerate(rows, 1):
            if not row["fresh"]:
                warnings.append({"code": "DATA_EXPIRED" if row["expired"] else "DATA_NOT_YET_VALID",
                                 "table": table, "row": index, "message": "记录在检查时刻无效，不进入推荐"})
    missing = sorted(set(PILOT_CITIES) - {s["city"] for s in tables["stations"]})
    if missing:
        warnings.append({"code": "DATA_INCOMPLETE", "table": "stations", "row": 0,
                         "message": "四城试点尚未录入：" + "、".join(missing)})
    if not tables["runs"] or not tables["offers"]:
        warnings.append({"code": "DATA_INCOMPLETE", "table": "dataset", "row": 0, "message": "缺少具体运行或区间报价"})
    if bundle.coverage is None or bundle.coverage["completeness"] == "PARTIAL":
        warnings.append({"code": "DATA_INCOMPLETE", "table": "coverage", "row": 0,
                         "message": "覆盖范围未声明完整；完整性不是有几条成功路线就能证明"})
    if bundle.coverage is not None:
        if not datetime.fromisoformat(bundle.coverage["fetched_at"]) <= at < datetime.fromisoformat(bundle.coverage["valid_until"]):
            warnings.append({"code": "DATA_INCOMPLETE", "table": "coverage", "row": 1, "message": "覆盖声明已过期或尚未生效"})
    for index, offer in enumerate(tables["offers"], 1):
        if offer["effective_availability"] == "UNKNOWN":
            warnings.append({"code": "INVENTORY_UNKNOWN", "table": "offers", "row": index,
                             "message": "未知余票不能视为有票"})
    # Connection diagnostics do not reject independent, individually valid
    # trains merely because one possible pair cannot be connected.
    stop_map = {(s["run_id"], s["sequence"]): s for s in tables["stops"]}
    rules = {(r["from_station_id"], r["to_station_id"]): r for r in tables["transfers"]}
    possible = missed = 0
    offers = [o for o in tables["offers"] if o["eligible"]]
    for first in offers:
        arrival = stop_map[first["run_id"], first["destination_sequence"]]
        for second in offers:
            departure = stop_map[second["run_id"], second["origin_sequence"]]
            if first["run_id"] == second["run_id"]:
                continue
            pair = (arrival["station_id"], departure["station_id"])
            rule = rules.get(pair)
            if pair[0] != pair[1] and rule is None:
                continue
            if rule and not rule["fresh"]:
                continue
            minimum = max(20, rule["minimum_minutes"] if rule else 0)
            gap = datetime.fromisoformat(departure["departure"]) - datetime.fromisoformat(arrival["arrival"])
            if gap < timedelta(0):
                continue
            if gap >= timedelta(minutes=minimum):
                possible += 1
            else:
                missed += 1
    codes = sorted({w["code"] for w in warnings})
    return {"status": "valid_with_warnings" if warnings else "valid", "valid_structure": True,
            "source_id": bundle.source["id"], "is_simulated": bundle.source["is_simulated"],
            "source_reference": bundle.source["reference"], "authorization_note": bundle.source["authorization_note"],
            "authenticity_verified": False, "checked_at": at.isoformat(), "historical_check": as_of is not None,
            "pilot_cities": list(PILOT_CITIES), "coverage": bundle.coverage,
            "import_report": report.to_dict(), "record_counts": {k: len(v) for k, v in tables.items()},
            "warnings": warnings, "reason_codes": codes,
            "connections": {"minimum_user_minutes_assumed": 20, "connectable_pairs": possible,
                            "missed_pairs": missed, "message": "仅诊断已录入报价；实际搜索仍按用户约束逐项校验"}}
