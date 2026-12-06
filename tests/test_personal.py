"""Personal desktop adapter tests; no real supplier requests."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from personal import service
from scripts.package_personal import package_personal


def demo_query(**changes):
    query = service.Query("长沙", "北京", "2030-01-02", "500", 1, "fastest", "transfer-demo")
    return replace(query, **changes)


def test_personal_offline_demo_runs_existing_adapter():
    output = service.run_query(demo_query())
    assert output.exit_code == 0
    assert "模拟数据" in output.text
    assert "420.00" in output.text and "武汉" in output.text


def test_personal_live_needs_confirmation_before_starting_child(monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("unconfirmed or invalid query started a child")

    monkeypatch.setattr(service.subprocess, "run", forbid)
    query = demo_query(provider="juhe", departure_date=service.china_today().isoformat())
    with pytest.raises(service.QueryError, match="须确认"):
        service.run_query(query, api_key="unit-test-credential")
    with pytest.raises(service.QueryError, match="需要有效的聚合 Key"):
        service.run_query(query, live_confirmed=True)
    with pytest.raises(service.QueryError, match="第 14 天"):
        service.run_query(replace(query, departure_date=(service.china_today() + timedelta(days=15)).isoformat()),
                          live_confirmed=True, api_key="unit-test-credential")


def test_personal_live_key_isolated_in_child_and_redacted(monkeypatch):
    key = "unit-test-credential-not-real"
    invocations = []

    def fake_run(args, **kwargs):
        invocations.append(args)
        assert key not in " ".join(args)
        assert key.encode() not in kwargs["input"]
        assert kwargs["env"]["JUHE_API_KEY"] == key
        payload = json.loads(kwargs["input"])
        assert payload["provider"] == "juhe-auto"
        assert payload["allow_live_query"] is True and payload["max_api_requests"] == 1
        return subprocess.CompletedProcess(args, 1, f"覆盖不完整 {key}".encode(), f"隐藏 {key}".encode())

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    result = service.run_query(demo_query(provider="juhe-auto", departure_date=service.china_today().isoformat()),
                               live_confirmed=True, api_key=key)
    assert len(invocations) == 1
    assert result.exit_code == 1 and "覆盖不完整" in result.text
    assert key not in result.text and "隐藏 " not in result.text


def test_personal_offline_strips_key_even_if_confirmed(monkeypatch):
    monkeypatch.setenv("JUHE_API_KEY", "unit-test-environment-key")

    def fake_run(args, **kwargs):
        assert "JUHE_API_KEY" not in kwargs["env"]
        payload = json.loads(kwargs["input"])
        assert payload["allow_live_query"] is False and payload["max_api_requests"] == 0
        return subprocess.CompletedProcess(args, 0, "模拟数据".encode(), b"")

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    assert service.run_query(demo_query(), live_confirmed=True, api_key="ignored-test-value").exit_code == 0


def test_personal_package_runs_from_isolated_unicode_folder(tmp_path):
    project = Path(__file__).resolve().parents[1]
    bundle = package_personal(project, tmp_path / "个人 工具")
    archive = Path(str(bundle["archive"]))
    assert sha256(archive.read_bytes()).hexdigest() == bundle["sha256"]
    target = tmp_path / "全新 解压目录"
    with ZipFile(archive) as z:
        assert set(z.namelist()) == {f"RoutePilot/{name}" for name in (
            "README.md", "启动RoutePilot.cmd", "personal/__init__.py", "personal/app.py", "personal/service.py",
            "skill/routepilot/scripts/plan_route.py", "skill/routepilot/assets/routepilot-runtime.zip",
        )}
        z.extractall(target)  # freshly built allowlisted archive above
    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from personal.service import Query, run_query; "
        "result = run_query(Query('长沙', '北京', '2030-01-02', '500', 1, 'fastest')); "
        "assert result.exit_code == 0 and '420.00' in result.text and '模拟数据' in result.text"
    )
    result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", probe, str(target / "RoutePilot")],
                            cwd=tmp_path, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
