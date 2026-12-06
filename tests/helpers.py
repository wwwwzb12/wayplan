from datetime import date, datetime, time, timedelta
from decimal import Decimal

from routepilot.models import CHINA_TZ, SearchRequest, Station, TrainService
from routepilot.repository import DataSource, InMemoryRepository, Timetable

DAY = date(2026, 10, 18)
SOURCE = DataSource("TEST MOCK", True, "Synthetic test timetable")


def dt(clock: str, day: int = 0) -> datetime:
    return datetime.combine(DAY + timedelta(days=day), time.fromisoformat(clock), CHINA_TZ)


def train(sid, origin, destination, departure, arrival, fare,
          *, run=None, sequence=0, departure_day=0, arrival_day=0, code=None):
    return TrainService(sid, run or sid, code or run or sid, sequence, origin, destination,
                        dt(departure, departure_day), dt(arrival, arrival_day), Decimal(str(fare)))


def repository(services, rules=(), stations=None):
    if stations is None:
        ids = sorted({sid for s in services for sid in (s.origin_station_id, s.destination_station_id)})
        stations = [Station(sid, sid, sid[0].upper()) for sid in ids]
    return InMemoryRepository(Timetable(tuple(stations), tuple(services), tuple(rules), SOURCE))


def request(**changes):
    values = dict(origin_city="A", destination_city="D", departure_date=DAY)
    values.update(changes)
    return SearchRequest(**values)
