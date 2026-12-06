"""Build a reviewable source delivery ZIP from an explicit safe allowlist.

No network, credentials, raw supplier observations, user imports or reports are
read. This prepares local artifacts; it does not publish or create a Git commit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PATTERNS = ("src/**/*.py", "scripts/**/*.py", "tests/**/*.py", "personal/*.py", "personal/*.cmd",
            "tests/fixtures/real_contract_synthetic.json", "examples/**/*.py", "examples/**/*.json",
            "examples/**/*.csv", "templates/**/*.csv", "templates/**/*.json", "docs/*.md",
            ".codeartsdoer/skills/routepilot/SKILL.md", ".codeartsdoer/skills/routepilot/scripts/*.py",
            ".codeartsdoer/skills/routepilot/references/*.md", ".codeartsdoer/skills/routepilot/examples/*.json")
TOP_FILES = ("pyproject.toml", "requirements.txt", "requirements-dev.txt", ".gitignore")
EXCLUDED = ["all user data/ and runtime caches/databases", "all reports/ and temporary diagnostic outputs",
            "tests/fixtures/juhe/: private historical API sample; redistribution permission unconfirmed",
            "data/reference/: supplier station catalog; redistribution permission unconfirmed",
            "environment files, keys, logs, VCS metadata, virtual environments and build outputs"]


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def collect_source(root: Path) -> dict[str, bytes]:
    root = root.resolve()
    candidates = {root / name for name in TOP_FILES}
    for pattern in PATTERNS:
        candidates.update(root.glob(pattern))
    files = {}
    for path in sorted(candidates):
        name = path.relative_to(root).as_posix()
        if "__pycache__" in path.parts:
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("提交包拒绝符号链接或项目外文件")
        if not path.is_file():
            raise ValueError(f"提交必需文件缺失：{name}")
        files[name] = path.read_bytes()
    # A concise standalone guide replaces the workspace's historical README
    # whose links include old private reports intentionally omitted from ZIP.
    files["README.md"] = (root / "docs/submission.md").read_bytes()
    return files


def package_source(root: Path, output: Path) -> dict:
    files = collect_source(root)
    version = tomllib.loads(files["pyproject.toml"].decode("utf-8"))["project"]["version"]
    manifest = {"schema_version": 1, "project": "RoutePilot", "version": version,
        "release_type": "offline-reviewable-source", "real_api_calls": 0,
        "private_samples_included": False, "excluded": EXCLUDED,
        "reproducible_test_command": "python -m pytest -q --ignore=tests/test_juhe.py",
        "full_workspace_tests": "Require operator-supplied private historical Juhe fixture; not bundled",
        "files": [{"path": name, "bytes": len(content), "sha256": digest(content)}
                  for name, content in sorted(files.items())]}
    files["submission_manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            info = ZipInfo("routepilot/" + name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)
    return {"file": output.name, "bytes": output.stat().st_size,
            "sha256": digest(output.read_bytes()), "files": len(files)}


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from scripts.package_routepilot_skill import package_skill

    parser = argparse.ArgumentParser(description="准备本地RoutePilot源码/Skill提交包；不联网、不发布")
    parser.add_argument("--output-dir", type=Path, default=Path("dist/submission"))
    args = parser.parse_args(argv)
    source = package_source(root, args.output_dir / "routepilot-source.zip")
    skill_path = args.output_dir / "routepilot-skill.zip"
    package_skill(root / ".codeartsdoer/skills/routepilot", skill_path)
    skill = {"file": skill_path.name, "bytes": skill_path.stat().st_size,
             "sha256": digest(skill_path.read_bytes())}
    result = {"schema_version": 1, "source": source, "skill": skill, "published": False,
              "private_samples_included": False, "real_api_calls": 0}
    (args.output_dir / "checksums.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
