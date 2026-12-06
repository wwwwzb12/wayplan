"""Small verified seed, NOT a complete city/station list and never a mock map."""

from __future__ import annotations

from pathlib import Path

from ..models import Station
from .single_interval import RailQueryError

CATALOG_URL = "https://juhe.oss-cn-hangzhou.aliyuncs.com/api_file/817/all_train_stations.json"
# Station facts checked in the public file linked by ID817 on 2026-10-19.
# Deliberately no timetable/fares stored here. No suffix-based city guessing.
SEED = (("CSQ", "长沙", "长沙"), ("CWQ", "长沙南", "长沙"), ("RXQ", "长沙西", "长沙"),
        ("QDK", "青岛", "青岛"), ("QHK", "青岛北", "青岛"), ("QUK", "青岛西", "青岛"),
        ("HQK", "红岛", "青岛"), ("CEK", "城阳", "青岛"))


class JuheStationCatalog:
    def __init__(self, rows=SEED) -> None:
        self.by_code: dict[str, Station] = {}
        try:
            for code, name, city in rows:
                if not all(isinstance(v, str) and v.strip() == v and v for v in (code, name, city)):
                    raise ValueError
                if code in self.by_code:
                    raise ValueError
                self.by_code[code] = Station("juhe:" + code, name, city)
        except (ValueError, TypeError):
            raise RailQueryError("STATION_MAPPING_MISSING") from None

    @classmethod
    def from_file(cls, path: str) -> JuheStationCatalog:
        # Explicit operator-supplied static catalog; never downloaded at query time.
        from .rail_http import strict_json
        try:
            data = strict_json(Path(path).read_text(encoding="utf-8-sig"))
            return cls((r["station_code"], r["station_name"], r["station_city"]) for r in data.values())
        except Exception:
            raise RailQueryError("STATION_MAPPING_MISSING") from None

    def resolve(self, code: str, name: str) -> Station:
        station = self.by_code.get(code)
        if station is None or station.name != name:
            raise RailQueryError("STATION_MAPPING_MISSING")
        return station

    def knows_city(self, city: str) -> bool:
        return any(s.city == city for s in self.by_code.values())

    def summary(self) -> dict[str, str | int]:
        return {"source": CATALOG_URL, "records": len(self.by_code), "scope": "LOCAL_CATALOG_NOT_PROOF_OF_CITY_QUERY_COVERAGE"}
