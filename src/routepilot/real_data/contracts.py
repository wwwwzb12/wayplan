"""RoutePilot's OWN typed standard. These are NOT any supplier's response fields."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
import json
import math
from pathlib import Path

from ..models import Station, TransferRule
from ..ondemand import IntervalQuery
from ..provenance import Availability, RecordMetadata, aware_instant
from ..topology import NetworkTopology
from .config import RealDataError, RealProviderConfig


class DataNature(str, Enum):
    REAL_OBSERVED = "REAL_OBSERVED"
    SYNTHETIC = "SYNTHETIC"
    UNKNOWN = "UNKNOWN"


class AuthorizationStatus(str, Enum):
    UNCONFIRMED = "UNCONFIRMED"
    APPROVED = "APPROVED"
    REVOKED = "REVOKED"
    SYNTHETIC_TEST_ONLY = "SYNTHETIC_TEST_ONLY"


class Audience(str, Enum):
    CLI = "display_cli"
    AGENT = "display_agent"
    API = "display_api"
    MINIAPP = "display_miniapp"


@dataclass(frozen=True)
class AuthorizationGrant:
    supplier_id: str
    status: AuthorizationStatus = AuthorizationStatus.UNCONFIRMED
    reference: str = ""
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    cities: tuple[str, ...] = ()
    start_date: date | None = None
    end_date: date | None = None
    purposes: tuple[str, ...] = ()
    max_qps: float = 0
    max_concurrency: int = 0

    def __post_init__(self) -> None:
        try:
            if (not isinstance(self.status, AuthorizationStatus) or not isinstance(self.reference, str)
                    or not isinstance(self.supplier_id, str) or not self.supplier_id
                    or type(self.cities) is not tuple or type(self.purposes) is not tuple
                    or any(not isinstance(v, str) or not v.strip() for v in (*self.cities, *self.purposes))
                    or len(set(self.cities)) != len(self.cities)
                    or isinstance(self.max_qps, bool) or not math.isfinite(self.max_qps) or self.max_qps < 0
                    or type(self.max_concurrency) is not int or self.max_concurrency < 0):
                raise ValueError
            for instant in (self.valid_from, self.valid_until):
                if instant is not None:
                    aware_instant(instant)
            for day in (self.start_date, self.end_date):
                if day is not None and type(day) is not date:
                    raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise RealDataError("NOT_AUTHORIZED") from None

    def check(self, config: RealProviderConfig, at: datetime, audience: Audience,
              *, synthetic: bool = False) -> None:
        expected = AuthorizationStatus.SYNTHETIC_TEST_ONLY if synthetic else AuthorizationStatus.APPROVED
        if (self.supplier_id != config.supplier_id or self.status is not expected
                or not self.reference.strip() or self.valid_from is None or self.valid_until is None
                or not aware_instant(self.valid_from) <= aware_instant(at) < aware_instant(self.valid_until)):
            raise RealDataError("NOT_AUTHORIZED")
        if not {"query", "route_planning", "cache", audience.value} <= set(self.purposes):
            raise RealDataError("PURPOSE_NOT_ALLOWED")
        if (not self.cities or self.start_date is None or self.end_date is None
                or self.start_date > self.end_date):
            raise RealDataError("SCOPE_NOT_ALLOWED")
        if config.policy.requests_per_second > self.max_qps or config.policy.max_concurrency > self.max_concurrency:
            raise RealDataError("NOT_AUTHORIZED")

    def check_query(self, query: IntervalQuery) -> None:
        if ({query.origin_city, query.destination_city} - set(self.cities)
                or self.start_date is None or self.end_date is None
                or not self.start_date <= query.departure_date <= self.end_date):
            raise RealDataError("SCOPE_NOT_ALLOWED")

    @classmethod
    def from_file(cls, path: str, supplier_id: str) -> AuthorizationGrant:
        """Human-reviewed declaration, not cryptographic or legal certification.

        Credentials in this file are forbidden; unknown fields are rejected.
        No file is read unless the caller explicitly configures its path.
        """
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError
                result[key] = value
            return result

        try:
            row = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
            allowed = {"supplier_id", "status", "reference", "valid_from", "valid_until", "cities",
                       "start_date", "end_date", "purposes", "max_qps", "max_concurrency"}
            if not isinstance(row, dict) or set(row) - allowed or row.get("supplier_id") != supplier_id:
                raise ValueError
            if (not isinstance(row.get("reference", ""), str)
                    or not isinstance(row.get("cities", []), list) or not isinstance(row.get("purposes", []), list)):
                raise ValueError
            return cls(supplier_id, AuthorizationStatus(row.get("status", "UNCONFIRMED")),
                       row.get("reference", ""),
                       datetime.fromisoformat(row["valid_from"]) if row.get("valid_from") else None,
                       datetime.fromisoformat(row["valid_until"]) if row.get("valid_until") else None,
                       tuple(row.get("cities", ())),
                       date.fromisoformat(row["start_date"]) if row.get("start_date") else None,
                       date.fromisoformat(row["end_date"]) if row.get("end_date") else None,
                       tuple(row.get("purposes", ())), row.get("max_qps", 0), row.get("max_concurrency", 0))
        except (OSError, ValueError, TypeError, KeyError):
            raise RealDataError("NOT_AUTHORIZED") from None


@dataclass(frozen=True)
class ObservationStamp:
    fetched_at: datetime
    valid_until: datetime
    observed_at: datetime | None = None

    def __post_init__(self) -> None:
        try:
            RecordMetadata("standard-validation", self.fetched_at, self.valid_until)
            if self.observed_at is not None and aware_instant(self.observed_at) > aware_instant(self.fetched_at):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise RealDataError("INVALID_STANDARD_DATA") from None


@dataclass(frozen=True)
class ObservationIdentity:
    supplier_id: str
    nature: DataNature
    response_id: str
    complete: bool

    def __post_init__(self) -> None:
        if (not isinstance(self.nature, DataNature) or type(self.complete) is not bool
                or not isinstance(self.supplier_id, str) or not self.supplier_id.strip()
                or not isinstance(self.response_id, str) or not self.response_id.strip()):
            raise RealDataError("INVALID_STANDARD_DATA")


@dataclass(frozen=True)
class StandardTopology:
    identity: ObservationIdentity
    stamp: ObservationStamp
    network: NetworkTopology
    stations: tuple[Station, ...]
    transfers: tuple[TransferRule, ...] = ()


@dataclass(frozen=True)
class StandardOffer:
    offer_id: str
    run_id: str
    train_code: str
    operating_date: date | None
    origin: Station
    destination: Station
    departure: datetime
    arrival: datetime
    seat_class: str
    fare: Decimal | None
    availability: Availability
    currency: str = "CNY"

    def __post_init__(self) -> None:
        try:
            values = (self.offer_id, self.run_id, self.train_code, self.seat_class)
            if any(not isinstance(v, str) or not v.strip() or any(c in v for c in "\r\n\x00") for v in values):
                raise ValueError
            departure, arrival = aware_instant(self.departure), aware_instant(self.arrival)
            if ((self.operating_date is not None and (type(self.operating_date) is not date or self.operating_date > departure.date()))
                    or arrival <= departure or self.origin.id == self.destination.id
                    or not isinstance(self.availability, Availability) or self.currency != "CNY"):
                raise ValueError
            if self.fare is not None:
                if not isinstance(self.fare, Decimal) or not self.fare.is_finite() or self.fare < 0:
                    raise ValueError
                exponent = self.fare.as_tuple().exponent
                if not isinstance(exponent, int) or exponent < -2:
                    raise ValueError
        except (ValueError, AttributeError, TypeError):
            raise RealDataError("INVALID_STANDARD_DATA") from None


@dataclass(frozen=True)
class StandardIntervalBatch:
    identity: ObservationIdentity
    query: IntervalQuery
    timetable: ObservationStamp
    fare: ObservationStamp
    inventory: ObservationStamp
    offers: tuple[StandardOffer, ...]

    def __post_init__(self) -> None:
        if len({r.offer_id for r in self.offers}) != len(self.offers):
            raise RealDataError("INVALID_STANDARD_DATA")
        runs: dict[str, tuple[str, date | None]] = {}
        for row in self.offers:
            if (row.origin.city != self.query.origin_city or row.destination.city != self.query.destination_city
                    or aware_instant(row.departure).date() != self.query.departure_date):
                raise RealDataError("INVALID_STANDARD_DATA")
            identity = (row.train_code, row.operating_date)
            if row.run_id in runs and runs[row.run_id] != identity:
                raise RealDataError("INVALID_STANDARD_DATA")
            runs[row.run_id] = identity
