"""Offline SYNTHETIC adapter for our OWN contract, never a supplier response."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path

from routepilot.models import CHINA_TZ, Station
from routepilot.ondemand import AcquisitionConfig, ProviderPolicy
from routepilot.provenance import Availability
from routepilot.real_data.config import RealProviderConfig
from routepilot.real_data.contracts import (Audience, AuthorizationGrant, AuthorizationStatus,
    DataNature, ObservationIdentity, ObservationStamp, StandardIntervalBatch, StandardOffer, StandardTopology)
from routepilot.real_data.provider import PreparedRealRailProvider
from routepilot.real_data.service import RealRailPlanningService
from routepilot.topology import NetworkTopology

AT = datetime(2026, 10, 19, 12, tzinfo=CHINA_TZ)
DAY = date(2026, 11, 1)
FIXTURE = Path(__file__).parent / "fixtures/real_contract_synthetic.json"
KEY_VARIABLE = "ROUTEPILOT_TEST_ONLY_SYNTHETIC_KEY"


class SyntheticContractAdapter:
    mapping_version = "synthetic-internal-v1"
    mapping_evidence = "tests/fixtures/real_contract_synthetic.json; INTERNAL STANDARD ONLY"
    synthetic_only = True

    def __init__(self, clock=lambda: AT):
        self.clock, self.calls = clock, []
        self.data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        assert self.data["data_nature"] == "SYNTHETIC"
        self.stations = {r["id"]: Station(**r) for r in self.data["stations"]}

    def identity(self, response):
        return ObservationIdentity(self.data["supplier_id"], DataNature.SYNTHETIC, "SYNTHETIC-" + response, True)

    def stamp(self):
        return ObservationStamp(self.clock(), self.clock() + timedelta(hours=1), self.clock())

    async def fetch_topology(self, config, credential):
        self.calls.append("topology")
        return StandardTopology(self.identity("topology"), self.stamp(), NetworkTopology(
            tuple(s.city for s in self.stations.values()), tuple(tuple(e) for e in self.data["edges"]),
            DAY, DAY + timedelta(days=5), True, "SYNTHETIC-v1"), tuple(self.stations.values()))

    async def fetch_interval(self, config, credential, query):
        self.calls.append(query.key)
        offers = []
        for code, a, b, dep, arr, fare in self.data["offers"]:
            row = StandardOffer(code + "-offer", code + "-run", code, DAY,
                self.stations[a], self.stations[b], datetime.fromisoformat(dep), datetime.fromisoformat(arr),
                "合成测试席别", Decimal(fare), Availability.AVAILABLE)
            if (row.origin.city, row.destination.city, row.departure.date()) == (
                    query.origin_city, query.destination_city, query.departure_date):
                offers.append(row)
        stamp = self.stamp()
        return StandardIntervalBatch(self.identity(query.key), query, stamp, stamp, stamp, tuple(offers))


def config(**acquisition_changes):
    return RealProviderConfig("synthetic-contract-v1", "https://example.invalid/NO-NETWORK", KEY_VARIABLE,
                              ProviderPolicy(1000, 4, "SYNTHETIC TEST ONLY"),
                              replace(AcquisitionConfig(), **acquisition_changes))


def grant(**changes):
    return replace(AuthorizationGrant("synthetic-contract-v1", AuthorizationStatus.SYNTHETIC_TEST_ONLY,
        "SYNTHETIC-NOT-AN-AUTHORIZATION", AT - timedelta(days=1), AT + timedelta(hours=2),
        ("长沙", "武汉", "郑州", "北京"), DAY, DAY + timedelta(days=6),
        ("query", "route_planning", "cache", *(a.value for a in Audience)), 1000, 4), **changes)


def provider(adapter=None, clock=lambda: AT, cfg=None, permission=None, audience=Audience.API):
    return PreparedRealRailProvider(cfg or config(), permission or grant(), adapter or SyntheticContractAdapter(clock),
                                   audience=audience, synthetic_fixture=True, clock=clock)


def service(path, adapter=None, clock=lambda: AT, cfg=None, permission=None):
    return RealRailPlanningService(lambda audience: provider(adapter, clock, cfg, permission, audience), path)
