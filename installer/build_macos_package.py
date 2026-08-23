from __future__ import annotations

import argparse
import time
import zipfile
from pathlib import Path


PROJECT_FILES = (
    "aaf_reader.py",
    "aaf_to_rpp.py",
    "aaf_to_rpp_lib.py",
    "media_resolver.py",
    "rpp_writer.py",
    "timeline_normalizer.py",
    "README.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "reaper/AAF to RPP - Convert AAF to standalone project.lua",
)
INSTALLER_FILES = (
    "Install AAF to RPP.command",
    "Uninstall AAF to RPP.command",
)


def add_file(
    archive: zipfile.ZipFile,
    source: Path,
    destination: str,
    mode: int,
) -> None:
    info = zipfile.ZipInfo(destination)
    info.date_time = time.localtime(source.stat().st_mtime)[:6]
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = mode << 16
    archive.writestr(info, source.read_bytes())


def build_package(project_root: Path, output: Path) -> Path:
    macos_dir = project_root / "installer" / "macos"
    required = [project_root / path for path in PROJECT_FILES]
    required.extend(macos_dir / path for path in INSTALLER_FILES)
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError("Missing package files: " + ", ".join(missing))

    output.parent.mkdir(parents=True, exist_ok=True)
    root = "AAF-to-RPP-macOS"
    with zipfile.ZipFile(output, "w") as archive:
        for filename in INSTALLER_FILES:
            add_file(archive, macos_dir / filename, f"{root}/{filename}", 0o755)
        for relative in PROJECT_FILES:
            add_file(
                archive,
                project_root / relative,
                f"{root}/payload/{relative}",
                0o644,
            )
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the macOS installer ZIP.")
    parser.add_argument(
        "--output",
        type=Path,
        help="Output ZIP path. Defaults to dist/AAF-to-RPP-Setup-macOS.zip.",
    )
    args = parser.parse_args()
    project_root = Path(__file__).resolve().parents[1]
    output = args.output or project_root / "dist" / "AAF-to-RPP-Setup-macOS.zip"
    built = build_package(project_root, output)
    print(built)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
