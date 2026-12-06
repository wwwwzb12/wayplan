"""Build the local Windows personal app from an explicit, data-free allowlist."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from scripts.package_routepilot_skill import _runtime_sources, _zip_bytes

ROOT = Path(__file__).resolve().parents[1]
SKILL = ".codeartsdoer/skills/routepilot"
FILE_MAP = {
    "personal/__init__.py": "personal/__init__.py",
    "personal/service.py": "personal/service.py",
    "personal/app.py": "personal/app.py",
    "启动RoutePilot.cmd": "personal/launch.cmd",
    "README.md": "docs/personal.md",
    "skill/routepilot/scripts/plan_route.py": f"{SKILL}/scripts/plan_route.py",
}
RUNTIME = "skill/routepilot/assets/routepilot-runtime.zip"


def collect_personal(root: Path) -> dict[str, bytes]:
    root = root.resolve()
    files: dict[str, bytes] = {}
    for target, relative in FILE_MAP.items():
        source = root / relative
        if source.is_symlink() or not source.resolve().is_relative_to(root):
            raise ValueError(f"个人版不打包符号链接或项目外文件：{relative}")
        if not source.is_file():
            raise ValueError(f"个人版缺少必需文件：{relative}")
        files[target] = source.read_bytes()
    # ASCII commands work across Windows code pages; use native CRLF in the ZIP.
    launcher = "启动RoutePilot.cmd"
    files[launcher] = files[launcher].replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    skill = root / SKILL
    source_tree = root / "src/routepilot"
    if (skill.is_symlink() or source_tree.is_symlink()
            or not skill.resolve().is_relative_to(root)
            or not source_tree.resolve().is_relative_to(root)):
        raise ValueError("个人版运行时必须来自项目内的原RoutePilot源码")
    files[RUNTIME] = _zip_bytes(_runtime_sources(skill))
    return files


def _check_destination(directory: Path, output: Path, files: dict[str, bytes]) -> None:
    # Do not reuse an unrelated or contaminated directory, and never delete it.
    # Only an existing copy with these same known paths may be rebuilt in place.
    if directory.is_symlink() or not directory.resolve().is_relative_to(output):
        raise ValueError("个人版输出目录不能是符号链接或重定向到指定输出路径外")
    if not directory.exists():
        return
    if not directory.is_dir():
        raise ValueError("RoutePilot输出路径已被文件占用，请选择其他输出目录")
    parents = {p.as_posix() for name in files for p in Path(name).parents if p != Path(".")}
    for path in directory.rglob("*"):
        name = path.relative_to(directory).as_posix()
        if path.is_symlink() or not path.resolve().is_relative_to(directory):
            raise ValueError("个人版输出目录含链接，请选择新的输出目录")
        if not ((name in files and path.is_file()) or (name in parents and path.is_dir())):
            raise ValueError("个人版输出目录含额外文件，请保留原文件并选择新的输出目录")


def package_personal(root: Path, output_dir: Path) -> dict[str, int | str]:
    files = collect_personal(root)
    output_dir = output_dir.resolve()
    directory = output_dir / "RoutePilot"
    archive = output_dir / "RoutePilot-personal.zip"
    checksum = output_dir / "SHA256SUMS.txt"
    _check_destination(directory, output_dir, files)
    for target in (archive, checksum):
        if (target.is_symlink() or not target.resolve().is_relative_to(output_dir)
                or (target.exists() and not target.is_file())):
            raise ValueError(f"个人版输出文件不可用：{target.name}")

    entries = {f"RoutePilot/{name}": content for name, content in files.items()}
    packaged = _zip_bytes(entries)
    archive_hash = sha256(packaged).hexdigest()
    for name, content in files.items():
        destination = directory / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    archive.write_bytes(packaged)
    checksums = [f"{archive_hash}  {archive.name}",
                 *(f"{sha256(content).hexdigest()}  {name}" for name, content in sorted(entries.items()))]
    checksum.write_text("\n".join(checksums) + "\n", encoding="utf-8")
    return {"directory": str(directory), "archive": str(archive), "sha256": archive_hash,
            "bytes": len(packaged), "files": len(files), "checksums": str(checksum)}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="构建本地RoutePilot个人版目录和ZIP，不联网")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist/personal")
    args = parser.parse_args(argv)
    try:
        result = package_personal(ROOT, args.output_dir)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
