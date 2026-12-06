"""Marketplace ZIP runs with no checkout, editable install or third-party deps.

All positive timetable examples are SYNTHETIC. Subprocesses use -I -S so a
workspace PYTHONPATH or globally installed RoutePilot cannot hide packaging bugs.
"""

from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

from scripts.package_routepilot_skill import package_skill

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".codeartsdoer/skills/routepilot"


@pytest.fixture
def portable(tmp_path):
    archive = tmp_path / "skill.zip"
    package_skill(SKILL, archive)
    destination = tmp_path / "marketplace"
    with ZipFile(archive) as package:
        package.extractall(destination)  # our freshly generated trusted archive
    return destination / "routepilot"


def execute(skill, payload, *, text=False, explicit=None, cwd=None):
    env = dict(os.environ)
    env.pop("JUHE_API_KEY", None)
    env.pop("PYTHONPATH", None)
    flags = ["--format", "text"] if text else []
    if explicit is not None:
        flags.extend(["--project-root", str(explicit)])
    return subprocess.run([sys.executable, "-I", "-S", str(skill / "scripts/plan_route.py"), *flags],
                          input=json.dumps(payload, ensure_ascii=True).encode("utf-8"),
                          capture_output=True, cwd=cwd or skill.parent, env=env)


def request(**changes):
    return {"provider": "transfer-demo", "origin_city": "长沙", "destination_city": "北京",
            "departure_date": "2030-01-02", "budget": "500.00", "max_transfers": 1,
            "preference": "fastest", "max_api_requests": 0, **changes}


def test_bundled_runtime_matches_original_engine_and_contains_python_only(tmp_path):
    target = tmp_path / "portable.zip"
    result = package_skill(SKILL, target)
    with ZipFile(target) as archive:
        runtime_bytes = archive.read("routepilot/assets/routepilot-runtime.zip")
        with ZipFile(BytesIO(runtime_bytes)) as runtime:
            original = {p.relative_to(ROOT / "src").as_posix(): p.read_bytes()
                        for p in (ROOT / "src/routepilot").rglob("*.py")
                        if "__pycache__" not in p.parts}
            assert set(runtime.namelist()) == set(original)
            assert result["runtime_python_files"] == len(original)
            for name, content in original.items():
                assert runtime.read(name) == content
            assert all(name.startswith("routepilot/") and name.endswith(".py") for name in runtime.namelist())
        assert not any(name.endswith((".sqlite", ".log", ".env")) for name in archive.namelist())
    assert result["bytes"] < 5_000_000


@pytest.mark.parametrize("changes,fare,transfers", [
    ({"budget": "700.00", "max_transfers": 0}, "650.00", 0),
    ({}, "420.00", 1),
    ({"max_transfers": 2, "preference": "cheapest"}, "340.00", 2),
])
def test_independent_skill_json_direct_one_and_two_transfers(portable, changes, fare, transfers):
    process = execute(portable, request(**changes))
    assert process.returncode == 0 and not process.stderr
    output = json.loads(process.stdout.decode("utf-8"))
    assert output["schema_version"] == 1 and output["ok"]
    assert output["data_source"]["is_simulated"]
    assert output["supplier_call"]["external_calls_attempted"] == 0
    route = output["recommendations"]["preferred"]
    assert route["total_fare_cny"] == fare and route["transfer_count"] == transfers
    assert all(leg["train_code"].startswith("SYNTH-") for leg in route["legs"])


def test_independent_skill_text_and_both_alternatives(portable):
    process = execute(portable, request(max_transfers=0), text=True)
    assert process.returncode == 1 and not process.stderr
    text = process.stdout.decode("utf-8")
    for phrase in ("模拟数据，仅用于测试", "原始条件下未找到可行路线", "提高预算", "增加中转",
                   "增加150.00元", "预算仍为500.00元", "SYNTH-DIRECT", "SYNTH-CW"):
        assert phrase in text
    assert "Traceback" not in text


def test_independent_skill_keeps_original_mock_mode(portable):
    payload = {"provider": "mock", "origin_city": "北京", "destination_city": "上海",
               "departure_date": "2030-01-02", "max_transfers": 2}
    process = execute(portable, payload)
    output = json.loads(process.stdout.decode("utf-8"))
    assert process.returncode == 0 and output["ok"] and not process.stderr
    assert output["data_source"]["is_simulated"] and output["recommendations"]["preferred"]["legs"]


def test_portable_ondemand_relative_cache_is_under_skill_not_cwd(portable, tmp_path):
    process = execute(portable, request(provider="ondemand", cache_path="data/test-cache.sqlite")
                      | {"max_api_requests": None}, cwd=tmp_path)
    # Machine-only HTTP budget fields are invalid for legacy ondemand. Check
    # the original validation contract before issuing the corrected request.
    assert json.loads(process.stdout.decode("utf-8"))["status"] == "invalid_request"
    payload = request(provider="ondemand", cache_path="data/test-cache.sqlite")
    payload.pop("max_api_requests")
    process = execute(portable, payload, cwd=tmp_path)
    output = json.loads(process.stdout.decode("utf-8"))
    assert process.returncode == 0 and output["ok"] and not process.stderr
    assert Path(output["request"]["cache_path"]) == portable / "data/test-cache.sqlite"
    assert (portable / "data/test-cache.sqlite").is_file()
    assert not (tmp_path / "data/test-cache.sqlite").exists()


def test_portable_real_zero_budget_has_no_mock_fallback(portable):
    process = execute(portable, request(provider="juhe-auto"))
    output = json.loads(process.stdout.decode("utf-8"))
    assert process.returncode == 1 and output["status"] == "data_incomplete" and not process.stderr
    assert output["supplier_call"]["external_calls_attempted"] == 0
    assert not output["data_source"]["is_simulated"] and not output["real_data"]["mock_fallback"]
    assert not output["route_found"]


def test_portable_sqlite_relative_path_is_resolved_under_skill(portable):
    from routepilot.importing import parse_bundle
    from routepilot.sqlite_data import SQLiteStore
    from tests.data_fixtures import dataset

    path = portable / "data/synthetic.sqlite"
    path.parent.mkdir(parents=True)
    SQLiteStore(path).import_bundle(parse_bundle(dataset()))
    payload = {"provider": "sqlite", "origin_city": "A", "destination_city": "C",
               "departure_date": "2026-10-18", "db_path": "data/synthetic.sqlite",
               "source_id": "sample-mock", "as_of": "2026-10-17T12:00:00+08:00"}
    process = execute(portable, payload)
    output = json.loads(process.stdout.decode("utf-8"))
    assert process.returncode == 0 and output["ok"] and not process.stderr
    assert Path(output["request"]["db_path"]) == path
    assert output["data_freshness"]["historical_query"] and output["data_source"]["is_simulated"]
    assert output["recommendations"]["preferred"]["total_fare_cny"] == "20.00"


def test_portable_explicit_wrong_project_root_does_not_silently_fallback(portable, tmp_path):
    process = execute(portable, request(), explicit=tmp_path / "not-a-project")
    output = json.loads(process.stdout.decode("utf-8"))
    assert process.returncode == 2 and output["status"] == "environment_error"
    assert output["recommendations"] is None and not process.stderr


def test_original_source_project_precedes_broken_bundled_runtime(portable, tmp_path):
    project = tmp_path / "checkout"
    skill = project / ".codeartsdoer/skills/routepilot"
    shutil.copytree(portable, skill)
    shutil.copytree(ROOT / "src/routepilot", project / "src/routepilot", ignore=shutil.ignore_patterns("__pycache__"))
    (project / "pyproject.toml").write_text('[project]\nname="routepilot"\nversion="0.2.0"\n', encoding="utf-8")
    (skill / "assets/routepilot-runtime.zip").write_bytes(b"invalid runtime ignored when source project exists")
    process = execute(skill, request())
    output = json.loads(process.stdout.decode("utf-8"))
    assert process.returncode == 0 and output["ok"] and not process.stderr


def test_corrupt_embedded_runtime_returns_structured_environment_error(portable):
    (portable / "assets/routepilot-runtime.zip").write_bytes(b"not a zip archive")
    process = execute(portable, request())
    output = json.loads(process.stdout.decode("utf-8"))
    assert process.returncode == 2 and output["status"] == "environment_error"
    assert "运行时" in output["message"] and not process.stderr


def test_skill_package_is_deterministic(tmp_path):
    a, b = tmp_path / "a.zip", tmp_path / "b.zip"
    package_skill(SKILL, a)
    package_skill(SKILL, b)
    assert a.read_bytes() == b.read_bytes()
