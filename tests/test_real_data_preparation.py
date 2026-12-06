"""Local synthetic fixtures ONLY: no real API sample, permission or train claim."""

import asyncio
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
import importlib.util
import json
from pathlib import Path
import socket
import sqlite3

import pytest

from routepilot.models import SearchRequest, Station
from routepilot.ondemand_cache import OnDemandCache
from routepilot.planning import AlternativeLimits
from routepilot.provenance import Availability
from routepilot.real_data.adapters import PendingSupplierAdapter
from routepilot.real_data.config import EnvironmentCredential, RealDataError, RealProviderConfig
from routepilot.real_data.contracts import AuthorizationGrant, AuthorizationStatus, DataNature
from routepilot.real_data.provider import PreparedRealRailProvider
from routepilot.real_data.service import RealDataCollector, RealRailPlanningService
from tests.real_contract_fixtures import (AT, DAY, KEY_VARIABLE, SyntheticContractAdapter, config, grant,
                                        provider, service)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    # A test credential, never a provider Key. Assert every new test stays offline.
    monkeypatch.setenv(KEY_VARIABLE, "SYNTHETIC-NOT-A-REAL-CREDENTIAL-923872")
    def prohibited(*args, **kwargs):
        raise AssertionError("Unexpected network access in SYNTHETIC-only validation")
    monkeypatch.setattr(socket, "create_connection", prohibited)
    monkeypatch.setattr(socket, "getaddrinfo", prohibited)


def run(coro):
    return asyncio.run(coro)


def request(**changes):
    return replace(SearchRequest("长沙", "北京", DAY, budget=Decimal("500")), **changes)


def test_synthetic_end_to_end_existing_engine_and_cache(tmp_path):
    path = tmp_path / "real-contract.sqlite"
    first_adapter = SyntheticContractAdapter()
    first = run(service(path, first_adapter).plan(request()))
    assert first["status"] == "found", first
    assert first["ok"] and first["data_source"]["is_simulated"] is True
    assert first["real_data"]["data_nature"] == "SYNTHETIC"
    assert first["real_data"]["mock_fallback"] is False
    assert first["recommendations"]["cheapest"]["total_fare_cny"] == "340.00"
    assert first["recommendations"]["cheapest"]["transfer_count"] == 2
    assert not first["alternatives"]["triggered"]
    assert len(first_adapter.calls) == len(set(first_adapter.calls))
    assert all(o["provenance"]["data_nature"] == "SYNTHETIC" for o in first["data_freshness"]["observations"])
    second_adapter = SyntheticContractAdapter()
    second = run(service(path, second_adapter).plan(request()))
    assert second["pareto"] == first["pareto"]
    assert not second_adapter.calls and second["acquisition"]["stats"]["cache_hits"] > 0
    with sqlite3.connect(path) as db:
        payload = "\n".join(r[0] for r in db.execute("SELECT payload FROM od_cache"))
    assert "SYNTHETIC-NOT-A-REAL-CREDENTIAL-923872" not in payload
    assert '"authorization_status": "SYNTHETIC_TEST_ONLY"' in payload


@pytest.mark.parametrize("budget,transfers,ceiling,alt_transfers,want_budget,want_transfers", [
    ("350", 0, "700", 2, True, True), ("350", 0, "400", 2, False, True),
    ("350", 0, "700", 1, True, False), ("100", 0, "400", 2, False, False)])
def test_independent_alternatives_only_from_fetched_synthetic_data(
        tmp_path, budget, transfers, ceiling, alt_transfers, want_budget, want_transfers):
    out = run(service(tmp_path / "c.sqlite").plan(request(budget=Decimal(budget), max_transfers=transfers),
                                              AlternativeLimits(Decimal(ceiling), alt_transfers)))
    assert out["status"] == "no_route", out
    assert out["alternatives"]["triggered"]
    for direction, wanted in (("budget", want_budget), ("transfers", want_transfers)):
        alternative = out["alternatives"][direction]
        assert (alternative["status"] == "found") == wanted
        if wanted:
            assert alternative["query"]["provider"] == "real"
            for route in alternative["result"]["pareto"]:
                assert all(leg["train_code"].startswith("SYNTH-") for leg in route["legs"])
                if direction == "budget":
                    assert route["transfer_count"] <= transfers
                    assert Decimal(alternative["required_limit"]) == Decimal("450")
                else:
                    assert Decimal(route["total_fare_cny"]) <= Decimal(budget)
                    assert alternative["required_limit"] == 2


def test_cross_day_and_real_seat_details(tmp_path):
    out = run(service(tmp_path / "c.sqlite").plan(request(max_transfers=0)))
    route = out["recommendations"]["preferred"]
    assert route["arrival"].startswith("2026-11-02T05:00")
    assert route["duration_minutes"] == 360 and route["total_fare_cny"] == "450.00"
    assert route["legs"][0]["ticket"]["seat_class"] == "合成测试席别"


@pytest.mark.parametrize("status", [AuthorizationStatus.UNCONFIRMED, AuthorizationStatus.REVOKED])
def test_unconfirmed_or_revoked_never_opens_cache(tmp_path, status):
    path = tmp_path / "should-not-exist.sqlite"
    adapter = SyntheticContractAdapter()
    out = run(service(path, adapter, permission=grant(status=status)).plan(request()))
    assert out["error"]["code"] == "NOT_AUTHORIZED" and not adapter.calls and not path.exists()
    assert out["status"] == "data_incomplete" and out["real_data"]["data_nature"] == "UNKNOWN"


def test_expired_authorization_cannot_reuse_populated_cache(tmp_path):
    clock = [AT]
    path = tmp_path / "c.sqlite"
    permission = grant(valid_until=AT + timedelta(seconds=10))
    assert run(service(path, clock=lambda: clock[0], permission=permission).plan(request()))["ok"]
    clock[0] += timedelta(seconds=11)
    adapter = SyntheticContractAdapter(lambda: clock[0])
    out = run(service(path, adapter, clock=lambda: clock[0], permission=permission).plan(request()))
    assert out["error"]["code"] == "NOT_AUTHORIZED" and not adapter.calls and not out["pareto"]


@pytest.mark.parametrize("changes,code", [
    ({"purposes": ("query", "route_planning", "cache", "display_cli")}, "PURPOSE_NOT_ALLOWED"),
    ({"cities": ("长沙",)}, "SCOPE_NOT_ALLOWED"), ({"max_qps": 1}, "NOT_AUTHORIZED")])
def test_scope_purpose_and_quotas(tmp_path, changes, code):
    out = run(service(tmp_path / "c.sqlite", permission=grant(**changes)).plan(request()))
    assert out["error"]["code"] == code


def test_key_is_environment_only_and_repr_redacted(monkeypatch):
    secret = EnvironmentCredential(KEY_VARIABLE).read()
    assert "923872" not in str(secret) + repr(secret) + repr(config())
    monkeypatch.delenv(KEY_VARIABLE)
    with pytest.raises(RealDataError, match="环境变量"):
        EnvironmentCredential(KEY_VARIABLE).read()


@pytest.mark.parametrize("url", ["http://example.invalid", "https://user:pass@example.invalid", 
                                      "https://example.invalid?q=secret", "https://example.invalid/#key"])
def test_api_url_does_not_accept_insecure_or_credential_query(url):
    with pytest.raises(RealDataError):
        replace(config(), api_url=url)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, -1, "1000"])
def test_authorization_rejects_invalid_rate_types(value):
    with pytest.raises(RealDataError):
        grant(max_qps=value)


def test_authorization_file_cannot_contain_credentials(tmp_path):
    path = tmp_path / "permission.json"
    path.write_text(json.dumps({"supplier_id": "synthetic-contract-v1", "api_key": "FORBIDDEN"}), encoding="utf-8")
    with pytest.raises(RealDataError):
        AuthorizationGrant.from_file(str(path), "synthetic-contract-v1")


def test_no_env_values_are_invented(monkeypatch, tmp_path):
    monkeypatch.delenv("ROUTEPILOT_REAL_SUPPLIER_ID", raising=False)
    out = run(RealRailPlanningService.from_environment(tmp_path / "absent.sqlite").plan(request()))
    assert out["error"]["code"] == "REAL_NOT_CONFIGURED"
    assert not (tmp_path / "absent.sqlite").exists()


def test_pending_adapter_never_calls_transport_even_with_declared_approval(tmp_path):
    approved = grant(status=AuthorizationStatus.APPROVED)
    actual = PreparedRealRailProvider(config(), approved, PendingSupplierAdapter(), clock=lambda: AT)
    out = run(RealRailPlanningService(lambda audience: actual, tmp_path / "c.sqlite").plan(request()))
    assert out["error"]["code"] == "ADAPTER_NOT_READY" and not out["pareto"]


def test_synthetic_adapter_cannot_be_promoted_to_real(tmp_path):
    actual = PreparedRealRailProvider(config(), grant(status=AuthorizationStatus.APPROVED),
                                     SyntheticContractAdapter(), clock=lambda: AT)
    out = run(RealRailPlanningService(lambda audience: actual, tmp_path / "c.sqlite").plan(request()))
    assert out["error"]["code"] == "PROVENANCE_MISMATCH"


@pytest.mark.parametrize("failure,expected", [("secret", "SUPPLIER_ERROR"), ("timeout", "SUPPLIER_TIMEOUT")])
def test_supplier_errors_do_not_leak_credentials(tmp_path, failure, expected, caplog, capsys):
    class Broken(SyntheticContractAdapter):
        async def fetch_interval(self, cfg, credential, query):
            if failure == "timeout":
                await asyncio.sleep(1)
            raise RuntimeError(credential.read().reveal_for_transport())
    timeout = .05 if failure == "timeout" else 5
    out = run(service(tmp_path / "c.sqlite", Broken(), cfg=config(timeout_seconds=timeout)).plan(request()))
    assert out["error"]["code"] == expected
    assert "923872" not in json.dumps(out) + caplog.text + capsys.readouterr().out
    assert out["pareto"] == [] and not out["alternatives"]["triggered"]


def test_credential_echo_is_not_cached_or_output(tmp_path):
    class Echo(SyntheticContractAdapter):
        async def fetch_topology(self, cfg, credential):
            batch = await super().fetch_topology(cfg, credential)
            return replace(batch, identity=replace(batch.identity, response_id=credential.read().reveal_for_transport()))
    path = tmp_path / "c.sqlite"
    out = run(service(path, Echo()).plan(request()))
    assert out["error"]["code"] == "SECRET_IN_DATA" and "923872" not in json.dumps(out)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM od_cache").fetchone()[0] == 0


@pytest.mark.parametrize("mode", ["unknown", "missing_price", "missing_observation", "unavailable", "partial"])
def test_missing_and_unknown_are_never_eligible(tmp_path, mode):
    class Missing(SyntheticContractAdapter):
        async def fetch_interval(self, cfg, credential, query):
            batch = await super().fetch_interval(cfg, credential, query)
            if mode == "unknown":
                return replace(batch, offers=tuple(replace(o, availability=Availability.UNKNOWN) for o in batch.offers))
            if mode == "missing_price":
                return replace(batch, offers=tuple(replace(o, fare=None) for o in batch.offers))
            if mode == "unavailable":
                return replace(batch, offers=tuple(replace(o, availability=Availability.UNAVAILABLE) for o in batch.offers))
            if mode == "missing_observation":
                return replace(batch, inventory=replace(batch.inventory, observed_at=None))
            return replace(batch, identity=replace(batch.identity, complete=False))
    out = run(service(tmp_path / "c.sqlite", Missing()).plan(request()))
    assert out["status"] == ("no_route" if mode == "unavailable" else "data_incomplete"), out
    if mode != "partial":
        assert not out["pareto"]
    assert "不代表现实" in out["message"] or "不能据此断言现实" in out["message"]


@pytest.mark.parametrize("change", ["date", "arrival", "naive", "fare", "station", "run_conflict", "duplicate"])
def test_standard_contract_rejects_corruption(tmp_path, change):
    class Invalid(SyntheticContractAdapter):
        async def fetch_interval(self, cfg, credential, query):
            batch = await super().fetch_interval(cfg, credential, query)
            if not batch.offers:
                return batch
            row = batch.offers[0]
            if change == "date":
                row = replace(row, operating_date=DAY + timedelta(days=1))
            elif change == "arrival":
                row = replace(row, arrival=row.departure)
            elif change == "naive":
                row = replace(row, departure=row.departure.replace(tzinfo=None))
            elif change == "fare":
                row = replace(row, fare=Decimal("1.001"))
            elif change == "station":
                row = replace(row, origin=Station(row.origin.id, "供应商返回冲突名称", row.origin.city))
            elif change == "run_conflict":
                return replace(batch, offers=(row, replace(row, offer_id="OTHER", train_code="SYNTH-CONFLICT")))
            else:
                return replace(batch, offers=(row, row))
            return replace(batch, offers=(row, *batch.offers[1:]))
    out = run(service(tmp_path / "c.sqlite", Invalid()).plan(request()))
    assert out["status"] == "data_incomplete" and not out["pareto"], out
    assert out["error"]["code"] in ("INVALID_STANDARD_DATA", "PROVENANCE_MISMATCH")


def test_stale_observation_is_not_refreshed_by_new_fetch_time(tmp_path):
    class OldInventory(SyntheticContractAdapter):
        async def fetch_interval(self, cfg, credential, query):
            batch = await super().fetch_interval(cfg, credential, query)
            return replace(batch, inventory=replace(batch.inventory, observed_at=AT - timedelta(minutes=10)))
    out = run(service(tmp_path / "c.sqlite", OldInventory()).plan(request()))
    assert out["status"] == "data_incomplete" and not out["pareto"]


def test_component_requests_share_one_interval_fetch():
    adapter = SyntheticContractAdapter()
    p = provider(adapter)
    async def scenario():
        try:
            return await asyncio.gather(*(p.query_trains("长沙", "武汉", DAY, k) for k in ("timetable", "fare", "inventory")))
        finally:
            await p.aclose()
    assert len(run(scenario())) == 3 and len(adapter.calls) == 1


def test_cache_without_real_provenance_is_rejected(tmp_path):
    p = provider()
    path = tmp_path / "c.sqlite"
    cache = OnDemandCache(path)
    collector = RealDataCollector(p, cache)
    batch = run(collector.fetch("topology"))
    batch["data"].pop("_real")
    cache.put(p.source.id, collector.namespace, "topology", "topology", batch)
    out = run(service(path).plan(request()))
    assert out["error"]["code"] == "PROVENANCE_MISMATCH" and not out["pareto"]


def test_short_inventory_ttl_retains_static_cache(tmp_path):
    path, clock = tmp_path / "c.sqlite", [AT]
    assert run(service(path, clock=lambda: clock[0]).plan(request()))["ok"]
    clock[0] += timedelta(seconds=46)
    adapter = SyntheticContractAdapter(lambda: clock[0])
    out = run(service(path, adapter, clock=lambda: clock[0]).plan(request()))
    assert out["ok"] and "topology" not in adapter.calls
    assert out["acquisition"]["stats"]["cache_hits"] > 0 and adapter.calls


def test_cli_and_skill_real_remain_structured_json_without_configuration(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("ROUTEPILOT_REAL_SUPPLIER_ID", raising=False)
    from routepilot.cli import main
    code = main(["长沙", "北京", "2026-11-01", "--provider", "real", "--format", "json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 2 and out["error"]["code"] == "REAL_NOT_CONFIGURED"
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("real_skill_test", root / ".codeartsdoer/skills/routepilot/scripts/plan_route.py")
    skill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(skill)
    out = skill.handle_request({"provider": "real", "origin_city": "长沙", "destination_city": "北京",
                                "departure_date": "2026-11-01", "budget": 500, "max_transfers": 2}, root=root)
    assert out["error"]["code"] == "REAL_NOT_CONFIGURED" and out["request"]["provider"] == "real"
    assert not out["pareto"]
    invalid = skill.handle_request({"provider": "real", "origin_city": "长沙", "destination_city": "北京",
                                    "departure_date": "2026-11-01", "api_key": "MUST-NOT-BE-ACCEPTED"}, root=root)
    assert invalid["status"] == "invalid_request"


def test_cli_skill_synthetic_standard_sqlite_engine_json_closed_loop(monkeypatch, capsys, tmp_path):
    # Inject at the application boundary ONLY; no production setting permits this.
    monkeypatch.setattr(RealRailPlanningService, "from_environment", classmethod(
        lambda cls, cache_path=None: service(tmp_path / "injected-synthetic.sqlite")))
    from routepilot.cli import main
    assert main(["长沙", "北京", "2026-11-01", "--provider", "real", "--format", "json", "--budget", "500"]) == 0
    cli = json.loads(capsys.readouterr().out)
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("real_skill_synthetic_e2e", root / ".codeartsdoer/skills/routepilot/scripts/plan_route.py")
    skill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(skill)
    skill_output = skill.handle_request({"provider": "real", "origin_city": "长沙", "destination_city": "北京",
                                         "departure_date": "2026-11-01", "budget": "500.00"}, root=root)
    assert cli["pareto"] == skill_output["pareto"]
    assert skill_output["ok"] and skill_output["data_source"]["is_simulated"]
    assert skill_output["real_data"]["data_nature"] == "SYNTHETIC"
    assert skill_output["real_data"]["audience"] == "display_agent"
    assert (tmp_path / "injected-synthetic.sqlite").exists()


def test_cache_cannot_extend_original_source_expiry(tmp_path):
    p = provider()
    cache = OnDemandCache(tmp_path / "c.sqlite")
    collector = RealDataCollector(p, cache)
    batch = run(collector.fetch("topology"))
    batch["data"]["_real"]["valid_until"] = (AT - timedelta(seconds=1)).isoformat()
    cache.put(p.source.id, collector.namespace, "topology", "topology", batch)
    out = run(service(cache.path).plan(request()))
    assert out["error"]["code"] == "DATA_EXPIRED" and not out["pareto"]


def test_utc_observations_normalize_to_china_timezone(tmp_path):
    class UTCAdapter(SyntheticContractAdapter):
        def stamp(self):
            stamp = super().stamp()
            return replace(stamp, fetched_at=stamp.fetched_at.astimezone(timezone.utc),
                           valid_until=stamp.valid_until.astimezone(timezone.utc),
                           observed_at=stamp.observed_at.astimezone(timezone.utc))
    out = run(service(tmp_path / "c.sqlite", UTCAdapter()).plan(request()))
    assert out["ok"], out
    assert all(o["fetched_at"].endswith("+08:00") for o in out["data_freshness"]["observations"])


@pytest.mark.parametrize("nature", [DataNature.REAL_OBSERVED, DataNature.UNKNOWN])
def test_response_cannot_change_declared_data_nature(tmp_path, nature):
    class WrongNature(SyntheticContractAdapter):
        async def fetch_topology(self, cfg, credential):
            batch = await super().fetch_topology(cfg, credential)
            return replace(batch, identity=replace(batch.identity, nature=nature))
    out = run(service(tmp_path / "c.sqlite", WrongNature()).plan(request()))
    assert out["error"]["code"] == "PROVENANCE_MISMATCH" and not out["pareto"]


def test_run_identity_must_be_consistent_across_interval_queries(tmp_path):
    class Conflict(SyntheticContractAdapter):
        async def fetch_interval(self, cfg, credential, query):
            batch = await super().fetch_interval(cfg, credential, query)
            return replace(batch, offers=tuple(replace(o, run_id="SYNTH-CROSS-QUERY-CONFLICT") for o in batch.offers))
    # Separate single-offer intervals pass local validation but conflict globally.
    out = run(service(tmp_path / "c.sqlite", Conflict()).plan(request()))
    assert out["status"] == "data_incomplete" and not out["pareto"]


def test_configuration_environment_contains_names_not_key_values(monkeypatch):
    values = {"SUPPLIER_ID": "synthetic-contract-v1", "API_URL": "https://example.invalid/NO-NETWORK",
              "KEY_ENV": KEY_VARIABLE, "QPS": "1", "CONCURRENCY": "1", "TIMEOUT_SECONDS": "2",
              "TOTAL_TIMEOUT_SECONDS": "5", "TOPOLOGY_TTL": "3600", "TIMETABLE_TTL": "1800",
              "FARE_TTL": "600", "INVENTORY_TTL": "30", "EMPTY_TTL": "5"}
    for key, value in values.items():
        monkeypatch.setenv("ROUTEPILOT_REAL_" + key, value)
    cfg = RealProviderConfig.from_environment()
    assert cfg.key_env == KEY_VARIABLE and "923872" not in repr(cfg)
    assert cfg.acquisition.inventory_ttl < cfg.acquisition.timetable_ttl
    monkeypatch.setenv("ROUTEPILOT_REAL_QPS", "nan")
    with pytest.raises(RealDataError):
        RealProviderConfig.from_environment()


@pytest.mark.parametrize("value", ["长沙", None, 1])
def test_authorization_city_list_format_is_not_silently_coerced(tmp_path, value):
    path = tmp_path / "bad-permission.json"
    path.write_text(json.dumps({"supplier_id": "synthetic-contract-v1", "cities": value}), encoding="utf-8")
    with pytest.raises(RealDataError):
        AuthorizationGrant.from_file(str(path), "synthetic-contract-v1")
