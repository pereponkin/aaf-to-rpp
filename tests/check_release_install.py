"""Exercise the published installers on disposable GitHub runners only."""

import configparser
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

WINDOWS = sys.platform == "win32"
ACTION = "RS5734cc74400a75906e1398bdb0a5295e7fa842ae"
SCRIPT = "AAF to RPP - Convert AAF to standalone project.lua"
ASSETS = {
    "Windows-x64.exe": "ef55dc669ce5d0edc11f26018a9578e682390a16092f3b632b00b56354c895ee",
    "macOS.zip": "2b74e3f9056777f1220ba212effea794597da36d5fb800d835797c4b9acd4f6b",
}


def run_windows_setup(exe):
    """Answer only the environment and completion prompts in this Inno installer."""
    import ctypes as c
    from ctypes import wintypes as w

    ui = c.WinDLL("user32")
    callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    ui.GetDlgItem.restype = w.HWND
    ui.GetDlgItem.argtypes = [w.HWND, c.c_int]
    ui.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
    ui.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    ui.SendMessageTimeoutW.argtypes = [
        w.HWND,
        w.UINT,
        w.WPARAM,
        w.LPWSTR,
        w.UINT,
        w.UINT,
        c.c_void_p,
    ]
    seen = set()

    @callback
    def answer(hwnd, _):
        title = c.create_unicode_buffer(256)
        ui.GetWindowTextW(hwnd, title, len(title))
        if "AAF to RPP" not in title.value or hwnd in seen:
            return True
        text = c.create_unicode_buffer(2048)
        label = ui.GetDlgItem(hwnd, 65535) or ui.GetDlgItem(hwnd, -1)
        if label:
            ui.SendMessageTimeoutW(label, 13, len(text), text, 2, 500, None)
        if ui.GetDlgItem(hwnd, 6) and ui.GetDlgItem(hwnd, 7) and "pyaaf2" in text.value:
            button = 6  # IDYES
        elif ui.GetDlgItem(hwnd, 1) and "REAPER" in text.value:
            button = 1  # IDOK
        else:
            return True
        print("Setup dialog:", title.value, text.value[:300])
        ui.PostMessageW(hwnd, 0x0111, button, ui.GetDlgItem(hwnd, button))
        seen.add(hwnd)
        return True

    proc = subprocess.Popen([exe, "/SP-", "/VERYSILENT", "/NORESTART", "/LOG=install.log"])
    deadline = time.monotonic() + 150
    while proc.poll() is None and time.monotonic() < deadline:
        ui.EnumWindows(answer, 0)
        time.sleep(0.4)
    if proc.poll() != 0:
        for log in (Path("install.log"), Path(os.environ["LOCALAPPDATA"]) / "AAF to RPP/setup.log"):
            if log.exists():
                print(log.read_text(encoding="utf-8", errors="replace")[-1400:])
        raise RuntimeError(f"Installer exit {proc.poll()} (None means timeout)")


def verify_install(profile, app, kb, trial):
    script = app / "reaper" / SCRIPT
    assert "Version: 0.7.0" in script.read_text(encoding="utf-8")
    keys = kb.read_text(encoding="utf-8-sig")
    assert keys.count(ACTION) == 1 and f'"{script}"' in keys
    runtime = configparser.ConfigParser(interpolation=None)
    runtime.read(app / "runtime.ini", encoding="utf-8-sig")
    python = app / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python3")
    assert python.is_file() and Path(runtime["python"]["executable"]) == python
    version = subprocess.check_output(
        [
            python,
            "-I",
            "-c",
            "import aaf2,platform; assert aaf2.__version__=='1.7.1'; print(platform.python_version())",
        ],
        text=True,
    ).strip()
    assert runtime["python"]["version"] == version
    print(f"Pass {trial}: Python {version}, pyaaf2 1.7.1, one action in {profile}")
    work = Path(os.environ["RUNNER_TEMP"]) / f"Тест AAF {trial}"
    work.mkdir()
    # Use the repository only to generate an input. Run the installed CLI outside it.
    fixture = (
        "from test_aaf_to_rpp import Path,write_wav,create_linked_audio_aaf; "
        "import sys; p=Path(sys.argv[1]); w=p/'audio.wav'; write_wav(w, 10); "
        "create_linked_audio_aaf(p/'test.aaf',w,channel_colors=((65535,0,0),()))"
    )
    subprocess.run([python, "-c", fixture, work], check=True, cwd=Path(__file__).parent)
    subprocess.run(
        [python, "-E", "-s", "-X", "utf8", app / "aaf_to_rpp.py", "--input", work / "test.aaf"],
        check=True,
        cwd=work,
    )
    data = (work / "test_from_aaf.rpp").read_text(encoding="utf-8")
    report = json.loads((work / "test_from_aaf.report.json").read_text(encoding="utf-8"))
    assert report["items"] == report["media"]["online"] == 1
    assert report["media"]["offline"] == 0
    sources = re.findall(r'<SOURCE (\w+)\s+FILE "([^"]+)"', data)
    assert len(sources) == 1 and sources[0][0] == "WAVE"
    assert Path(sources[0][1]).samefile(work / "audio.wav")
    assert "COLOR 16777471\n" in data
    print("Converted 1 online .wav -> WAVE with the expected clip color")


def main():
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or sys.platform not in (
        "win32",
        "darwin",
    ):
        raise SystemExit("Only run on disposable GitHub-hosted Windows or macOS runners")
    print(platform.platform(), platform.machine())
    suffix = "Windows-x64.exe" if WINDOWS else "macOS.zip"
    asset = Path("dist").resolve() / ("AAF-to-RPP-Setup-" + suffix)
    if hashlib.sha256(asset.read_bytes()).hexdigest() != ASSETS[suffix]:
        raise RuntimeError("Unexpected release asset digest")
    print("Verified SHA-256:", asset.name)
    base = Path(os.environ["APPDATA"]) if WINDOWS else Path.home() / "Library/Application Support"
    profile = base / "REAPER"
    profile.mkdir(exist_ok=False)
    (profile / "reaper.ini").write_text("[REAPER]\n", encoding="utf-8")
    app = profile / "Scripts/AAF to RPP"
    kb = profile / "reaper-kb.ini"
    if not WINDOWS:
        subprocess.run(["unzip", "-q", asset, "-d", asset.parent], check=True)
        package = asset.parent / "AAF-to-RPP-macOS"
    for trial in (1, 2):
        if WINDOWS:
            run_windows_setup(asset)
        else:
            subprocess.run([package / "Install AAF to RPP.command"], input=b"y\ny\n", check=True)
        verify_install(profile, app, kb, trial)
        if trial == 1:
            with kb.open("a", encoding="utf-8") as handle:
                handle.write("KEY 1 65 40044 0\n")
    assert (profile / "reaper-kb.ini.aaf-to-rpp.backup").is_file()
    if WINDOWS:
        (uninstaller,) = app.glob("unins*.exe")
        subprocess.run(
            [uninstaller, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True, timeout=100
        )
    else:
        subprocess.run([package / "Uninstall AAF to RPP.command"], input=b"y\n", check=True)
    keys = kb.read_text(encoding="utf-8-sig")
    assert ACTION not in keys and "KEY 1 65 40044 0" in keys
    assert not (app / "aaf_to_rpp.py").exists() and not (app / ".venv").exists()
    print("Uninstalled. REAPER key binding preserved.")


if __name__ == "__main__":
    main()
