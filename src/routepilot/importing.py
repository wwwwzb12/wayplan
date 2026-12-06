"""Strict local CSV/JSON parsing and normalized dataset validation. No network."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import re
from typing import Any, Protocol

from .models import Station, TransferRule
from .provenance import Availability, RecordMetadata, aware_instant

Row = dict[str, Any]
TABLE_FIELDS = {
    "stations": ("id", "name", "city"),
    "runs": ("id", "train_code", "operating_date"),
    "stops": ("run_id", "sequence", "station_id", "arrival", "departure"),
    "offers": ("id", "run_id", "origin_sequence", "destination_sequence", "seat_class", "fare", "availability"),
    "transfers": ("from_station_id", "to_station_id", "minimum_minutes"),
}
SOURCE_FIELDS = ("id", "name", "is_simulated", "description", "reference", "authorization_note")
META_FIELDS = ("fetched_at", "valid_until")
KEY_FIELDS = {"stations": ("id",), "runs": ("id",), "stops": ("run_id", "sequence"),
              "offers": ("id",), "transfers": ("from_station_id", "to_station_id")}


class DataImportError(ValueError):
    def __init__(self, issues: list[Row]) -> None:
        self.issues = issues
        super().__init__("; ".join(f"{i['table']}[{i['row']}]: {i['message']}" for i in issues))


@dataclass(frozen=True)
class ImportBundle:
    source: Row
    tables: dict[str, list[Row]]
    coverage: Row | None = None


def normalize_coverage(raw: Any, source_id: str) -> Row:
    """Coverage is a source declaration, never a software proof of real completeness."""
    fields = {"cities", "start_date", "end_date", "completeness", "basis", "reference", *META_FIELDS}
    if not isinstance(raw, dict) or set(raw) != fields:
        raise ValueError("coverage 必须包含且仅包含 cities/start_date/end_date/completeness/basis/reference/fetched_at/valid_until")
    cities = raw["cities"]
    if (not isinstance(cities, list) or not cities or any(not isinstance(c, str) or not c.strip() for c in cities)
            or len(set(cities)) != len(cities)):
        raise ValueError("coverage.cities 必须是非空、无重复的城市字符串数组")
    start, end = (date.fromisoformat(text_field(raw[k], k)) for k in ("start_date", "end_date"))
    if start > end:
        raise ValueError("coverage 起止日期倒置")
    if raw["completeness"] not in ("PARTIAL", "DECLARED_COMPLETE"):
        raise ValueError("coverage.completeness 仅支持 PARTIAL / DECLARED_COMPLETE（由来源声明，软件不背书）")
    row = {"cities": [c.strip() for c in cities], "start_date": start.isoformat(), "end_date": end.isoformat(),
           "completeness": raw["completeness"], "basis": text_field(raw["basis"], "basis"),
           "reference": text_field(raw["reference"], "reference"),
           **{k: instant(raw[k]) for k in META_FIELDS}}
    if len(set(row["cities"])) != len(row["cities"]):
        raise ValueError("coverage.cities 规范化后重复")
    metadata(row, source_id)
    return row


class AuthorizedAPIAdapter(Protocol):
    """Future contract only. An authorized implementation returns this same schema.

    Implementations must obtain their own authorization and provenance, and
    submit the bundle to SQLiteStore.import_bundle for validation/atomic updates.
    No HTTP client, endpoint, token or scraping implementation is provided.
    """

    def fetch_bundle(self, start: datetime, end: datetime) -> ImportBundle: ...


def text_field(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是非空字符串")
    return value.strip()


def integer(value: Any, field: str) -> int:
    if isinstance(value, bool) or not re.fullmatch(r"\d+", str(value)):
        raise ValueError(f"{field} 必须是非负整数")
    return int(value)


def instant(value: Any) -> str:
    value = text_field(value, "ISO 日期时间")
    return aware_instant(datetime.fromisoformat(value)).isoformat(timespec="microseconds")


def metadata(row: Row, source_id: str) -> RecordMetadata:
    return RecordMetadata(source_id, datetime.fromisoformat(row["fetched_at"]),
                          datetime.fromisoformat(row["valid_until"]))


def normalize_row(table: str, raw: Row, source_id: str | None = None) -> Row:
    if not isinstance(raw, dict):
        raise ValueError("记录必须是对象")
    fields = SOURCE_FIELDS if table == "source" else TABLE_FIELDS[table]
    unknown = set(raw) - set(fields) - set(META_FIELDS) - {"source_id"}
    if unknown:
        raise ValueError("未知字段：" + ", ".join(sorted(str(k) for k in unknown)))
    row: Row = {}
    for field in fields:
        value = raw.get(field)
        if field == "availability":
            row[field] = Availability("UNKNOWN" if value in (None, "") else value).value
        elif field in ("arrival", "departure"):
            row[field] = instant(value) if value not in (None, "") else None
        elif field in ("sequence", "origin_sequence", "destination_sequence", "minimum_minutes"):
            row[field] = integer(value, field)
        elif field == "is_simulated":
            if type(value) is bool:
                row[field] = value
            elif isinstance(value, str) and value.lower() in ("true", "false"):
                row[field] = value.lower() == "true"
            else:
                raise ValueError("is_simulated 必须明确填写 true 或 false")
        elif field == "fare":
            if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9]\d*)(?:\.\d{1,2})?", value):
                raise ValueError("fare 必须是非负人民币字符串，最多两位小数")
            row[field] = format(Decimal(value), ".2f")
        elif field == "operating_date":
            row[field] = date.fromisoformat(text_field(value, field)).isoformat()
        else:
            row[field] = text_field(value, field)
    sid = source_id or row["id"]
    if raw.get("source_id", sid) != sid:
        raise ValueError("记录来源与文件根来源不一致，禁止混合数据集")
    row.update({field: instant(raw.get(field)) for field in META_FIELDS})
    metadata(row, sid)
    return row


def parse_bundle(payload: Row) -> ImportBundle:
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise DataImportError([{"table": "file", "row": 0, "message": "schema_version 必须为整数 1"}])
    unknown = set(payload) - {"schema_version", "source", "coverage", *TABLE_FIELDS}
    issues = []
    if unknown:
        issues.append({"table": "file", "row": 0, "message": "未知数据表：" + ", ".join(sorted(unknown))})
    try:
        source = normalize_row("source", payload.get("source", {}))
    except (ValueError, TypeError) as error:
        raise DataImportError([{"table": "source", "row": 1, "message": str(error)}]) from error
    tables: dict[str, list[Row]] = {}
    for table in TABLE_FIELDS:
        records = payload.get(table, [])
        if not isinstance(records, list):
            issues.append({"table": table, "row": 0, "message": "数据表必须是数组"})
            continue
        tables[table] = []
        for index, raw in enumerate(records, 1):
            try:
                tables[table].append(normalize_row(table, raw, source["id"]))
            except (ValueError, TypeError) as error:
                issues.append({"table": table, "row": index, "message": str(error)})
    coverage = None
    if "coverage" in payload:
        try:
            coverage = normalize_coverage(payload["coverage"], source["id"])
        except (ValueError, TypeError) as error:
            issues.append({"table": "coverage", "row": 1, "message": str(error)})
    if issues:
        raise DataImportError(issues)
    return ImportBundle(source, tables, coverage)


def load_bundle(path: str | Path) -> ImportBundle:
    path = Path(path)

    def unique_object(pairs: list[tuple[str, Any]]) -> Row:
        result: Row = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"JSON 对象字段重复：{key}")
            result[key] = value
        return result

    def read_csv(csv_path: Path) -> list[Row]:
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            fields = reader.fieldnames
            if not fields or any(not f for f in fields) or len(fields) != len(set(fields)):
                raise ValueError(f"{csv_path.name} 缺少表头或含重复/空列名")
            return list(reader)

    try:
        if path.is_dir():
            payload: Row = {"schema_version": 1}
            sources = read_csv(path / "source.csv")
            if len(sources) != 1:
                raise ValueError("source.csv 必须恰好有一条来源记录")
            payload["source"] = sources[0]
            coverage_path = path / "coverage.json"
            if coverage_path.exists():
                payload["coverage"] = json.loads(coverage_path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
            for table in TABLE_FIELDS:
                csv_path = path / f"{table}.csv"
                if csv_path.exists():
                    payload[table] = read_csv(csv_path)
            unexpected = {p.name for p in path.glob("*.csv")} - {"source.csv", *(f"{t}.csv" for t in TABLE_FIELDS)}
            if unexpected:
                raise ValueError("未知 CSV 表：" + ", ".join(sorted(unexpected)))
        else:
            payload = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
        return parse_bundle(payload)
    except DataImportError:
        raise
    except (OSError, ValueError, csv.Error, UnicodeError) as error:
        raise DataImportError([{"table": "file", "row": 0, "message": str(error)}]) from error


def validate_dataset(bundle: ImportBundle) -> None:
    """Validate the merged source snapshot, not just rows in the update file."""
    tables = bundle.tables
    stations = {r["id"]: Station(r["id"], r["name"], r["city"]) for r in tables["stations"]}
    runs = {r["id"]: r for r in tables["runs"]}
    stops: dict[str, list[Row]] = {rid: [] for rid in runs}
    for stop in tables["stops"]:
        if stop["run_id"] not in runs or stop["station_id"] not in stations:
            raise ValueError("停站记录引用了未知运行或车站")
        stops[stop["run_id"]].append(stop)
    for run_id, group in stops.items():
        group.sort(key=lambda r: r["sequence"])
        if len(group) < 2 or [s["sequence"] for s in group] != list(range(len(group))):
            raise ValueError(f"运行 {run_id} 必须至少有两站，序号从 0 连续排列")
        for index, stop in enumerate(group):
            arrival, departure = stop["arrival"], stop["departure"]
            if index and not arrival or index < len(group) - 1 and not departure:
                raise ValueError(f"运行 {run_id} 缺少必要的到发时间")
            if arrival and departure and departure < arrival:
                raise ValueError(f"运行 {run_id} 同站发车早于到达")
            if index and arrival <= group[index - 1]["departure"]:
                raise ValueError(f"运行 {run_id} 到站时间不晚于上一站发车；跨日须填写正确日期")
        if group[0]["departure"][:10] != runs[run_id]["operating_date"]:
            raise ValueError(f"运行 {run_id} 首次发车日期与 operating_date 不符")
    for offer in tables["offers"]:
        group = stops.get(offer["run_id"], [])
        first, last = offer["origin_sequence"], offer["destination_sequence"]
        if not 0 <= first < last < len(group):
            raise ValueError(f"票价 {offer['id']} 引用无效上下车区间")
        if group[first]["station_id"] == group[last]["station_id"]:
            raise ValueError(f"票价 {offer['id']} 上下车站相同")
    for row in tables["transfers"]:
        rule = TransferRule(row["from_station_id"], row["to_station_id"], row["minimum_minutes"])
        if rule.from_station_id not in stations or rule.to_station_id not in stations:
            raise ValueError("换乘规则引用未知车站")
        if stations[rule.from_station_id].city != stations[rule.to_station_id].city:
            raise ValueError("只支持同城跨站换乘规则")
