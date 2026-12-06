"""Standard-to-engine bridge, with no HTTP implementation or vendor fields."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import date, datetime, timedelta
import json
from typing import Any, Callable, Protocol

from ..models import CHINA_TZ
from ..ondemand import DataBatch, IntervalQuery, OnDemandDataProvider, ProviderPolicy, _validate
from ..provenance import Availability, aware_instant
from ..repository import DataSource
from .adapters import SupplierAdapter
from .config import EnvironmentCredential, RealDataError, RealProviderConfig
from .contracts import (Audience, AuthorizationGrant, DataNature, ObservationIdentity,
                        ObservationStamp, StandardIntervalBatch, StandardTopology)


class RealRailDataProvider(OnDemandDataProvider, Protocol):
    config: RealProviderConfig
    grant: AuthorizationGrant
    audience: Audience

    def check_access(self, query: IntervalQuery | None = None) -> None: ...
    async def aclose(self) -> None: ...


class PreparedRealRailProvider:
    def __init__(self, config: RealProviderConfig, grant: AuthorizationGrant, adapter: SupplierAdapter,
                 *, audience: Audience = Audience.API, synthetic_fixture: bool = False,
                 clock: Callable[[], datetime] | None = None) -> None:
        self.config, self.grant, self.adapter, self.audience = config, grant, adapter, audience
        self.synthetic_fixture = synthetic_fixture  # Python injection only; never enabled by environment/JSON
        self.clock = clock or (lambda: datetime.now(CHINA_TZ))
        self.credential = EnvironmentCredential(config.key_env)
        self.nature = DataNature.SYNTHETIC if synthetic_fixture else DataNature.REAL_OBSERVED
        self.source = DataSource(
            ("合成测试夹具 / 非真实铁路数据" if synthetic_fixture else "待核验真实供应商：") + config.supplier_id,
            synthetic_fixture, "接入准备；不认证供应商授权真实性，不提供锁票或实时有票保证",
            config.supplier_id, None)
        # Scope, purpose, mapping and grant changes cannot silently reuse another
        # cache. No credential or credential hash enters this namespace.
        scope = json.dumps([config.api_url, grant.reference, str(grant.valid_from), str(grant.valid_until), grant.cities,
                            str(grant.start_date), str(grant.end_date), grant.purposes,
                            audience.value, adapter.mapping_version, adapter.mapping_evidence], ensure_ascii=False)
        from hashlib import sha256
        self.cache_namespace = "standard-v1-" + sha256(scope.encode()).hexdigest()
        self.policy = ProviderPolicy(config.policy.requests_per_second, config.policy.max_concurrency,
                                     "本地许可声明，非自动认证；" + grant.status.value)
        self.pending: dict[IntervalQuery, asyncio.Task[StandardIntervalBatch]] = {}
        self.memo: dict[IntervalQuery, StandardIntervalBatch] = {}
        self._semaphore = asyncio.Semaphore(config.policy.max_concurrency)
        self._start_lock = asyncio.Lock()
        self._next_start = 0.0

    def check_access(self, query: IntervalQuery | None = None) -> None:
        self.grant.check(self.config, self.clock(), self.audience, synthetic=self.synthetic_fixture)
        if query is not None:
            self.grant.check_query(query)
        if (not self.adapter.mapping_evidence or not self.adapter.mapping_version
                or self.adapter.mapping_version == "pending"):
            raise RealDataError("ADAPTER_NOT_READY")
        if self.adapter.synthetic_only != self.synthetic_fixture:
            raise RealDataError("PROVENANCE_MISMATCH")
        self.credential.read()  # present and valid; never stored on provider/config
        self.reject_secret([self.grant.reference, self.adapter.mapping_evidence, self.config.api_url,
                            self.config.supplier_id])

    def reject_secret(self, value: Any) -> None:
        # Suppress accidental supplier echo of the current credential BEFORE
        # SQLite serialization / user JSON. No raw response or exception is logged.
        secret = self.credential.read().reveal_for_transport()
        if secret in json.dumps(value, ensure_ascii=False, default=str):
            raise RealDataError("SECRET_IN_DATA")

    async def _invoke(self, method: Callable[..., Any], *args: Any) -> Any:
        self.check_access()
        try:
            async with asyncio.timeout(self.config.acquisition.total_timeout_seconds):
                async with self._semaphore:
                    async with self._start_lock:
                        loop = asyncio.get_running_loop()
                        await asyncio.sleep(max(0, self._next_start - loop.time()))
                        self.check_access()
                        self._next_start = loop.time() + 1 / self.policy.requests_per_second
                    async with asyncio.timeout(self.config.acquisition.timeout_seconds):
                        result = await method(self.config, self.credential, *args)
            self.check_access()
            return result
        except RealDataError:
            raise
        except TimeoutError:
            raise RealDataError("SUPPLIER_TIMEOUT") from None
        except Exception:
            raise RealDataError("SUPPLIER_ERROR") from None

    def _metadata(self, identity: ObservationIdentity, stamp: ObservationStamp, kind: str,
                  query: IntervalQuery | None) -> dict[str, Any]:
        self.check_access(query)
        if identity.supplier_id != self.config.supplier_id or identity.nature is not self.nature:
            raise RealDataError("PROVENANCE_MISMATCH")
        return {"supplier_id": identity.supplier_id, "data_nature": identity.nature.value,
                "response_id": identity.response_id, "mapping_version": self.adapter.mapping_version,
                "mapping_evidence": self.adapter.mapping_evidence,
                "authorization_status": self.grant.status.value, "authorization_ref": self.grant.reference,
                "authorization_until": self.grant.valid_until.isoformat() if self.grant.valid_until else None,
                "query": query.key if query else "topology", "kind": kind,
                "fetched_at": aware_instant(stamp.fetched_at).isoformat(),
                "valid_until": aware_instant(stamp.valid_until).isoformat(),
                "observed_at": aware_instant(stamp.observed_at).isoformat() if stamp.observed_at else None,
                "complete": identity.complete,
                "verification": "DECLARED_AND_VALIDATED_NOT_INDEPENDENT_RAILWAY_CERTIFICATION"}

    def _batch(self, identity: ObservationIdentity, stamp: ObservationStamp, kind: str,
               query: IntervalQuery | None, data: dict[str, Any], complete: bool) -> DataBatch:
        data["_real"] = self._metadata(identity, stamp, kind, query)
        data["_real"]["complete"] = complete
        self.reject_secret(data)
        try:
            _validate(kind, data)
        except Exception:
            raise RealDataError("INVALID_STANDARD_DATA") from None
        assert self.grant.valid_until is not None  # check_access rejects a missing grant
        expiry = min(aware_instant(stamp.valid_until), aware_instant(self.grant.valid_until))
        if kind == "inventory" and stamp.observed_at is not None:
            expiry = min(expiry, aware_instant(stamp.observed_at) + timedelta(seconds=self.config.acquisition.inventory_ttl))
        if aware_instant(stamp.fetched_at) > aware_instant(self.clock()):
            raise RealDataError("INVALID_STANDARD_DATA")
        if expiry <= aware_instant(self.clock()):
            raise RealDataError("DATA_EXPIRED")
        return DataBatch(identity.supplier_id, stamp.fetched_at,
                         expiry, complete, data)

    async def get_topology(self) -> DataBatch:
        standard = await self._invoke(self.adapter.fetch_topology)
        if not isinstance(standard, StandardTopology):
            raise RealDataError("INVALID_STANDARD_DATA")
        network = standard.network
        if (set(network.cities) - set(self.grant.cities) or self.grant.start_date is None
                or self.grant.end_date is None or not self.grant.start_date <= network.start_date
                <= network.end_date <= self.grant.end_date):
            raise RealDataError("SCOPE_NOT_ALLOWED")
        data = {"network": {"cities": network.cities, "edges": network.edges,
                             "start_date": network.start_date.isoformat(), "end_date": network.end_date.isoformat(),
                             "complete": network.complete, "version": network.version},
                "stations": [asdict(s) for s in standard.stations],
                "transfers": [asdict(t) for t in standard.transfers]}
        return self._batch(standard.identity, standard.stamp, "topology", None, data,
                           standard.identity.complete and network.complete)

    async def query_trains(self, origin_city: str, destination_city: str,
                           departure_date: date, kind: str) -> DataBatch:
        query = IntervalQuery(origin_city, destination_city, departure_date)
        self.check_access(query)
        if kind not in ("timetable", "fare", "inventory"):
            raise RealDataError("INVALID_STANDARD_DATA")
        standard = self.memo.get(query)
        stamp = getattr(standard, kind) if standard else None
        ttl = getattr(self.config.acquisition, f"{kind}_ttl")
        if not stamp or not aware_instant(stamp.fetched_at) <= aware_instant(self.clock()) < min(
                aware_instant(stamp.valid_until), aware_instant(stamp.fetched_at) + timedelta(seconds=ttl)):
            if query not in self.pending:
                self.pending[query] = asyncio.create_task(self._invoke(self.adapter.fetch_interval, query))
            task = self.pending[query]
            try:
                standard = await asyncio.shield(task)
                if not isinstance(standard, StandardIntervalBatch) or standard.query != query:
                    raise RealDataError("INVALID_STANDARD_DATA")
                self.memo[query] = standard
            finally:
                if task.done():
                    self.pending.pop(query, None)
        assert standard is not None
        stamp = getattr(standard, kind)
        rows: list[dict[str, Any]] = []
        complete = standard.identity.complete
        stations = {}
        for offer in standard.offers:
            if offer.operating_date is None:
                # Full-network acquisition requires a known operating run;
                # single-interval suppliers use their separate bounded service.
                raise RealDataError("INVALID_STANDARD_DATA")
            stations.update({s.id: asdict(s) for s in (offer.origin, offer.destination)})
            if kind == "timetable":
                rows.append({"id": offer.offer_id, "run_id": offer.run_id, "train_code": offer.train_code,
                             "sequence": 0,  # internal atomic-interval index, NOT an invented physical stop order
                             "operating_date": offer.operating_date.isoformat(),
                             "origin_station_id": offer.origin.id, "destination_station_id": offer.destination.id,
                             "departure": offer.departure.isoformat(), "arrival": offer.arrival.isoformat(),
                             "seat_class": offer.seat_class})
            elif kind == "fare":
                if offer.fare is None:
                    complete = False  # omit missing price; never make a zero-price offer
                else:
                    rows.append({"id": offer.offer_id, "fare": str(offer.fare)})
            else:
                state = offer.availability if stamp.observed_at is not None else Availability.UNKNOWN
                if state is Availability.UNKNOWN:
                    complete = False
                rows.append({"id": offer.offer_id, "availability": state.value})
        data = {"journeys" if kind == "timetable" else "offers": rows,
                "station_catalog": list(stations.values()),
                "offer_identity": {offer.offer_id: [offer.run_id, offer.train_code,
                     offer.operating_date.isoformat() if offer.operating_date is not None else None,
                     offer.origin.id, offer.destination.id,
                     offer.departure.isoformat(), offer.arrival.isoformat(), offer.seat_class]
                     for offer in standard.offers}}
        return self._batch(standard.identity, stamp, kind, query, data, complete)

    async def aclose(self) -> None:
        tasks = list(self.pending.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.pending.clear()
        self.memo.clear()
