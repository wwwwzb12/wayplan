"""Offline user-supplied response replay; all mutations explicitly SYNTHETIC.

No test transmits to Juhe. Original sample date/time are unknown: DAY is an
artificial normalization anchor, NEVER a claim of availability on that date.
"""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import importlib.util
import io
import json
from pathlib import Path
import socket
import ssl

import pytest

from routepilot.models import CHINA_TZ, SearchRequest
from routepilot.ondemand import IntervalQuery
from routepilot.presentation import render_text
from routepilot.real_data.config import EnvironmentCredential
from routepilot.real_data.contracts import DataNature
from routepilot.real_data.juhe import ENDPOINT, JuheConfig, JuheRailAdapter, JuheRailProvider, inventory
from routepilot.real_data.juhe_stations import JuheStationCatalog
from routepilot.real_data.rail_http import HttpsFormTransport, strict_json
from routepilot.real_data.single_interval import RailQueryError, SingleIntervalPlanningService

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/juhe/changsha_qingdao_success.json"
AT = datetime(2026, 10, 19, 12, tzinfo=CHINA_TZ)
DAY = date(2026, 10, 20)


@pytest.fixture(autouse=True)
def no_external_network(monkeypatch):
    monkeypatch.setenv("JUHE_API_KEY", "SYNTHETIC-OFFLINE-NOT-A-REAL-KEY-817")
    monkeypatch.delenv("JUHE_STATIONS_FILE", raising=False)
    from routepilot.real_data import rail_http
    monkeypatch.setattr(rail_http, "_LAST_REQUEST", 0.0)
    def forbidden(*args, **kwargs):
        raise AssertionError("No external API/network is allowed during offline tests")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


def sample():
    return strict_json(FIXTURE.read_text(encoding="utf-8-sig"))


class ReplayTransport:
    nature = DataNature.REAL_OBSERVED
    is_replay = True

    def __init__(self, payload=None):
        self.payload = sample() if payload is None else payload
        self.calls = []

    async def post_form(self, endpoint, parameters, credential, timeout):
        self.calls.append((endpoint, parameters, timeout))  # deliberately never record the credential/body
        return deepcopy(self.payload)


def request(**kwargs):
    return replace(SearchRequest("长沙", "青岛", DAY), **kwargs)


def adapter():
    return JuheRailAdapter(JuheStationCatalog(), JuheConfig())


def normalize(payload=None, nature=DataNature.REAL_OBSERVED):
    return adapter().normalize(sample() if payload is None else payload, IntervalQuery("长沙", "青岛", DAY), AT,
                               nature, replay=True)


def planning(transport=None, req=None, **kwargs):
    t = transport or ReplayTransport()
    p = JuheRailProvider(transport=t, allow_live_query=True, clock=lambda: AT, **kwargs)
    out = asyncio.run(SingleIntervalPlanningService(lambda: p, lambda: AT).plan(req or request()))
    return out, t, p


def test_user_response_identity_multistation_seat_prices_and_unknown_running_date():
    result = normalize()
    assert len(result.batch.offers) == 32 and not result.issues
    assert {o.origin.name for o in result.batch.offers} == {"长沙", "长沙南"}
    assert {o.destination.name for o in result.batch.offers} == {"青岛", "青岛北", "青岛西", "城阳"}
    rows = [o for o in result.batch.offers if o.train_code == "G1848" and o.seat_class == "二等座"]
    assert len(rows) == 2 and len({o.offer_id for o in rows}) == 2
    assert {o.fare for o in rows} == {Decimal("760"), Decimal("793")}
    assert all(o.operating_date is None for o in result.batch.offers)
    assert result.batch.identity.nature is DataNature.REAL_OBSERVED
    z168 = {o.seat_class: o.availability for o in result.batch.offers if o.train_code == "Z168"}
    assert z168["硬座"].value == "UNAVAILABLE" and z168["无座"].value == "AVAILABLE"


def test_actual_sample_replay_engine_budget_and_source_without_live_calls(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out, transport, p = planning(req=request(budget=Decimal("500")))
    assert out["route_found"] and out["status"] == "data_incomplete", out
    route = out["recommendations"]["fastest"]
    assert route["total_fare_cny"] == "198.00" and route["duration_minutes"] == 1146
    assert route["legs"][0]["train_code"] == "Z168"
    assert route["legs"][0]["ticket"]["seat_class"] == "无座"
    assert not out["data_source"]["is_simulated"] and out["real_data"]["is_replay"]
    assert out["data_freshness"]["state"] == "HISTORICAL_REPLAY"
    assert out["supplier_call"]["external_calls_attempted"] == p.requests_attempted == 0
    assert len(transport.calls) == 1 and not list(tmp_path.iterdir())  # NO cache/response writes
    assert transport.calls[0][0] == ENDPOINT
    assert transport.calls[0][1] == {"search_type": "1", "departure_station": "长沙", "arrival_station": "青岛",
                                  "date": "2026-10-20", "enable_booking": "2"}


def test_fastest_and_cheapest_are_existing_optimizer_results():
    out, _, _ = planning()
    assert out["recommendations"]["fastest"]["duration_minutes"] == 407
    assert out["recommendations"]["fastest"]["total_fare_cny"] == "841.00"
    assert out["recommendations"]["cheapest"]["total_fare_cny"] == "198.00"
    assert not out["alternatives"]["triggered"]


def test_independent_alternatives_use_same_response_no_second_api_call():
    out, transport, _ = planning(req=request(budget=Decimal("100")))
    assert out["alternatives"]["triggered"] and len(transport.calls) == 1
    budget, transfer = (out["alternatives"][d] for d in ("budget", "transfers"))
    assert budget["status"] == "found" and budget["required_limit"] == "198.00"
    assert budget["query"]["max_transfers"] == 2 and budget["query"]["provider"] == "juhe"
    assert transfer["status"] == "data_incomplete" and not transfer["query"]
    assert out["request"]["budget"] == "100" and "TRANSFER_DATA_NOT_FETCHED" in out["reason_codes"]


@pytest.mark.parametrize("num,booking,expected", [
    ("有", "Y", "AVAILABLE"), ("无", "Y", "UNAVAILABLE"), ("1", "Y", "AVAILABLE"),
    ("0", "Y", "UNAVAILABLE"), (15, "Y", "AVAILABLE"), (0, "Y", "UNAVAILABLE"),
    (None, "Y", "UNKNOWN"), ("候补", "Y", "UNKNOWN"), ("--", "Y", "UNKNOWN"),
    ("", "Y", "UNKNOWN"), (-1, "Y", "UNKNOWN"), (True, "Y", "UNKNOWN"),
    ("有", "N", "UNAVAILABLE"), ("有", None, "UNKNOWN"), ("无", None, "UNAVAILABLE"),
    ("1.0", "Y", "UNKNOWN"), ("NaN", "Y", "UNKNOWN")])
def test_inventory_normalization(num, booking, expected):
    assert inventory(num, booking).value == expected


@pytest.mark.parametrize("dep,arr,duration,arrival_day", [
    ("23:30", "01:15", "01:45", 21), ("23:30", "01:15", "25:45", 22),
    ("08:00", "10:00", "26:00", 21), ("08:00", "08:00", "24:00", 21)])
def test_synthetic_cross_day_requires_duration_not_just_clock_order(dep, arr, duration, arrival_day):
    data = sample()
    data["result"] = [deepcopy(data["result"][0])]
    data["result"][0].update(train_no="SYNTH-CROSS", departure_time=dep, arrival_time=arr, duration=duration)
    out = normalize(data, DataNature.SYNTHETIC)
    assert not out.issues and out.batch.offers[0].arrival.day == arrival_day


@pytest.mark.parametrize("field,value", [("duration", None), ("duration", ""), ("duration", "00:00"),
    ("duration", "01:00"), ("arrival_time", "24:00"), ("departure_time", "bad"), ("duration", "999:00")])
def test_synthetic_invalid_time_never_guesses_day(field, value):
    data = sample()
    data["result"] = [deepcopy(data["result"][0])]
    data["result"][0][field] = value
    out = normalize(data, DataNature.SYNTHETIC)
    assert not out.batch.offers and not out.batch.identity.complete


@pytest.mark.parametrize("code,category", [(10012, "QUOTA_EXCEEDED"), (10013, "QUOTA_EXCEEDED"),
    (10011, "SUPPLIER_RATE_LIMITED"), (10001, "SUPPLIER_AUTH_ERROR"), (10002, "SUPPLIER_AUTH_ERROR"),
    (10003, "SUPPLIER_AUTH_ERROR"), (281701, "SUPPLIER_QUERY_FAILED"), (10020, "SUPPLIER_QUERY_FAILED")])
def test_synthetic_supplier_error_codes_not_hidden(code, category):
    t = ReplayTransport({"error_code": code, "reason": "SYNTHETIC ERROR", "result": None})
    t.nature = DataNature.SYNTHETIC
    out, _, _ = planning(t)
    assert out["error"]["code"] == category and out["error"]["provider_error_code"] == code
    assert len(t.calls) == 1 and not out["pareto"]


def test_empty_success_is_distinct_from_failed_query():
    t = ReplayTransport({"reason": "SYNTHETIC SUCCESS", "error_code": 0, "result": []})
    t.nature = DataNature.SYNTHETIC
    out, _, _ = planning(t)
    assert out["supplier_call"]["status"] == "success" and out["error"] is None
    assert out["engine_status"] == "no_route"
    assert not out["route_found"] and "EMPTY_RESULT" in out["reason_codes"]


@pytest.mark.parametrize("part,change", [("price", None), ("price", "NaN"), ("price", -1),
    ("price", "1.001"), ("num", "未知"), ("seat_name", ""), ("seat_type_code", None)])
def test_synthetic_missing_price_seat_and_inventory_do_not_become_fake_offers(part, change):
    data = sample()
    data["result"] = [deepcopy(data["result"][0])]
    data["result"][0]["prices"] = [deepcopy(data["result"][0]["prices"][-1])]
    data["result"][0]["prices"][0][part] = change
    t = ReplayTransport(data)
    t.nature = DataNature.SYNTHETIC
    out, _, _ = planning(t)
    assert not out["route_found"] and not out["pareto"]
    assert out["data_source"]["is_simulated"] is not False


def test_duplicates_same_vs_conflicting_and_different_intervals():
    data = sample()
    data["result"].append(deepcopy(data["result"][0]))
    assert len(normalize(data, DataNature.SYNTHETIC).batch.offers) == 32
    data["result"][-1]["prices"][0]["price"] = 999
    out = normalize(data, DataNature.SYNTHETIC)
    assert len(out.batch.offers) == 31 and "DUPLICATE_CONFLICT" in {i["code"] for i in out.issues}


def test_mapping_mismatch_does_not_guess_city_or_fallback():
    data = sample()
    data["result"][0]["departure_station_code"] = "UNKNOWN"
    t = ReplayTransport(data)
    t.nature = DataNature.SYNTHETIC
    out, _, _ = planning(t)
    assert "STATION_MAPPING_MISSING" in out["reason_codes"]
    assert all(q["train_code"] != "Z168" for q in out["interval_quotes"])


@pytest.mark.parametrize("days,permitted", [(-1, False), (0, True), (14, True), (15, False)])
def test_date_window_before_any_transmission(days, permitted):
    t = ReplayTransport({"reason": "SYNTHETIC", "error_code": 0, "result": []})
    out, _, _ = planning(t, request(departure_date=AT.date() + timedelta(days=days)))
    assert len(t.calls) == int(permitted)
    if not permitted:
        assert out["error"]["code"] == "DATE_OUT_OF_RANGE"


def test_confirm_key_and_limit_gate_before_any_calls(monkeypatch):
    t = ReplayTransport()
    p = JuheRailProvider(transport=t, clock=lambda: AT)
    out = asyncio.run(SingleIntervalPlanningService(lambda: p, lambda: AT).plan(request()))
    assert out["error"]["code"] == "LIVE_CONFIRMATION_REQUIRED" and not t.calls
    out, t, _ = planning(max_api_requests=0)
    assert out["error"]["code"] == "CALL_LIMIT" and not t.calls
    monkeypatch.delenv("JUHE_API_KEY")
    out, t, _ = planning()
    assert out["error"]["code"] == "MISSING_CREDENTIAL" and not t.calls


def test_one_provider_never_sends_second_request_even_concurrently():
    t = ReplayTransport()
    p = JuheRailProvider(transport=t, allow_live_query=True, clock=lambda: AT)
    async def scenario():
        return await asyncio.gather(*(p.query_interval(request()) for _ in range(3)), return_exceptions=True)
    result = asyncio.run(scenario())
    assert len(t.calls) == 1 and sum(isinstance(v, RailQueryError) for v in result) == 2


def test_timeout_and_raw_secret_exception_never_logged(monkeypatch, caplog, capsys):
    class Broken(ReplayTransport):
        async def post_form(self, endpoint, parameters, credential, timeout):
            raise RuntimeError(credential.read().reveal_for_transport())
    out, _, _ = planning(Broken())
    assert out["error"]["code"] == "SUPPLIER_ERROR"
    assert "SYNTHETIC-OFFLINE-NOT-A-REAL-KEY-817" not in json.dumps(out) + caplog.text + capsys.readouterr().out
    class Slow(ReplayTransport):
        async def post_form(self, *args):
            raise TimeoutError
    assert planning(Slow())[0]["error"]["code"] == "SUPPLIER_TIMEOUT"


def test_supplier_key_echo_not_in_json():
    out, _, _ = planning(ReplayTransport({"reason": "SYNTHETIC-OFFLINE-NOT-A-REAL-KEY-817", "error_code": 10012}))
    assert out["error"]["code"] == "SECRET_IN_DATA"
    assert out["error"]["provider_error_code"] == 10012
    assert "SYNTHETIC-OFFLINE-NOT-A-REAL-KEY-817" not in json.dumps(out)


def test_official_local_catalog_file_extends_without_http(tmp_path):
    path = tmp_path / "operator_catalog.json"
    path.write_text(json.dumps({"SYNTH": {"station_code": "TEST", "station_name": "合成站", "station_city": "合成城"}}), encoding="utf-8")
    catalog = JuheStationCatalog.from_file(str(path))
    assert catalog.resolve("TEST", "合成站").city == "合成城"


def test_text_includes_seats_prices_no_ticket_and_budget_without_internal_dump():
    out, _, _ = planning(req=request(budget=Decimal("500")))
    rendered = render_text(out, width=100)
    for expected in ("聚合数据ID817", "长沙南", "青岛北", "841.00元", "无座", "报告无票", "超预算", "DATA_INCOMPLETE", "本地样本回放"):
        assert expected in rendered
    assert "cache_namespace" not in rendered and "SYNTHETIC-OFFLINE-NOT-A-REAL-KEY-817" not in rendered


def test_cli_and_skill_dispatch_replay_json_and_block_by_default(monkeypatch, capsys):
    from routepilot.real_data import juhe
    from routepilot.cli import main
    original = juhe.JuheRailProvider
    def local_provider(**kwargs):
        return original(**kwargs, transport=ReplayTransport(), clock=lambda: datetime.now(CHINA_TZ))
    monkeypatch.setattr(juhe, "JuheRailProvider", local_provider)
    day = (datetime.now(CHINA_TZ).date() + timedelta(days=1)).isoformat()
    assert main(["长沙", "青岛", day, "--provider", "juhe", "--format", "json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "LIVE_CONFIRMATION_REQUIRED"
    assert main(["长沙", "青岛", day, "--provider", "juhe", "--allow-live-query", "--budget", "500", "--format", "json"]) == 1
    cli = json.loads(capsys.readouterr().out)
    assert cli["route_found"] and cli["supplier_call"]["external_calls_attempted"] == 0
    spec = importlib.util.spec_from_file_location("juhe_skill", ROOT / ".codeartsdoer/skills/routepilot/scripts/plan_route.py")
    skill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(skill)
    payload = {"origin_city": "长沙", "destination_city": "青岛", "departure_date": day, "provider": "juhe", "budget": "500"}
    blocked = skill.handle_request(payload, root=ROOT)
    assert blocked["error"]["code"] == "LIVE_CONFIRMATION_REQUIRED"
    result = skill.handle_request({**payload, "allow_live_query": True, "max_api_requests": 1}, root=ROOT)
    assert result["route_found"] and result["real_data"]["is_replay"]
    assert skill.handle_request({**payload, "allow_live_query": "true"}, root=ROOT)["status"] == "invalid_request"
    assert skill.handle_request({**payload, "max_api_requests": 2}, root=ROOT)["status"] == "invalid_request"
    assert skill.handle_request({**payload, "cache_path": "not-allowed.sqlite"}, root=ROOT)["status"] == "invalid_request"


def test_https_transport_sends_exactly_one_post_with_key_in_body_only(monkeypatch):
    from routepilot.real_data import rail_http
    calls, connections = [], []
    class Response:
        status = 200
        def __init__(self):
            self.data = io.BytesIO(b'{"error_code":0,"reason":"SYNTHETIC","result":[]}')
        def read1(self, n):
            return self.data.read(n)
    class Connection:
        sock = None
        def __init__(self, host, port, timeout, context):
            assert host == "apis.juhe.cn" and port == 443
            assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
            connections.append(self)
        def set_debuglevel(self, value):
            assert value == 0
        def request(self, method, path, body, headers):
            calls.append((method, path, body, headers))
        def getresponse(self):
            return Response()
        def close(self):
            self.closed = True
    monkeypatch.setattr(rail_http.http.client, "HTTPSConnection", Connection)
    result = asyncio.run(HttpsFormTransport().post_form(ENDPOINT, {"search_type": "1", "departure_station": "长沙"},
                                                       EnvironmentCredential("JUHE_API_KEY"), 5))
    assert result["error_code"] == 0 and len(calls) == 1 and connections[0].closed
    method, path, body, headers = calls[0]
    assert method == "POST" and path == "/fapigw/train/query" and "?" not in path
    assert b"key=SYNTHETIC-OFFLINE-NOT-A-REAL-KEY-817" in body
    assert headers["Content-Type"].startswith("application/x-www-form-urlencoded")


@pytest.mark.parametrize("status,expected", [(302, "HTTP_ERROR"), (500, "HTTP_ERROR"), (429, "SUPPLIER_RATE_LIMITED")])
def test_http_no_redirect_retry_or_quota_hiding(monkeypatch, status, expected):
    from routepilot.real_data import rail_http
    calls = []
    class Connection:
        sock = None
        def __init__(self, *args, **kwargs):
            pass
        def set_debuglevel(self, _):
            pass
        def request(self, *args, **kwargs):
            calls.append(1)
        def getresponse(self):
            return type("Response", (), {"status": status})()
        def close(self):
            pass
    monkeypatch.setattr(rail_http.http.client, "HTTPSConnection", Connection)
    with pytest.raises(RailQueryError) as error:
        asyncio.run(HttpsFormTransport().post_form(ENDPOINT, {}, EnvironmentCredential("JUHE_API_KEY"), 5))
    assert error.value.code == expected and len(calls) == 1


@pytest.mark.parametrize("body", ['{"error_code":0,"error_code":10012}', '{"v":NaN}', '[]', '<html>error</html>'])
def test_strict_response_json(body):
    with pytest.raises(RailQueryError):
        strict_json(body)


def test_config_invalid_values_and_no_network_on_factory_error(monkeypatch):
    monkeypatch.setenv("JUHE_TIMEOUT_SECONDS", "nan")
    out = asyncio.run(SingleIntervalPlanningService(lambda: JuheRailProvider(), lambda: AT,
                                                    provider_id="juhe").plan(request()))
    assert out["error"]["code"] == "CONFIG_ERROR" and out["supplier_call"]["external_calls_attempted"] == 0
    assert out["request"]["provider"] == "juhe"


def test_full_network_prepared_provider_refuses_unknown_operating_day():
    from routepilot.real_data.provider import PreparedRealRailProvider
    from routepilot.real_data.config import RealDataError
    from tests.real_contract_fixtures import SyntheticContractAdapter, config, grant, KEY_VARIABLE
    import os
    class UnknownDay(SyntheticContractAdapter):
        async def fetch_interval(self, cfg, credential, query):
            batch = await super().fetch_interval(cfg, credential, query)
            return replace(batch, offers=tuple(replace(o, operating_date=None) for o in batch.offers))
    # A clearly fake env credential, set locally and removed; never a real key.
    old = os.environ.get(KEY_VARIABLE)
    os.environ[KEY_VARIABLE] = "SYNTHETIC-FULL-NETWORK-GUARD"
    p = PreparedRealRailProvider(config(), grant(), UnknownDay(), synthetic_fixture=True, clock=lambda: AT)
    try:
        with pytest.raises(RealDataError):
            asyncio.run(p.query_trains("长沙", "武汉", date(2026, 11, 1), "timetable"))
    finally:
        if old is None:
            os.environ.pop(KEY_VARIABLE, None)
        else:
            os.environ[KEY_VARIABLE] = old


def test_transport_timeout_response_size_and_key_echo_are_safe(monkeypatch):
    from routepilot.real_data import rail_http
    current = [b'{}']
    calls = []
    class Response:
        status = 200
        def __init__(self):
            self.data = io.BytesIO(current[0])
        def read1(self, n):
            return self.data.read(n)
    class Connection:
        sock = None
        def __init__(self, *args, **kwargs):
            pass
        def set_debuglevel(self, _):
            pass
        def request(self, *args, **kwargs):
            calls.append(1)
            if current[0] == b'TIMEOUT':
                raise TimeoutError
        def getresponse(self):
            return Response()
        def close(self):
            pass
    monkeypatch.setattr(rail_http.http.client, "HTTPSConnection", Connection)
    for body, expected in [(b'TIMEOUT', "SUPPLIER_TIMEOUT"), (b'X' * 2_000_001, "INVALID_RESPONSE"),
            (b'{"error_code":0,"reason":"SYNTHETIC-OFFLINE-NOT-A-REAL-KEY-817"}', "SECRET_IN_DATA")]:
        monkeypatch.setattr(rail_http, "_LAST_REQUEST", 0.0)
        current[0] = body
        with pytest.raises(RailQueryError) as error:
            asyncio.run(HttpsFormTransport().post_form(ENDPOINT, {}, EnvironmentCredential("JUHE_API_KEY"), 5))
        assert error.value.code == expected
    assert len(calls) == 3


def test_process_rate_gate_spaces_requests_without_retry(monkeypatch):
    from routepilot.real_data import rail_http
    clock, starts = [10.0], []
    monkeypatch.setattr(rail_http.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(rail_http.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    class Response:
        status = 200
        def __init__(self):
            self.data = io.BytesIO(b'{"reason":"SYNTHETIC","error_code":0,"result":[]}')
        def read1(self, n):
            return self.data.read(n)
    class Connection:
        sock = None
        def __init__(self, *args, **kwargs):
            pass
        def set_debuglevel(self, _):
            pass
        def request(self, *args, **kwargs):
            starts.append(clock[0])
        def getresponse(self):
            return Response()
        def close(self):
            pass
    monkeypatch.setattr(rail_http.http.client, "HTTPSConnection", Connection)
    # Synchronous transport contract test avoids patching asyncio's clock.
    transport = HttpsFormTransport()
    for _ in range(2):
        transport._send(ENDPOINT, {}, EnvironmentCredential("JUHE_API_KEY"), 5)
    assert starts == [10.0, 12.0]
