"""EXPLICITLY SIMULATED data. No 12306, scraper, live fares or availability.

The city/station names are recognizable; all train identifiers, running times,
prices and transfer minutes below are invented solely for algorithm exercises.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from .models import CHINA_TZ, Station, TrainService, TransferRule
from .repository import DataSource, Timetable, TimetableRepository

MOCK_SOURCE = DataSource(
    "RoutePilot MOCK / 全部模拟数据", True,
    "全部车次、运行时刻、区间票价及换乘时间均为合成示例；未接入12306，不含真实余票。",
)

CITY_STATIONS = (
    ("北京", (("BJN", "北京南"), ("BJX", "北京西"))),
    ("天津", (("TJN", "天津南"), ("TJ", "天津"))),
    ("石家庄", (("SJZ", "石家庄"),)),
    ("太原", (("TYN", "太原南"),)),
    ("济南", (("JNX", "济南西"), ("JN", "济南"))),
    ("青岛", (("QDB", "青岛北"),)),
    ("郑州", (("ZZD", "郑州东"), ("ZZ", "郑州"))),
    ("西安", (("XAB", "西安北"),)),
    ("武汉", (("WH", "武汉"), ("HK", "汉口"))),
    ("长沙", (("CSN", "长沙南"),)),
    ("南京", (("NJN", "南京南"), ("NJ", "南京"))),
    ("合肥", (("HFN", "合肥南"),)),
    ("上海", (("SHHQ", "上海虹桥"), ("SH", "上海"))),
    ("杭州", (("HZD", "杭州东"), ("HZ", "杭州"))),
    ("宁波", (("NB", "宁波"),)),
    ("南昌", (("NCX", "南昌西"),)),
    ("福州", (("FZN", "福州南"),)),
    ("厦门", (("XMB", "厦门北"),)),
    ("广州", (("GZN", "广州南"), ("GZ", "广州"))),
    ("深圳", (("SZB", "深圳北"),)),
    ("南宁", (("NND", "南宁东"),)),
    ("贵阳", (("GYB", "贵阳北"),)),
    ("昆明", (("KMN", "昆明南"),)),
    ("重庆", (("CQX", "重庆西"), ("CQB", "重庆北"))),
    ("成都", (("CDD", "成都东"),)),
    ("兰州", (("LZX", "兰州西"),)),
    ("西宁", (("XN", "西宁"),)),
    ("哈尔滨", (("HEBX", "哈尔滨西"),)),
    ("长春", (("CCX", "长春西"),)),
    ("沈阳", (("SYB", "沈阳北"),)),
    ("乌鲁木齐", (("WLMQ", "乌鲁木齐"),)),
    ("呼和浩特", (("HHHTD", "呼和浩特东"),)),
)

# Invented corridor durations (minutes), used in BOTH directions.
CORRIDORS = (
    ("BJN", "TJN", 45), ("BJX", "SJZ", 100), ("SJZ", "TYN", 85),
    ("SJZ", "ZZD", 120), ("TJN", "JNX", 100), ("JNX", "QDB", 150),
    ("JNX", "ZZD", 150), ("ZZD", "XAB", 140), ("ZZD", "WH", 135),
    ("JNX", "NJN", 190), ("NJN", "SHHQ", 95), ("NJN", "HFN", 65),
    ("HFN", "WH", 120), ("SHHQ", "HZD", 55), ("HZD", "NB", 65),
    ("WH", "CSN", 100), ("WH", "NCX", 150), ("NCX", "FZN", 150),
    ("FZN", "XMB", 85), ("XMB", "SZB", 175), ("CSN", "GZN", 160),
    ("GZN", "SZB", 40), ("GZN", "NND", 190), ("CSN", "GYB", 180),
    ("GYB", "KMN", 150), ("GYB", "CQX", 125), ("CQX", "CDD", 100),
    ("XAB", "CDD", 230), ("XAB", "LZX", 180), ("LZX", "XN", 75),
    ("LZX", "WLMQ", 720), ("BJN", "SYB", 240), ("SYB", "CCX", 100),
    ("CCX", "HEBX", 95), ("BJX", "HHHTD", 180),
)

# Explicitly invented northbound coverage, generated on EVERY requested day.
# Fields: code, consecutive stops, first departure (minutes after midnight),
# running durations, additive mock fares. These are NOT real 12306 services.
# Known examples: direct 480 CNY / 390 min; via Wuhan 360 / 400 with a 30-min
# connection; via Wuhan+Zhengzhou 280 / 495 with 35- and 30-min connections.
NORTHBOUND_MOCK_SERVICES = (
    ("MOCK-NORTH-CS-BJ-D", ("CSN", "BJX"), 480, (390,), (480,)),
    ("MOCK-NORTH-CS-WH", ("CSN", "WH"), 480, (100,), (80,)),
    ("MOCK-NORTH-WH-BJ", ("WH", "BJX"), 610, (270,), (280,)),
    ("MOCK-NORTH-WH-ZZ", ("WH", "ZZD"), 615, (150,), (90,)),
    ("MOCK-NORTH-ZZ-BJ", ("ZZD", "BJX"), 795, (180,), (110,)),
)


def _run(day: date, code: str, stops: tuple[str, ...], departure_minutes: int,
         durations: tuple[int, ...], fares: tuple[int, ...], dwell: int = 5) -> list[TrainService]:
    run_id = f"{day.isoformat()}:{code}"
    instant = datetime.combine(day, time(), CHINA_TZ) + timedelta(minutes=departure_minutes)
    services = []
    for sequence, (origin, destination, duration, fare) in enumerate(
        zip(stops, stops[1:], durations, fares)
    ):
        arrival = instant + timedelta(minutes=duration)
        services.append(TrainService(
            id=f"{run_id}:{sequence}", run_id=run_id, train_code=code, sequence=sequence,
            origin_station_id=origin, destination_station_id=destination,
            departure=instant, arrival=arrival, fare=Decimal(fare).quantize(Decimal("0.01")),
        ))
        instant = arrival + timedelta(minutes=dwell)
    return services


def build_mock_timetable(start_date: date, days: int = 4) -> Timetable:
    """Build deterministic daily synthetic runs, including overnight runs."""
    if days <= 0:
        raise ValueError("模拟天数必须大于零")
    stations = tuple(Station(sid, name, city)
                     for city, group in CITY_STATIONS for sid, name in group)
    rules = []
    for _, group in CITY_STATIONS:
        for left, _ in group:
            for right, _ in group:
                if left != right:
                    rules.append(TransferRule(left, right, 60))
    services = []
    for offset in range(days):
        day = start_date + timedelta(days=offset)
        # Curated examples ensure the CLI exposes distinct useful tradeoffs.
        examples = (
            ("MOCK-FAST", ("BJN", "SHHQ"), 480, (270,), (600,)),
            ("MOCK-SLOW", ("BJX", "SH"), 360, (840,), (350,)),
            ("MOCK-BJ-JN", ("BJN", "JNX"), 480, (120,), (90,)),
            ("MOCK-JN-SH", ("JNX", "SHHQ"), 630, (210,), (110,)),
            ("MOCK-BJ-ZZ", ("BJX", "ZZD"), 420, (180,), (50,)),
            ("MOCK-ZZ-NJ", ("ZZD", "NJN"), 630, (180,), (40,)),
            ("MOCK-NJ-SH", ("NJN", "SHHQ"), 840, (120,), (40,)),
            ("MOCK-THROUGH", ("BJN", "TJN", "JNX", "NJN", "SHHQ"),
             540, (45, 100, 190, 95), (30, 60, 100, 60)),
            ("MOCK-NIGHT", ("BJX", "ZZ"), 1380, (240,), (70,)),
            ("MOCK-CROSS", ("ZZD", "SHHQ"), 270, (300,), (100,)),
        )
        for code, stops, minute, durations, fares in (*examples, *NORTHBOUND_MOCK_SERVICES):
            services.extend(_run(day, code, stops, minute, durations, fares))
        for index, (left, right, duration) in enumerate(CORRIDORS):
            for direction, stops in enumerate(((left, right), (right, left))):
                for slot, base in enumerate((390, 690, 990, 1320)):
                    minute = base + (index * 17 + direction * 23) % 75
                    fare = max(15, duration // (2 if slot < 2 else 3))
                    code = f"MOCK-C{index:02d}-{direction}-{slot}"
                    services.extend(_run(day, code, stops, minute, (duration,), (fare,)))
    return Timetable(stations, tuple(services), tuple(rules), MOCK_SOURCE)


class MockTimetableRepository(TimetableRepository):
    """Generate enough dated mock runs for each requested search horizon."""

    def get_timetable(self, departure_start: datetime, departure_end: datetime) -> Timetable:
        # Include the preceding local day: one run can cross midnight BEFORE
        # reaching its second boarding segment, which must remain boardable.
        first = departure_start.astimezone(CHINA_TZ).date() - timedelta(days=1)
        last = departure_end.astimezone(CHINA_TZ).date()
        timetable = build_mock_timetable(first, (last - first).days + 1)
        return Timetable(timetable.stations,
                         tuple(s for s in timetable.services
                               if departure_start <= s.departure <= departure_end),
                         timetable.transfer_rules, timetable.source)
