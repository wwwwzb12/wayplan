"""Transactional SQLite storage and the imported-data DataProvider."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
import json
from typing import Callable, Iterator, Literal

from .importing import (
    ImportBundle, KEY_FIELDS, Row, TABLE_FIELDS,
    DataImportError, metadata, normalize_coverage, parse_bundle, validate_dataset,
)
from .models import Station, TrainService, TransferRule
from .models_time import CHINA_TZ
from .provenance import Availability, TicketInfo, aware_instant
from .repository import DataSource, Timetable

ConflictPolicy = Literal["error", "update", "ignore"]
SCHEMA_VERSION = 1


@dataclass
class ImportReport:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    ignored: int = 0
    stale_ignored: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def _schema() -> str:
    meta = "fetched_at TEXT NOT NULL, valid_until TEXT NOT NULL"
    source_fk = "FOREIGN KEY(source_id) REFERENCES sources(id)"
    return f"""
    CREATE TABLE IF NOT EXISTS sources (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, is_simulated INTEGER NOT NULL CHECK(is_simulated IN (0,1)),
        description TEXT NOT NULL, reference TEXT NOT NULL, authorization_note TEXT NOT NULL, {meta});
    CREATE TABLE IF NOT EXISTS stations (
        source_id TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, city TEXT NOT NULL, {meta},
        PRIMARY KEY(source_id,id), {source_fk});
    CREATE TABLE IF NOT EXISTS runs (
        source_id TEXT NOT NULL, id TEXT NOT NULL, train_code TEXT NOT NULL, operating_date TEXT NOT NULL, {meta},
        PRIMARY KEY(source_id,id), {source_fk});
    CREATE TABLE IF NOT EXISTS stops (
        source_id TEXT NOT NULL, run_id TEXT NOT NULL, sequence INTEGER NOT NULL CHECK(sequence>=0),
        station_id TEXT NOT NULL, arrival TEXT, departure TEXT, {meta},
        PRIMARY KEY(source_id,run_id,sequence), {source_fk},
        FOREIGN KEY(source_id,run_id) REFERENCES runs(source_id,id),
        FOREIGN KEY(source_id,station_id) REFERENCES stations(source_id,id));
    CREATE TABLE IF NOT EXISTS offers (
        source_id TEXT NOT NULL, id TEXT NOT NULL, run_id TEXT NOT NULL, origin_sequence INTEGER NOT NULL,
        destination_sequence INTEGER NOT NULL, seat_class TEXT NOT NULL, fare TEXT NOT NULL,
        availability TEXT NOT NULL CHECK(availability IN ('AVAILABLE','UNAVAILABLE','UNKNOWN')), {meta},
        PRIMARY KEY(source_id,id), UNIQUE(source_id,run_id,origin_sequence,destination_sequence,seat_class),
        CHECK(destination_sequence>origin_sequence), {source_fk},
        FOREIGN KEY(source_id,run_id,origin_sequence) REFERENCES stops(source_id,run_id,sequence),
        FOREIGN KEY(source_id,run_id,destination_sequence) REFERENCES stops(source_id,run_id,sequence));
    CREATE TABLE IF NOT EXISTS transfers (
        source_id TEXT NOT NULL, from_station_id TEXT NOT NULL, to_station_id TEXT NOT NULL,
        minimum_minutes INTEGER NOT NULL CHECK(minimum_minutes>=0), {meta},
        PRIMARY KEY(source_id,from_station_id,to_station_id), {source_fk},
        FOREIGN KEY(source_id,from_station_id) REFERENCES stations(source_id,id),
        FOREIGN KEY(source_id,to_station_id) REFERENCES stations(source_id,id));
    CREATE TABLE IF NOT EXISTS source_coverage (
        source_id TEXT PRIMARY KEY, payload TEXT NOT NULL,
        fetched_at TEXT NOT NULL, valid_until TEXT NOT NULL, {source_fk});
    CREATE INDEX IF NOT EXISTS idx_runs_date ON runs(source_id,operating_date);
    CREATE INDEX IF NOT EXISTS idx_stops_departure ON stops(source_id,departure);
    CREATE INDEX IF NOT EXISTS idx_offers_run ON offers(source_id,run_id);
    """


class SQLiteStore:
    def __init__(self, path: str | Path, *, create: bool = True) -> None:
        self.path = Path(path)
        if not create and not self.path.is_file():
            raise ValueError(f"数据库不存在：{self.path}")
        with self.connect() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, SCHEMA_VERSION) or not create and version != SCHEMA_VERSION:
                raise ValueError(f"不支持的数据库 schema 版本：{version}")
            if create:
                connection.executescript(_schema())
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _load(connection: sqlite3.Connection, source_id: str) -> ImportBundle:
        record = connection.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        if record is None:
            raise ValueError(f"数据库中没有来源：{source_id}")
        source = dict(record)
        source["is_simulated"] = bool(source["is_simulated"])
        tables = {table: [dict(row) for row in connection.execute(
            f"SELECT * FROM {table} WHERE source_id=?", (source_id,))] for table in TABLE_FIELDS}
        # Older schema-v1 stores remain readable before their next import adds
        # the optional table; missing coverage is explicitly unverified.
        exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_coverage'").fetchone()
        record = connection.execute("SELECT payload FROM source_coverage WHERE source_id=?", (source_id,)).fetchone() if exists else None
        coverage = normalize_coverage(json.loads(record["payload"]), source_id) if record else None
        return ImportBundle(source, tables, coverage)

    def load(self, source_id: str) -> ImportBundle:
        with self.connect() as connection:
            connection.execute("BEGIN")  # One consistent read snapshot across all tables.
            bundle = self._load(connection, source_id)
            validate_dataset(bundle)
            return bundle

    def import_bundle(self, bundle: ImportBundle, *, on_conflict: ConflictPolicy = "error") -> ImportReport:
        if on_conflict not in ("error", "update", "ignore"):
            raise ValueError("on_conflict 必须是 error、update 或 ignore")
        # API implementers receive exactly the same normalization as file input.
        bundle = parse_bundle({"schema_version": 1, "source": bundle.source, **bundle.tables,
                               **({"coverage": bundle.coverage} if bundle.coverage is not None else {})})
        source_id = bundle.source["id"]
        report = ImportReport()
        table = "source"
        index = 1
        try:
            with self.connect() as connection:
                # One write transaction covers every row and merged validation.
                connection.execute("BEGIN IMMEDIATE")
                all_rows = {"source": [bundle.source], **bundle.tables}
                for table, rows in all_rows.items():
                    sql_table = "sources" if table == "source" else table
                    for index, raw in enumerate(rows, 1):
                        row = dict(raw)
                        if table != "source":
                            row["source_id"] = source_id
                        keys = ("id",) if table == "source" else ("source_id", *KEY_FIELDS[table])
                        where = " AND ".join(f"{key}=?" for key in keys)
                        key_values = tuple(row[key] for key in keys)
                        old = connection.execute(f"SELECT * FROM {sql_table} WHERE {where}", key_values).fetchone()
                        if old is None:
                            columns = tuple(row)
                            connection.execute(f"INSERT INTO {sql_table} ({','.join(columns)}) "
                                               f"VALUES ({','.join('?' for _ in columns)})", tuple(row.values()))
                            report.inserted += 1
                            continue
                        if table == "source" and bool(old["is_simulated"]) != row["is_simulated"]:
                            raise ValueError("不能修改来源的模拟/非模拟分类；请使用不同 source_id")
                        if dict(old) == row:
                            report.unchanged += 1
                        elif on_conflict == "ignore":
                            report.ignored += 1
                        elif on_conflict == "error":
                            raise ValueError(f"重复键冲突：{key_values}")
                        elif row["fetched_at"] < old["fetched_at"]:
                            report.stale_ignored += 1
                        elif row["fetched_at"] == old["fetched_at"]:
                            raise ValueError("相同获取时间却内容不同，拒绝不确定的覆盖")
                        else:
                            columns = tuple(key for key in row if key not in keys)
                            connection.execute(f"UPDATE {sql_table} SET "
                                               + ",".join(f"{key}=?" for key in columns) + f" WHERE {where}",
                                               tuple(row[key] for key in columns) + key_values)
                            report.updated += 1
                if bundle.coverage is not None:
                    table, index = "coverage", 1
                    row = bundle.coverage
                    encoded = json.dumps(row, ensure_ascii=False, sort_keys=True)
                    old = connection.execute("SELECT * FROM source_coverage WHERE source_id=?", (source_id,)).fetchone()
                    if old is None:
                        connection.execute("INSERT INTO source_coverage VALUES (?,?,?,?)",
                                           (source_id, encoded, row["fetched_at"], row["valid_until"]))
                        report.inserted += 1
                    elif old["payload"] == encoded:
                        report.unchanged += 1
                    elif on_conflict == "ignore":
                        report.ignored += 1
                    elif on_conflict == "error":
                        raise ValueError("重复 coverage 冲突")
                    elif row["fetched_at"] < old["fetched_at"]:
                        report.stale_ignored += 1
                    elif row["fetched_at"] == old["fetched_at"]:
                        raise ValueError("相同获取时间却 coverage 内容不同")
                    else:
                        connection.execute("UPDATE source_coverage SET payload=?, fetched_at=?, valid_until=? WHERE source_id=?",
                                           (encoded, row["fetched_at"], row["valid_until"], source_id))
                        report.updated += 1
                table, index = "dataset", 0
                validate_dataset(self._load(connection, source_id))
        except (ValueError, sqlite3.Error, OverflowError) as error:
            raise DataImportError([{"table": table, "row": index, "message": str(error)}]) from error
        return report

    def sources(self) -> list[Row]:
        with self.connect() as connection:
            return [dict(row) | {"is_simulated": bool(row["is_simulated"])} for row in
                    connection.execute("SELECT * FROM sources ORDER BY id")]


class SQLiteDataProvider:
    """Expose only fresh, explicitly AVAILABLE atomic boarding intervals.

    A single selected source prevents simulated and declared-real rows from
    silently mixing. No inventory or through fare is inferred from other offers.
    """

    def __init__(self, path: str | Path, source_id: str, *,
                 clock: Callable[[], datetime] | None = None) -> None:
        self.store = SQLiteStore(path, create=False)
        self.source_id = source_id
        self.clock = clock or (lambda: datetime.now(CHINA_TZ))

    def inspect(self) -> Row:
        bundle = self.store.load(self.source_id)
        at = aware_instant(self.clock())
        sid = self.source_id

        def decorate(row: Row) -> Row:
            meta = metadata(row, sid)
            return dict(row) | {"expired": at >= meta.valid_until,
                                "not_yet_valid": at < meta.fetched_at, "fresh": meta.is_fresh(at)}

        source = decorate(bundle.source)
        tables = {table: [decorate(row) for row in rows] for table, rows in bundle.tables.items()}
        stations = {s["id"]: s for s in tables["stations"]}
        runs = {r["id"]: r for r in tables["runs"]}
        stops: dict[str, list[Row]] = {}
        for stop in tables["stops"]:
            stops.setdefault(stop["run_id"], []).append(stop)
        for group in stops.values():
            group.sort(key=lambda r: r["sequence"])
        for offer in tables["offers"]:
            relevant = stops[offer["run_id"]][offer["origin_sequence"]:offer["destination_sequence"] + 1]
            dependencies = [source, runs[offer["run_id"]], offer, *relevant,
                            *(stations[s["station_id"]] for s in relevant)]
            offer["dependencies_fresh"] = all(row["fresh"] for row in dependencies)
            offer["effective_valid_until"] = min(row["valid_until"] for row in dependencies)
            offer["effective_availability"] = offer["availability"] if offer["dependencies_fresh"] else "UNKNOWN"
            offer["eligible"] = offer["effective_availability"] == "AVAILABLE"
        return {"as_of": at.isoformat(), "source": source, "tables": tables, "coverage": bundle.coverage,
                "disclaimer": "来源及授权说明由导入者声明，软件未自动核验其真实性；无订票或余票保证"}

    def get_timetable(self, departure_start: datetime, departure_end: datetime) -> Timetable:
        from decimal import Decimal

        view = self.inspect()
        source, tables = view["source"], view["tables"]
        stations = tuple(Station(s["id"], s["name"], s["city"]) for s in tables["stations"])
        station_map = {s["id"]: s for s in tables["stations"]}
        runs = {r["id"]: r for r in tables["runs"]}
        stops = {(s["run_id"], s["sequence"]): s for s in tables["stops"]}
        tickets = []
        for offer in tables["offers"]:
            if not offer["eligible"]:
                continue
            origin = stops[(offer["run_id"], offer["origin_sequence"])]
            destination = stops[(offer["run_id"], offer["destination_sequence"])]
            departure = datetime.fromisoformat(origin["departure"])
            if not departure_start <= departure <= departure_end:
                continue
            run = runs[offer["run_id"]]
            tickets.append(TrainService(
                offer["id"], run["id"], run["train_code"], offer["origin_sequence"],
                origin["station_id"], destination["station_id"], departure,
                datetime.fromisoformat(destination["arrival"]), Decimal(offer["fare"]),
                TicketInfo(offer["id"], offer["seat_class"], Availability.AVAILABLE,
                           metadata(offer, self.source_id),
                           datetime.fromisoformat(offer["effective_valid_until"]),
                           datetime.fromisoformat(view["as_of"])),
            ))
        rules = []
        blocked = []
        for rule in tables["transfers"]:
            origin, destination = rule["from_station_id"], rule["to_station_id"]
            if all(row["fresh"] for row in (source, rule, station_map[origin], station_map[destination])):
                rules.append(TransferRule(origin, destination, rule["minimum_minutes"]))
            else:
                blocked.append((origin, destination))
        offers = tables["offers"]
        expired = sum(row["expired"] for rows in tables.values() for row in rows) + source["expired"]
        future = sum(row["not_yet_valid"] for rows in tables.values() for row in rows) + source["not_yet_valid"]
        unknown = sum(o["effective_availability"] == "UNKNOWN" for o in offers)
        unavailable = sum(o["effective_availability"] == "UNAVAILABLE" for o in offers)
        notices = (view["disclaimer"],
                   f"数据检查时刻：{view['as_of']}；过期记录 {expired} 条、尚未生效记录 {future} 条；"
                   f"UNKNOWN 区间 {unknown} 条、UNAVAILABLE 区间 {unavailable} 条已排除；仅采用有效 AVAILABLE 区间",
                   "导入区间按独立票价和席别搜索；不由相邻区间推导通票，不拼接同一运行的多张区间票")
        return Timetable(stations, (), tuple(rules),
                         DataSource(source["name"], source["is_simulated"], source["description"],
                                    source["id"], source["reference"]), tuple(tickets), notices, tuple(blocked))


class SnapshotSQLiteDataProvider(SQLiteDataProvider):
    """One query's search, coverage and freshness share the same read view."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._view: Row | None = None

    def inspect(self) -> Row:
        if self._view is None:
            self._view = super().inspect()
        return self._view
