from __future__ import annotations

import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from installer.build_macos_package import build_package


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_macos_archive_contains_executable_installers_and_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "macos.zip"
            build_package(PROJECT_ROOT, output)
            with zipfile.ZipFile(output) as archive:
                names = set(archive.namelist())
                install_name = "AAF-to-RPP-macOS/Install AAF to RPP.command"
                uninstall_name = "AAF-to-RPP-macOS/Uninstall AAF to RPP.command"
                install_info = archive.getinfo(install_name)
                install_text = archive.read(install_name)

        self.assertIn(uninstall_name, names)
        self.assertIn("AAF-to-RPP-macOS/payload/aaf_to_rpp.py", names)
        self.assertIn("AAF-to-RPP-macOS/payload/LICENSE", names)
        self.assertIn("AAF-to-RPP-macOS/payload/THIRD_PARTY_NOTICES.md", names)
        self.assertTrue((install_info.external_attr >> 16) & stat.S_IXUSR)
        self.assertNotIn(b"\r\n", install_text)
        self.assertFalse(any(".venv" in name or "__pycache__" in name for name in names))

    def test_lua_action_has_windows_and_macos_runtime_paths(self) -> None:
        action = (
            PROJECT_ROOT
            / "reaper"
            / "AAF to RPP - Convert AAF to standalone project.lua"
        ).read_text(encoding="utf-8")

        self.assertIn('IS_WINDOWS and "Scripts" or "bin"', action)
        self.assertIn('IS_WINDOWS and "python.exe" or "python3"', action)
        self.assertIn('"python3.11 -X utf8"', action)
        self.assertIn('os.getenv("TMPDIR")', action)


if __name__ == "__main__":
    unittest.main()
