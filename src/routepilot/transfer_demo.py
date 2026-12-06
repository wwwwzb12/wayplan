"""Clearly SYNTHETIC dated offers, no credential reads or network transport."""

from datetime import datetime, time, timedelta
from decimal import Decimal

from .models import CHINA_TZ, SearchRequest
from .ondemand import IntervalQuery
from .provenance import Availability
from .real_data.contracts import (DataNature, ObservationIdentity, ObservationStamp, StandardIntervalBatch, StandardOffer)
from .real_data.single_interval import IntervalObservation
from .repository import DataSource
from .transfer_candidates import CandidateTopology

# A declared synthetic DAILY timetable, not a copy of any real train.
DEMO_ROWS = (
    ("SYNTH-DIRECT", "CSQ", "BJP", "09:00", "14:00", 0, "650"),
    ("SYNTH-CW", "CSQ", "WHN", "08:00", "10:00", 0, "100"),
    ("SYNTH-WB", "WHN", "BJP", "10:40", "15:00", 0, "320"),
    ("SYNTH-CZ", "CSQ", "ZZF", "08:30", "12:00", 0, "200"),
    ("SYNTH-ZB", "ZZF", "BJP", "12:40", "16:00", 0, "180"),
    ("SYNTH-WZ", "WHN", "ZZF", "10:30", "12:00", 0, "60"),
)
DEMO_SOURCE = DataSource("自动中转合成测试网络", True, "全部车次、时间、票价、余票均为合成测试数据",
                         "routepilot-transfer-demo-v1")


class TransferDemoProvider:
    provider_id = "transfer-demo"
    source = DEMO_SOURCE
    requests_attempted = 0

    def __init__(self, topology: CandidateTopology, clock=None, rows=DEMO_ROWS,
                 availability: Availability = Availability.AVAILABLE) -> None:
        self.topology, self.rows, self.availability = topology, rows, availability
        self.clock = clock or (lambda: datetime.now(CHINA_TZ))

    async def query_interval(self, request: SearchRequest) -> IntervalObservation:
        query = IntervalQuery(request.origin_city, request.destination_city, request.departure_date)
        stations = {s.id.removeprefix("juhe:"): s for s in self.topology.stations}
        offers = []
        for code, a, b, dep, arr, days, cost in self.rows:
            origin, destination = stations[a], stations[b]
            if (origin.city, destination.city) != (query.origin_city, query.destination_city):
                continue
            departure = datetime.combine(query.departure_date, time.fromisoformat(dep), CHINA_TZ)
            arrival = datetime.combine(query.departure_date + timedelta(days=days), time.fromisoformat(arr), CHINA_TZ)
            oid = f"{code}:{a}:{b}:{query.departure_date}:SYNTH-SEAT"
            offers.append(StandardOffer(oid, f"{code}:{query.departure_date}", code, query.departure_date,
                origin, destination, departure, arrival, "合成测试席别", Decimal(cost), self.availability))
        at = self.clock()
        stamp = ObservationStamp(at, at + timedelta(minutes=5), at)
        batch = StandardIntervalBatch(ObservationIdentity(self.source.id or "", DataNature.SYNTHETIC,
            "synthetic:" + query.key, True), query, stamp, stamp, stamp, tuple(offers))
        return IntervalObservation(batch, (), (), False, self.topology.stations)
