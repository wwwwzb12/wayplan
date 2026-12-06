"""Display contracts only; all route examples here are explicitly synthetic."""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from routepilot import cli
from routepilot.models import CHINA_TZ, Preference, SearchRequest, Station, TransferRule
from routepilot.planning import RoutePlanner
from routepilot.presentation import MOCK_WARNING, display_width, duration, render_text
from tests.helpers import DAY, repository, train

AT = datetime(2026, 10, 17, 12, tzinfo=CHINA_TZ)


@pytest.fixture
def small_provider():
    return repository([
        train("direct", "A", "D", "23:00", "02:00", 100, arrival_day=1, code="MOCK-DIRECT"),
        train("ab", "A", "B1", "23:00", "00:30", 20, arrival_day=1, code="MOCK-FIRST"),
        train("bd", "B2", "D", "01:15", "03:00", 30, departure_day=1, arrival_day=1, code="MOCK-SECOND"),
    ], rules=(TransferRule("B1", "B2", 40),), stations=(
        Station("A", "长沙南", "长沙"), Station("B1", "武汉", "武汉"),
        Station("B2", "汉口", "武汉"), Station("D", "北京西", "北京")))


@pytest.fixture
def output(small_provider):
    request = SearchRequest("长沙", "北京", DAY, Preference.FASTEST, Decimal(100))
    data = cli.plan_to_dict(RoutePlanner(small_provider).plan(request))
    data["data_freshness"] = {"checked_at": AT.isoformat(), "state": "FRESH",
                              "observations": [{"private_cache_payload": "DO_NOT_DISPLAY"}]}
    data["stats"]["private_debug"] = "DO_NOT_DISPLAY"
    return data


def test_query_summary_routes_dates_and_transfers(output):
    text = render_text(output, queried_at=AT, width=200)
    for phrase in (MOCK_WARNING, "出发城市：长沙", "目的城市：北京", "2026-10-18", "预算上限：100.00元",
                   "最大中转次数：2次", "最快优先", "查询时间：2026-10-17 12:00", "首选路线",
                   "其他候选路线", "席别：未提供", "总耗时：3小时", "2026-10-19 02:00",
                   "跨站换乘：武汉 → 汉口", "可用45分钟；至少40分钟；裕量5分钟"):
        assert phrase in text
    assert text.index("MOCK-DIRECT") < text.index("MOCK-FIRST")
    assert text.count("MOCK-DIRECT") == 1  # fastest/preferred merged, not four duplicates
    assert "DO_NOT_DISPLAY" not in text and "labels_created" not in text and "observations" not in text


def test_render_does_not_mutate_machine_payload(output):
    before = deepcopy(output)
    render_text(output, queried_at=AT)
    assert output == before


def test_seat_inventory_and_historical_replay(output):
    for route in [*output["recommendations"].values(), *output["pareto"]]:
        for leg in route["legs"]:
            leg["ticket"] = {"seat_class": "MOCK-二等座", "availability": "UNKNOWN"}
    output["data_freshness"]["historical_query"] = True
    text = render_text(output, queried_at=AT, width=200)
    assert "席别：MOCK-二等座" in text and "余票：未知，不能按有票处理（模拟）" in text
    assert "历史数据重放" in text
    assert "观测可用" not in text


def test_non_mock_declaration_is_not_certified_as_real(output):
    # Still a synthetic fixture; only its declaration is varied for this check.
    output["data_source"]["is_simulated"] = False
    text = render_text(output, queried_at=AT, width=200)
    assert "来源声明，软件未核验真实性" in text
    assert MOCK_WARNING not in text


def test_incomplete_retains_candidates_and_concrete_reason(output):
    output.update(status="data_incomplete", engine_status="found", route_found=True,
                  reason_codes=["INVENTORY_UNKNOWN"])
    output["acquisition"] = {"status": "DATA_INCOMPLETE", "issues": [
        {"code": "INVENTORY_UNKNOWN", "message": "unknown", "query": "DO_NOT_DISPLAY"},
        {"code": "INVENTORY_UNKNOWN", "message": "unknown", "query": "DO_NOT_DISPLAY"}]}
    text = render_text(output, queried_at=AT, width=200)
    assert "DATA_INCOMPLETE" in text and "余票状态未知" in text and "2项" in text
    assert "首选候选" in text and "MOCK-DIRECT" in text
    assert "DO_NOT_DISPLAY" not in text


def test_both_alternatives_and_relaxation_amounts(small_provider):
    query = SearchRequest("长沙", "北京", DAY, Preference.FASTEST, Decimal(50), max_transfers=0)
    data = cli.plan_to_dict(RoutePlanner(small_provider).plan(query))
    text = render_text(data, queried_at=AT, width=200)
    for term in ("原始条件下未找到可行路线", "不满足原始约束", "提高预算", "增加中转",
                 "50.00元 → 100.00元", "增加50.00元", "仍最多0次中转",
                 "0次 → 1次", "增加1次", "预算仍为50.00元", "MOCK-DIRECT", "MOCK-FIRST"):
        assert term in text


def test_two_empty_alternatives_are_reported_separately(small_provider):
    query = SearchRequest("长沙", "北京", DAY, budget=Decimal(0))
    data = cli.plan_to_dict(RoutePlanner(small_provider).plan(query))
    data["alternatives"]["budget"]["result"] = None
    data["alternatives"]["budget"]["required_limit"] = None
    data["alternatives"]["budget"]["message"] = "测试范围内无结果"
    text = render_text(data, queried_at=AT, width=200)
    assert "提高预算" in text and "增加中转" in text
    assert text.count("该方向无可用推荐") == 2


@pytest.mark.parametrize("value", [None, {}, {"status": "found", "recommendations": None}])
def test_empty_results_have_explicit_message(value):
    text = render_text(value, queried_at=AT, width=200)
    assert "暂无可展示的路线" in text
    assert "Traceback" not in text


@pytest.mark.parametrize("width", [20, 40, 80, 120])
def test_chinese_and_mixed_station_names_wrap_by_display_cells(output, width):
    text = render_text(output, queried_at=AT, width=width)
    assert all(display_width(line) <= width for line in text.splitlines())
    assert "\x1b" not in text and "\t" not in text


@pytest.mark.parametrize("minutes,expected", [(390, "6小时30分钟"), (1372, "22小时52分钟"),
                                            (1440, "1天"), (.5, "30秒"), (0, "0分钟")])
def test_duration_readability(minutes, expected):
    assert duration(minutes) == expected


@pytest.mark.parametrize("mode", [[], ["--format", "text"], ["--format", "json"], ["--json"]])
def test_cli_default_and_explicit_modes(small_provider, capsys, monkeypatch, mode):
    monkeypatch.setattr(cli, "MockTimetableRepository", lambda: small_provider)
    assert cli.main(["长沙", "北京", str(DAY), "--preference", "fastest", *mode]) == 0
    text = capsys.readouterr().out
    if "json" in mode or "--json" in mode:
        data = json.loads(text)
        assert data["recommendations"]["fastest"]["legs"][0]["train_code"] == "MOCK-DIRECT"
        assert "acquisition" not in data  # no presentation-only schema additions
    else:
        assert MOCK_WARNING in text and "MOCK-DIRECT" in text and "查询条件" in text


def test_new_json_flag_preserves_exact_old_result(small_provider, monkeypatch, capsys):
    monkeypatch.setattr(cli, "MockTimetableRepository", lambda: small_provider)
    query = ["长沙", "北京", str(DAY)]
    cli.main([*query, "--json"])
    old = json.loads(capsys.readouterr().out)
    cli.main([*query, "--format", "json"])
    new = json.loads(capsys.readouterr().out)
    assert old == new


@pytest.mark.parametrize("flags", [["--format", "yaml"], ["--format", "text", "--json"]])
def test_invalid_or_conflicting_formats_rejected(flags):
    with pytest.raises(SystemExit) as error:
        cli.main(["长沙", "北京", str(DAY), *flags])
    assert error.value.code == 2


@pytest.mark.parametrize("mode", ["text", "json"])
def test_unexpected_program_errors_no_traceback(monkeypatch, capsys, mode):
    def broken(self, request):
        raise RuntimeError("DO_NOT_DISPLAY internal stack or object")

    monkeypatch.setattr(RoutePlanner, "plan", broken)
    assert cli.main(["长沙", "北京", str(DAY), "--format", mode]) == 2
    text = capsys.readouterr().out
    assert "DO_NOT_DISPLAY" not in text and "Traceback" not in text
    if mode == "json":
        assert json.loads(text)["error"]["code"] == "QUERY_ERROR"
    else:
        assert "查询失败" in text and "未生成路线" in text


@pytest.mark.parametrize("mode", ["text", "json"])
def test_missing_local_data_reports_error(tmp_path, capsys, mode):
    assert cli.main(["长沙", "北京", str(DAY), "--provider", "sqlite", "--db", str(tmp_path / "absent.sqlite"),
                     "--source-id", "not-present", "--format", mode]) == 2
    text = capsys.readouterr().out
    assert "Traceback" not in text
    if mode == "json":
        assert json.loads(text)["recommendations"] is None
    else:
        assert "数据读取或查询失败" in text and "数据库不存在" in text


def test_utf8_redirect_under_windows_style_locale():
    env = dict(os.environ, PYTHONIOENCODING="cp936", COLUMNS="40")
    result = subprocess.run([sys.executable, "-m", "routepilot", "不存在", "北京", str(DAY), "--format", "text"],
                            cwd=Path(__file__).resolve().parents[1], capture_output=True, env=env)
    text = result.stdout.decode("utf-8")
    assert result.returncode == 2
    assert "中国标准时间" in text and "所选数据未识别" in text
    assert all(display_width(line) <= 40 for line in text.splitlines())


def test_imported_partial_data_text_uses_final_status_not_core_found(tmp_path, capsys):
    from routepilot.importing import parse_bundle
    from routepilot.sqlite_data import SQLiteStore
    from tests.data_fixtures import dataset

    payload = dataset()  # synthetic data, not an actual real-source observation
    payload["source"]["is_simulated"] = False  # exercise unverified declaration
    path = tmp_path / "imported.sqlite"
    SQLiteStore(path).import_bundle(parse_bundle(payload))
    assert cli.main(["A", "C", str(DAY), "--provider", "sqlite", "--db", str(path),
                     "--source-id", payload["source"]["id"], "--as-of", AT.isoformat(), "--format", "text"]) == 1
    text = capsys.readouterr().out
    assert "DATA_INCOMPLETE" in text and "未声明城市和日期覆盖范围" in text
    assert "首选候选" in text and "历史数据重放" in text


def test_other_candidates_are_bounded_without_truncating_json(output):
    for i in range(10):
        extra = deepcopy(output["pareto"][0])
        extra["legs"][0]["train_code"] = f"MOCK-EXTRA{i}"
        output["pareto"].append(extra)
    before = deepcopy(output)
    text = render_text(output, queried_at=AT, width=200)
    assert text.count("总票价：") == 3
    assert "未展开" in text and "--format json" in text
    assert output == before


def test_ondemand_format_json_text_and_incomplete(small_provider, tmp_path, capsys, monkeypatch):
    from routepilot.mock_ondemand import MockOnDemandProvider
    import routepilot.mock_ondemand as mock_module

    real_class = MockOnDemandProvider
    monkeypatch.setattr(mock_module, "MockOnDemandProvider", lambda: real_class(timetable=small_provider.timetable))
    query = ["长沙", "北京", str(DAY), "--provider", "ondemand", "--cache-db", str(tmp_path / "cache.sqlite"),
             "--budget", "100", "--preference", "fastest"]
    assert cli.main([*query, "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["recommendations"]["fastest"]["total_fare_cny"] == "100.00"
    assert data["acquisition"]["stats"] and data["data_freshness"]["observations"]
    assert cli.main([*query, "--format", "text"]) == 0
    text = capsys.readouterr().out
    assert MOCK_WARNING in text and "MOCK-DIRECT" in text
    assert "observations" not in text and "provider_calls" not in text
    query[0] = "广州"
    assert cli.main([*query, "--format", "text"]) == 1
    text = capsys.readouterr().out
    assert "DATA_INCOMPLETE" in text and "未覆盖所需城市或日期范围" in text
