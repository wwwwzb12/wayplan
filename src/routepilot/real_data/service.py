"""Async application boundary for CLI/Skill and future HTTP controllers.

There is deliberately no live transport registry. Environment configuration
constructs PendingSupplierAdapter, which cannot make a network request.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timedelta
import os
from pathlib import Path
from typing import Any, Callable

from ..cli import request_to_dict
from ..models import CHINA_TZ, SearchRequest
from ..ondemand import IntervalQuery, OnDemandCollector, _topology, plan_acquisition
from ..ondemand_cache import OnDemandCache
from ..planning import AlternativeLimits
from ..provenance import aware_instant
from .adapters import PendingSupplierAdapter
from .config import ERRORS, RealDataError, RealProviderConfig
from .contracts import Audience, AuthorizationGrant
from .provider import PreparedRealRailProvider


class RealDataCollector(OnDemandCollector):
    """Check authorization even on cache hits, and validate standard envelopes."""

    def __init__(self, provider: PreparedRealRailProvider, cache: OnDemandCache) -> None:
        super().__init__(provider, cache, provider.config.acquisition, provider.clock)
        self.real_provider = provider
        self.provenance: dict[tuple[str, str], dict[str, Any]] = {}
        self.stations: dict[str, dict[str, str]] = {}
        self.runs: dict[str, tuple[str, str]] = {}
        self.offers: dict[str, list[str]] = {}
        self.faults: list[str] = []

    async def fetch(self, kind: str, query: IntervalQuery | None = None) -> dict[str, Any]:
        key = query.key if query else "topology"
        try:
            self.real_provider.check_access(query)
            batch = await super().fetch(kind, query)
            self.real_provider.check_access(query)
            self.real_provider.reject_secret(batch)
            self._envelope(batch, kind, query)
            self.provenance[kind, key] = batch["data"]["_real"]
            return batch
        except RealDataError as error:
            self.faults.append(error.code)
            if self.real_provider.source.id:
                self.cache.invalidate(self.real_provider.source.id, self.namespace, key)
            raise
        except TimeoutError:
            self.faults.append("SUPPLIER_TIMEOUT")
            raise RealDataError("SUPPLIER_TIMEOUT") from None
        except Exception:
            self.faults.append("SUPPLIER_ERROR")
            raise RealDataError("SUPPLIER_ERROR") from None

    def _envelope(self, batch: dict[str, Any], kind: str, query: IntervalQuery | None) -> None:
        p = self.real_provider
        try:
            meta = batch["data"]["_real"]
            expected = {"supplier_id": p.config.supplier_id, "data_nature": p.nature.value,
                        "mapping_version": p.adapter.mapping_version, "mapping_evidence": p.adapter.mapping_evidence,
                        "authorization_status": p.grant.status.value, "authorization_ref": p.grant.reference,
                        "authorization_until": p.grant.valid_until.isoformat() if p.grant.valid_until else None,
                        "kind": kind, "query": query.key if query else "topology",
                        "fetched_at": batch["fetched_at"], "complete": batch["complete"]}
            if any(meta[k] != v for k, v in expected.items()) or not meta["response_id"]:
                raise ValueError
            now = aware_instant(self.clock())
            fetched = aware_instant(datetime.fromisoformat(meta["fetched_at"]))
            source_expiry = aware_instant(datetime.fromisoformat(meta["valid_until"]))
            if not fetched <= now < source_expiry:
                raise RealDataError("DATA_EXPIRED")
            if (p.grant.valid_until is None or aware_instant(datetime.fromisoformat(batch["valid_until"]))
                    > min(source_expiry, aware_instant(p.grant.valid_until))):
                raise ValueError
            if kind == "topology":
                network, stations, _ = _topology(batch["data"])
                if (set(network.cities) - set(p.grant.cities) or p.grant.start_date is None
                        or p.grant.end_date is None or not p.grant.start_date <= network.start_date
                        <= network.end_date <= p.grant.end_date):
                    raise ValueError
                self.stations = {s.id: asdict(s) for s in stations}
                return
            for station in batch["data"]["station_catalog"]:
                if self.stations.get(station["id"]) != station:
                    raise ValueError
            rows = batch["data"]["journeys" if kind == "timetable" else "offers"]
            identities = batch["data"]["offer_identity"]
            for row in rows:
                fingerprint = identities[row["id"]]
                if not isinstance(fingerprint, list) or len(fingerprint) != 8:
                    raise ValueError
                if row["id"] in self.offers and self.offers[row["id"]] != fingerprint:
                    raise ValueError
                self.offers[row["id"]] = fingerprint
                run, code, operating, origin, destination, departure, arrival, seat = fingerprint
                if origin not in self.stations or destination not in self.stations or not query:
                    raise ValueError
                if (self.stations[origin]["city"] != query.origin_city
                        or self.stations[destination]["city"] != query.destination_city
                        or aware_instant(datetime.fromisoformat(departure)).date() != query.departure_date
                        or date.fromisoformat(operating) > query.departure_date):
                    raise ValueError
                run_identity = (code, operating)
                if run in self.runs and self.runs[run] != run_identity:
                    raise ValueError
                self.runs[run] = run_identity
                if kind == "timetable" and [row[k] for k in ("run_id", "train_code", "operating_date",
                        "origin_station_id", "destination_station_id", "departure", "arrival", "seat_class")] != fingerprint:
                    raise ValueError
                if kind == "inventory" and row["availability"] == "AVAILABLE":
                    observed = aware_instant(datetime.fromisoformat(meta["observed_at"]))
                    if observed > fetched or now >= observed + timedelta(seconds=self.config.inventory_ttl):
                        raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            raise RealDataError("PROVENANCE_MISMATCH") from None


class RealRailPlanningService:
    """One fresh provider per call; no web framework or global mutable snapshot.

    Future controllers inject a reviewed provider factory and select Audience.
    Request JSON must never select transports, credentials or authorization.
    """

    def __init__(self, factory: Callable[[Audience], PreparedRealRailProvider], cache_path: str | Path) -> None:
        self.factory, self.cache_path = factory, Path(cache_path)

    @classmethod
    def from_environment(cls, cache_path: str | Path | None = None) -> RealRailPlanningService:
        def factory(audience: Audience) -> PreparedRealRailProvider:
            config = RealProviderConfig.from_environment()
            grant_path = os.environ.get("ROUTEPILOT_REAL_AUTH_FILE")
            grant = (AuthorizationGrant.from_file(grant_path, config.supplier_id) if grant_path
                     else AuthorizationGrant(config.supplier_id))
            return PreparedRealRailProvider(config, grant, PendingSupplierAdapter(), audience=audience)
        # A dedicated real cache; never reuse mock-v1.sqlite or an import DB.
        path = cache_path or os.environ.get("ROUTEPILOT_REAL_CACHE_DB") or "data/real/prepared-v1.sqlite"
        return cls(factory, path)

    async def plan(self, request: SearchRequest, limits: AlternativeLimits | None = None,
                   *, audience: Audience = Audience.API) -> dict[str, Any]:
        provider: PreparedRealRailProvider | None = None
        limits = limits or AlternativeLimits()
        try:
            provider = self.factory(audience)
            provider.check_access(IntervalQuery(request.origin_city, request.destination_city, request.departure_date))
            collector = RealDataCollector(provider, OnDemandCache(self.cache_path))
            acquisition = await collector.collect(request, limits)
            provider.check_access()
            for observation in acquisition.observations:
                observation["provenance"] = collector.provenance.get((observation["kind"], observation["query"]))
            # Conflicting identities must not leave a partial route candidate.
            if collector.faults:
                raise RealDataError(collector.faults[0])
            output = plan_acquisition(acquisition, request, limits, cache_path=self.cache_path,
                                      authorization=provider.policy.authorization, provider_mode="real")
            provider.check_access()  # authorization can expire while collecting/planning
            output["request"]["provider"] = "real"
            output["real_data"] = self._info(provider)
            provider.reject_secret(output)
            return output
        except RealDataError as error:
            return self._failure(request, error, provider)
        except Exception:
            # Do not expose paths, raw supplier errors or DB/driver diagnostics.
            return self._failure(request, RealDataError("SUPPLIER_ERROR"), provider)
        finally:
            if provider is not None:
                await provider.aclose()

    @staticmethod
    def _info(provider: PreparedRealRailProvider) -> dict[str, Any]:
        return {"supplier_id": provider.config.supplier_id, "data_nature": provider.nature.value,
                "authorization_status": provider.grant.status.value,
                "authorization_reference": provider.grant.reference,
                "mapping_version": provider.adapter.mapping_version,
                "audience": provider.audience.value,
                "verification": "本地授权声明与数据格式校验；不代表已独立认证铁路数据或实时余票",
                "mock_fallback": False}

    @staticmethod
    def _failure(request: SearchRequest, error: RealDataError,
                 provider: PreparedRealRailProvider | None) -> dict[str, Any]:
        # Only bounded status values cross this path. Supplier-controlled source
        # strings/references are intentionally omitted when validation failed.
        return {"schema_version": 1, "ok": False, "status": "data_incomplete", "engine_status": None,
                "route_found": False, "message": "DATA_INCOMPLETE：" + ERRORS[error.code]
                + "；不能据此断言现实无车或确认没有可购车票。",
                "error": {"code": error.code, "message": ERRORS[error.code]}, "reason_codes": [error.code],
                "request": {**request_to_dict(request), "provider": "real"},
                "data_source": None, "recommendations": None, "pareto": [], "notices": [],
                "real_data": {"data_nature": "UNKNOWN", "authorization_status":
                              provider.grant.status.value if provider else "UNCONFIRMED", "mock_fallback": False},
                "data_freshness": {"state": "INCOMPLETE", "is_simulated": None,
                                   "checked_at": datetime.now(CHINA_TZ).isoformat()},
                "acquisition": {"status": "DATA_INCOMPLETE", "issues": [{"code": error.code,
                                                                              "message": ERRORS[error.code]}]},
                "alternatives": {"triggered": False, "budget": None, "transfers": None,
                                 "message": "未获得可验证数据，不能生成替代车次"}}
