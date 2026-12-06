"""Invented fixtures ONLY. Even declared-real branch tests are not real trains.

is_simulated=False deliberately exercises importer-declared source handling;
the description/reference clearly disclose synthetic tests. Never ship this as
an actual authorized timetable or assert it proves real railway availability.
"""

import csv
import json
from pathlib import Path

from tests.data_fixtures import META


def pilot_dataset(*, declared_real=False, completeness="PARTIAL"):
    def row(**values):
        return values | META

    run_specs = [("r1", "cs", "wh", "08:00", "09:00", "80.00"),
                 ("r2", "wh", "zz", "09:30", "10:30", "90.00"),
                 ("r3", "zz", "bj", "11:00", "12:30", "110.00"),
                 ("r4", "cs", "bj", "08:00", "13:00", "600.00")]
    payload = {"schema_version": 1,
               "source": row(id="test-declared-external" if declared_real else "pilot-synthetic",
                             name="虚构自动化测试夹具（非真实铁路数据）", is_simulated=not declared_real,
                             description="所有记录虚构，false仅验证来源声明分支，不是已核验的真实车次",
                             reference="test-only:synthetic-pilot", authorization_note="自主构造测试；未获得或声称真实数据授权"),
               "stations": [row(id=sid, name=name, city=city) for sid, name, city in
                            (("cs", "长沙南", "长沙"), ("wh", "武汉", "武汉"),
                             ("zz", "郑州东", "郑州"), ("bj", "北京西", "北京"))],
               "runs": [], "stops": [], "offers": [], "transfers": []}
    for rid, origin, destination, departure, arrival, fare in run_specs:
        payload["runs"].append(row(id=rid, train_code="TEST-SYNTHETIC-" + rid, operating_date="2026-10-18"))
        payload["stops"] += [row(run_id=rid, sequence=0, station_id=origin, arrival=None,
                                 departure="2026-10-18T" + departure + ":00+08:00"),
                              row(run_id=rid, sequence=1, station_id=destination,
                                  arrival="2026-10-18T" + arrival + ":00+08:00", departure=None)]
        payload["offers"].append(row(id=rid + "-ticket", run_id=rid, origin_sequence=0,
                                     destination_sequence=1, seat_class="测试席别", fare=fare, availability="AVAILABLE"))
    payload["coverage"] = dict(cities=["长沙", "武汉", "郑州", "北京"], start_date="2026-10-18", end_date="2026-10-21",
                                completeness=completeness, basis="仅虚构夹具的有限范围声明，不是真实铁路覆盖证据",
                                reference="test-only:fixture-coverage", **META)
    return payload


def write_csv_bundle(path: Path, payload):
    path.mkdir(parents=True, exist_ok=True)
    for table, rows in {"source": [payload["source"]], **{k: v for k, v in payload.items() if isinstance(v, list)}}.items():
        if not rows:
            continue
        with (path / f"{table}.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    if "coverage" in payload:
        (path / "coverage.json").write_text(json.dumps(payload["coverage"], ensure_ascii=False), encoding="utf-8")
