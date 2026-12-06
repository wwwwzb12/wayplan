"""Build a portable CodeArts Skill with the SAME engine sources in a ZIP.

Only original Python source files are bundled: no supplier responses, imported
data, credentials, caches or dependencies. The runtime is imported in place;
there is no second implementation of route search and no extraction at run time.
"""

from io import BytesIO
from pathlib import Path
import json
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            info = ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)
    return buffer.getvalue()


def _runtime_sources(skill: Path) -> dict[str, bytes]:
    for root in (skill, *skill.parents):
        source = root / "src/routepilot"
        if (root / "pyproject.toml").is_file() and (source / "search.py").is_file():
            files = {}
            for path in sorted(source.rglob("*.py")):
                if "__pycache__" in path.parts:
                    continue
                if path.is_symlink() or not path.resolve().is_relative_to(source.resolve()):
                    raise ValueError("Skill运行时拒绝符号链接或源码外文件")
                files[path.relative_to(source.parent).as_posix()] = path.read_bytes()
            if "routepilot/__init__.py" not in files:
                raise ValueError("Skill运行时缺少routepilot包入口")
            return files
    raise ValueError("找不到原RoutePilot源码，不能生成可独立运行的Skill包")


def package_skill(skill: Path, output: Path) -> dict[str, int | str]:
    skill = skill.resolve()
    if not (skill / "SKILL.md").is_file():
        raise ValueError("Skill 缺少 SKILL.md")
    files = [skill / "SKILL.md"]
    for folder, suffix in (("scripts", ".py"), ("references", ".md"), ("examples", ".json")):
        files.extend(sorted((skill / folder).glob(f"*{suffix}")))
    runtime = _runtime_sources(skill)
    content = {}
    for path in files:
        if path.is_symlink() or not path.resolve().is_relative_to(skill):
            raise ValueError("Skill包拒绝符号链接或目录外文件")
        relative = path.relative_to(skill)
        content[(Path(skill.name) / relative).as_posix()] = path.read_bytes()
    content[f"{skill.name}/assets/routepilot-runtime.zip"] = _zip_bytes(runtime)
    packaged = _zip_bytes(content)
    if len(packaged) >= 5_000_000:
        raise ValueError("导入包大于本工具的 5,000,000 字节上限")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(packaged)
    return {"path": str(output.resolve()), "files": len(content), "bytes": len(packaged),
            "runtime_python_files": len(runtime)}


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    print(json.dumps(package_skill(root / ".codeartsdoer/skills/routepilot",
                                   root / "dist/routepilot-skill.zip"), ensure_ascii=True))
