"""Supplier-owned mapping/transport port; no Juhe or other vendor mapping yet."""

from typing import Protocol

from ..ondemand import IntervalQuery
from .config import EnvironmentCredential, RealDataError, RealProviderConfig
from .contracts import StandardIntervalBatch, StandardTopology


class SupplierAdapter(Protocol):
    mapping_version: str
    mapping_evidence: str
    synthetic_only: bool

    async def fetch_topology(self, config: RealProviderConfig,
                             credential: EnvironmentCredential) -> StandardTopology: ...

    async def fetch_interval(self, config: RealProviderConfig, credential: EnvironmentCredential,
                             query: IntervalQuery) -> StandardIntervalBatch: ...


class PendingSupplierAdapter:
    """Deliberately unusable. Configuration or a Key cannot enable networking."""
    mapping_version = "pending"
    mapping_evidence = ""
    synthetic_only = False

    async def fetch_topology(self, config: RealProviderConfig,
                             credential: EnvironmentCredential) -> StandardTopology:
        raise RealDataError("ADAPTER_NOT_READY")

    async def fetch_interval(self, config: RealProviderConfig, credential: EnvironmentCredential,
                             query: IntervalQuery) -> StandardIntervalBatch:
        raise RealDataError("ADAPTER_NOT_READY")
