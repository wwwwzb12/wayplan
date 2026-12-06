"""Delivery reproducibility and private-data exclusion; no supplier requests."""

from datetime import date
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from scripts.demo_routepilot import run_demos
from scripts.prepare_submission import TOP_FILES, collect_source, package_source

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def release_project(tmp_path):
    root = tmp_path / "project"
    files = {name: "" for name in TOP_FILES}
    files.update({"pyproject.toml": '[project]\nname="routepilot"\nversion="0.2.0"\n',
        "docs/submission.md": "SYNTHETIC test submission guide", "src/routepilot/core.py": "# test code\n",
        "tests/test_unit.py": "# test code\n", "tests/fixtures/real_contract_synthetic.json": '{"synthetic":true}',
        ".codeartsdoer/skills/routepilot/SKILL.md": "---\nname: routepilot\n---\n",
        "tests/fixtures/juhe/changsha_qingdao_success.json": "PRIVATE_RESPONSE_SENTINEL",
        "data/reference/stations.json": "PRIVATE_STATIONS_SENTINEL", "data/manual_pilot/offers.csv": "PRIVATE_SENTINEL",
        "reports/query.json": "PRIVATE_REPORT_SENTINEL", "diag3_out.json": "PRIVATE_DIAGNOSTIC_SENTINEL",
        ".env": "PRIVATE_CREDENTIAL_SENTINEL", "runtime.log": "PRIVATE_LOG_SENTINEL",
        "src/routepilot/__pycache__/bad.py": "PRIVATE_CACHE_SENTINEL"})
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def test_source_allowlist_omits_private_inputs_and_replaces_historical_readme(release_project, tmp_path):
    target = tmp_path / "source.zip"
    package_source(release_project, target)
    with ZipFile(target) as archive:
        names = archive.namelist()
        assert "routepilot/src/routepilot/core.py" in names
        assert "routepilot/tests/test_unit.py" in names
        assert archive.read("routepilot/README.md") == b"SYNTHETIC test submission guide"
        assert not any(x in name for name in names for x in
                       ("data/", "reports/", "fixtures/juhe/", ".env", ".log", "diag3", "__pycache__"))
        assert all(b"PRIVATE_" not in archive.read(name) for name in names)
        manifest = json.loads(archive.read("routepilot/submission_manifest.json"))
        assert manifest["private_samples_included"] is False
        assert "--ignore=tests/test_juhe.py" in manifest["reproducible_test_command"]
        for entry in manifest["files"]:
            content = archive.read("routepilot/" + entry["path"])
            assert entry["bytes"] == len(content)
            assert entry["sha256"] == hashlib.sha256(content).hexdigest()


def test_source_zip_is_deterministic_and_checksum_matches(release_project, tmp_path):
    first, second = tmp_path / "a.zip", tmp_path / "b.zip"
    a, b = package_source(release_project, first), package_source(release_project, second)
    assert first.read_bytes() == second.read_bytes()
    assert a["sha256"] == b["sha256"] == hashlib.sha256(first.read_bytes()).hexdigest()


def test_missing_required_file_fails_instead_of_incomplete_submission(release_project):
    (release_project / "requirements-dev.txt").unlink()
    with pytest.raises(ValueError, match="必需文件缺失"):
        collect_source(release_project)


def test_source_collection_rejects_symlinks(release_project, monkeypatch):
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: p.name == "core.py" or original(p))
    with pytest.raises(ValueError, match="符号链接"):
        collect_source(release_project)


def test_four_demos_preserve_constraints_and_explicit_synthetic_nature():
    out = run_demos(date(2030, 1, 2))  # synthetic dates, no future live query
    assert out["external_calls_attempted"] == 0 and out["data_nature"] == "SYNTHETIC"
    assert [v["case"] for v in out["cases"]] == ["direct", "transfer", "two-transfers", "alternatives"]
    for item in out["cases"]:
        data = item["output"]
        assert data["request"]["departure_date"] == "2030-01-02"
        assert data["data_source"]["is_simulated"]
        assert data["supplier_call"]["external_calls_attempted"] == 0
        assert "模拟数据，仅用于测试" in item["text"]
    assert out["cases"][2]["output"]["recommendations"]["preferred"]["total_fare_cny"] == "340.00"
    alt = out["cases"][-1]
    assert alt["exit_code"] == 1 and alt["output"]["status"] == "no_route"
    assert alt["output"]["alternatives"]["budget"]["query"]["max_transfers"] == 0
    assert alt["output"]["alternatives"]["transfers"]["query"]["budget"] == "500.00"


def test_unknown_demo_rejected():
    with pytest.raises(ValueError, match="未知演示"):
        run_demos(date(2030, 1, 2), "invalid")


def test_demo_entrypoint_from_other_cwd_and_evidence(tmp_path):
    output = tmp_path / "evidence"
    p = subprocess.run([sys.executable, str(ROOT / "scripts/demo_routepilot.py"), "--date", "2030-01-02",
                        "--case", "alternatives", "--format", "json", "--output-dir", str(output)],
                       cwd=tmp_path, capture_output=True)
    assert p.returncode == 0 and not p.stderr
    data = json.loads(p.stdout.decode("utf-8"))
    assert data["cases"][0]["exit_code"] == 1
    assert json.loads((output / "summary.json").read_text(encoding="utf-8"))["data_nature"] == "SYNTHETIC"
    assert "模拟数据" in (output / "alternatives.txt").read_text(encoding="utf-8")
