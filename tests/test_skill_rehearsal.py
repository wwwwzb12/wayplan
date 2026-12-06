"""Competition rehearsal contracts. All route data is explicitly SYNTHETIC.

No external network or credentials are needed. CodeArts UI/NL parsing is an
agent-side manual check; these tests exercise its actual Python entrypoint.
"""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from routepilot.cli import plan_to_dict
from routepilot.models import CHINA_TZ, Preference, SearchRequest
from routepilot.planning import RoutePlanner
from routepilot.presentation import MOCK_WARNING, recommendation_reasons, render_text
from tests.helpers import DAY, repository, train

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".codeartsdoer/skills/routepilot"
SCRIPT = SKILL / "scripts/plan_route.py"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("JUHE_API_KEY", raising=False)
    def forbidden(*args, **kwargs):
        raise AssertionError("Rehearsal must not access external HTTP/DNS")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@pytest.fixture(scope="module")
def adapter():
    spec = importlib.util.spec_from_file_location("rehearsal_skill", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def example(name):
    return json.loads((SKILL / "examples" / f"demo_{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name,code,fare,transfers,minutes", [
    ("direct", "SYNTH-DIRECT", "650.00", 0, 300),
    ("transfer", "SYNTH-CW", "420.00", 1, 420),
])
def test_actual_skill_direct_and_auto_transfer_examples(adapter, name, code, fare, transfers, minutes):
    out = adapter.handle_request(example(name))
    assert out["ok"] and out["status"] == "found", out
    assert out["supplier_call"]["external_calls_attempted"] == 0
    assert out["real_data"]["data_nature"] == "SYNTHETIC"
    rec = out["recommendations"]["preferred"]
    assert rec["legs"][0]["train_code"] == code
    assert (rec["total_fare_cny"], rec["transfer_count"], rec["duration_minutes"]) == (fare, transfers, minutes)
    before = deepcopy(out)
    text = render_text(out, width=200)
    assert out == before and MOCK_WARNING in text
    assert text.index("首选路线") < text.index("供应商调用")
    assert "推荐理由：最快" in text and "45%、45%、10%" in text
    assert "计划明细" not in text  # opt-in only, no wall of internal scheduling
    if transfers:
        assert rec["transfers"][0]["available_minutes"] == 40
        assert "同站换乘：武汉 → 武汉" in text and "换乘等待时间：40分钟" in text


def test_skill_retains_two_transfers_and_constraint_mapping(adapter):
    req = example("transfer") | {"max_transfers": 2, "preference": "cheapest",
                                 "earliest_departure": "07:00", "latest_departure": "09:00"}
    out = adapter.handle_request(req)
    route = out["recommendations"]["preferred"]
    assert route["total_fare_cny"] == "340.00" and route["transfer_count"] == 2
    assert route["duration_minutes"] == 480
    assert [s["train_code"] for s in route["legs"]] == ["SYNTH-CW", "SYNTH-WZ", "SYNTH-ZB"]
    assert all(out["request"][k] == req[k] for k in
               ("origin_city", "destination_city", "departure_date", "budget", "max_transfers", "preference"))
    assert out["request"]["earliest_departure"].startswith("07:00")
    assert "推荐理由：最便宜" in render_text(out, width=200)


def test_skill_alternatives_retain_original_and_relax_one_constraint_each(adapter):
    out = adapter.handle_request(example("alternatives"))
    assert out["status"] == "no_route" and not out["ok"] and out["error"] is None
    assert out["recommendations"] is None and out["request"]["max_transfers"] == 0
    assert out["request"]["budget"] == "500.00"
    a, b = (out["alternatives"][k] for k in ("budget", "transfers"))
    assert (a["required_limit"], a["increase"], a["query"]["max_transfers"]) == ("650.00", "150.00", 0)
    assert (b["required_limit"], b["increase"], b["query"]["budget"]) == (1, 1, "500.00")
    for entry in (a, b):
        assert not entry["satisfies_original_constraints"]
        assert all(entry["query"][k] == out["request"][k] for k in
                   ("origin_city", "destination_city", "departure_date", "preference", "min_transfer_minutes"))
    assert a["result"]["recommendations"]["fastest"]["total_fare_cny"] == "650.00"
    assert b["result"]["recommendations"]["fastest"]["total_fare_cny"] == "420.00"
    assert out["supplier_call"]["external_calls_attempted"] == 0
    text = render_text(out, width=200)
    for value in ("原始条件下未找到可行路线", "不满足原始约束", "增加150.00元", "增加1次", "预算仍为500.00元"):
        assert value in text


@pytest.mark.parametrize("name,exit_code", [("direct", 0), ("transfer", 0), ("alternatives", 1)])
def test_script_default_json_explicit_json_and_text_from_other_directory(tmp_path, name, exit_code):
    outputs = []
    for flags in ([], ["--format", "json"], ["--format", "text"]):
        p = subprocess.run([sys.executable, str(SCRIPT), "--input", str(SKILL / "examples" / f"demo_{name}.json"),
                            *flags], cwd=tmp_path, capture_output=True,
                           env=dict(os.environ, PYTHONIOENCODING="cp936"))
        assert p.returncode == exit_code and not p.stderr, p.stderr.decode("utf-8")
        value = p.stdout.decode("utf-8")
        if flags[-1:] == ["text"]:
            assert MOCK_WARNING in value and "推荐理由" in value
            assert "SYNTH-" in value and '"schema_version"' not in value
        else:
            outputs.append(json.loads(value))  # exactly one JSON, no logs
    # Timestamps/observation ids differ; route identities and constraints must not.
    assert outputs[0]["request"] == outputs[1]["request"]
    assert outputs[0]["status"] == outputs[1]["status"]
    def routes(out):
        return {key: (route["total_fare_cny"], route["duration_minutes"], route["transfer_count"],
                       [(leg["train_code"], leg["departure"], leg["arrival"], leg["fare_cny"])
                        for leg in route["legs"]])
                for key, route in (out["recommendations"] or {}).items()}
    assert routes(outputs[0]) == routes(outputs[1])


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_skill_format_preserves_input_error_exit_code(adapter, tmp_path, capsys, fmt):
    path = tmp_path / "invalid.json"
    path.write_text('{"budget":false}', encoding="utf-8")
    assert adapter.main(["--input", str(path), "--format", fmt]) == 2
    text = capsys.readouterr().out
    assert "Traceback" not in text
    if fmt == "json":
        assert json.loads(text)["error"]["code"] == "INVALID_REQUEST"
    else:
        assert "查询失败" in text and "origin_city" in text


def test_reason_explains_optimizer_selected_balanced_not_agent_comfort_guess():
    # Midpoint dominates neither endpoint; optimizer's min-max score picks it.
    repo = repository([
        train("fast", "A", "D", "08:00", "10:00", 100, code="SYNTH-FAST"),
        train("cheap", "A", "D", "08:00", "12:00", 10, code="SYNTH-CHEAP"),
        train("middle", "A", "D", "08:00", "10:30", 40, code="SYNTH-BALANCED"),
    ])
    out = plan_to_dict(RoutePlanner(repo).plan(SearchRequest("A", "D", DAY, Preference.BALANCED, Decimal(200))))
    rec = out["recommendations"]
    assert rec["fastest"]["legs"][0]["train_code"] == "SYNTH-FAST"
    assert rec["cheapest"]["legs"][0]["train_code"] == "SYNTH-CHEAP"
    assert rec["balanced"]["legs"][0]["train_code"] == "SYNTH-BALANCED"
    assert recommendation_reasons(out, rec["balanced"]) == [
        "综合：在当前Pareto集合内分别将票价、总耗时、中转次数作最小—最大归一化，权重依次为45%、45%、10%，"
        "加权得分最低；某维度全相同时该项记0。得分并列依次比较耗时、票价、中转次数；仍并列按发车时间、路线标识确定。"]
    assert "最快：" in recommendation_reasons(out, rec["fastest"])[0]
    assert "最便宜：" in recommendation_reasons(out, rec["cheapest"])[0]
    assert recommendation_reasons({}, rec["balanced"]) == []


@pytest.mark.parametrize("code,phrase", [
    ("QUOTA_EXCEEDED", "额度"), ("SUPPLIER_QUERY_FAILED", "业务查询失败"),
    ("SUPPLIER_TIMEOUT", "超时"), ("HTTP_ERROR", "HTTP查询失败"),
    ("SUPPLIER_AUTH_ERROR", "没有接口权限"), ("STATION_MAPPING_MISSING", "站点编码"),
])
def test_incomplete_and_supplier_errors_remain_explicit(code, phrase):
    out = {"status": "data_incomplete", "engine_status": "no_route", "recommendations": None,
           "data_source": {"is_simulated": True, "name": "SYNTHETIC error display fixture"},
           "acquisition": {"issues": [{"code": code}]}}
    text = render_text(out, queried_at=datetime(2026, 10, 19, tzinfo=CHINA_TZ), width=200)
    assert "DATA_INCOMPLETE" in text and phrase in text and code in text
    assert "不代表现实无车" in text and "暂无可展示的路线" in text


def test_skill_diagnostic_enumerates_current_providers(adapter):
    out = adapter.handle_request(example("direct") | {"provider": "bad-provider"})
    assert out["error"]["code"] == "INVALID_REQUEST"
    assert "juhe-auto" in out["message"] and "transfer-demo" in out["message"]
