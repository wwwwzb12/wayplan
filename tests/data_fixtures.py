"""Synthetic local-import fixtures only; no real timetable or authorization."""

from datetime import datetime

from routepilot.models import CHINA_TZ

AS_OF = datetime(2026, 10, 17, 12, tzinfo=CHINA_TZ)
META = {"fetched_at": "2026-10-17T10:00:00+08:00", "valid_until": "2026-10-20T00:00:00+08:00"}


def dataset():
    def row(**fields):
        return fields | META

    return {
        "schema_version": 1,
        "source": row(id="sample-mock", name="导入演示（全部模拟）", is_simulated=True,
                      description="仅用于本地导入测试，车次票价余票均虚构", reference="local:synthetic-fixture",
                      authorization_note="自主构造的模拟测试数据；不代表已取得真实数据授权"),
        "stations": [row(id=s, name=s, city=city) for s, city in (("a", "A"), ("b", "B"), ("c", "C"))],
        "runs": [row(id="r1", train_code="MOCK-IMPORT-1", operating_date="2026-10-18")],
        "stops": [
            row(run_id="r1", sequence=0, station_id="a", arrival=None, departure="2026-10-18T23:00:00+08:00"),
            row(run_id="r1", sequence=1, station_id="b", arrival="2026-10-19T01:00:00+08:00",
                departure="2026-10-19T01:05:00+08:00"),
            row(run_id="r1", sequence=2, station_id="c", arrival="2026-10-19T03:00:00+08:00", departure=None),
        ],
        "offers": [row(id=oid, run_id="r1", origin_sequence=first, destination_sequence=last,
                       seat_class="二等座", fare=fare, availability="AVAILABLE")
                   for oid, first, last, fare in (("ab", 0, 1, "10.00"), ("bc", 1, 2, "15.00"), ("ac", 0, 2, "20.00"))],
        "transfers": [],
    }
