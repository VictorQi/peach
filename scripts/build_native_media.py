"""在当前桌面目标上构建媒体程序和扩展，并收集锁定依赖的许可。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
NOTICES = "THIRD_PARTY_NATIVE.txt"


def license_files(package: dict) -> list[Path]:
    directory = Path(package["manifest_path"]).parent
    name, version = package["name"], package["version"]
    # 这两个 crate 没带工作区许可。版本变化时，须复核新版本对应的声明。
    if name in {"enough", "libwebp-sys"}:
        files = [ROOT / "native/picture/notices" / f"{name}-{version}.txt"]
        if name == "libwebp-sys":
            files.extend(directory / "vendor" / item for item in ("COPYING", "PATENTS"))
        return files
    files = sorted(path for path in directory.iterdir()
                   if path.name.upper().startswith(("LICENSE", "NOTICE", "COPYING", "COPYRIGHT"))
                   and path.is_file())
    if not files:
        raise ValueError(f"License missing for {name} {version}")
    return files


def locked_notices(host: str) -> str:
    metadata = subprocess.check_output(
        ["cargo", "metadata", "--locked", "--offline", "--format-version", "1", "--filter-platform", host],
        cwd=ROOT, text=True, encoding="utf-8")
    packages = [p for p in json.loads(metadata)["packages"] if p["source"]]
    if not packages:
        raise ValueError("Native dependency list is empty")
    lines = []
    for package in sorted(packages, key=lambda p: (p["name"], p["version"])):
        name, version = package["name"], package["version"]
        lines.extend((f"{name} {version} ({package['license']})", f"https://crates.io/crates/{name}/{version}"))
        for path in license_files(package):
            lines.extend((path.name, path.read_text(encoding="utf-8")))
    return "\n".join(lines) + "\n"


def build(target: Path) -> Path:
    target = target.resolve()
    info = subprocess.check_output(["rustc", "-vV"], cwd=ROOT, text=True, encoding="utf-8")
    host = next(line.removeprefix("host: ") for line in info.splitlines() if line.startswith("host: "))
    subprocess.run(["cargo", "build", "--locked", "--release", "--target-dir", str(target),
                    "-p", "peach-media", "-p", "peach-python"], cwd=ROOT, check=True,
                   env=dict(os.environ, PYO3_PYTHON=sys.executable, PYO3_BUILD_EXTENSION_MODULE="1"))
    release = target / "release"
    names = ("peach-media.exe", "_peach_native.dll") if os.name == "nt" else ("peach-media", "lib_peach_native.dylib")
    for name in names:
        if not (release / name).is_file():
            raise FileNotFoundError(release / name)
    (release / NOTICES).write_text(locked_notices(host), encoding="utf-8")
    return release


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-directory", type=Path, required=True)
    build(parser.parse_args().target_directory)
