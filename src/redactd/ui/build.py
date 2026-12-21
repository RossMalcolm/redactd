"""Build the menu bar app on this machine: one Swift file, compiled into a small app bundle."""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from redactd import __version__, paths

SOURCE = Path(__file__).with_name("RedactdBar.swift")
BINARY = paths.APP / "Contents" / "MacOS" / "redactd-bar"


def build_app(force: bool = False) -> Path:
    """Compile the app if it is missing or older than its source. Needs Apple's command line tools."""
    from redactd import system
    if not system.MENU_BAR_APP:
        raise OSError(system.not_here("The menu bar app"))
    if system.LINUX:          # the tray app is Python: nothing to build
        return Path(__file__).with_name("tray.py")
    # How the app runs redactd itself, for its global-protection switch.
    paths.HOME.mkdir(parents=True, exist_ok=True)
    (paths.HOME / "cli.json").write_text(json.dumps({
        "command": [sys.executable, "-c", "from redactd.cli import main; raise SystemExit(main())"],
        "env": {k: v for k, v in os.environ.items() if k.startswith("REDACTD_")}}))
    if not force and BINARY.exists() and BINARY.stat().st_mtime >= SOURCE.stat().st_mtime:
        return paths.APP
    BINARY.parent.mkdir(parents=True, exist_ok=True)
    (paths.APP / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleName": "redactd", "CFBundleDisplayName": "redactd", "CFBundleIdentifier": "dev.redactd.menubar",
        "CFBundleExecutable": BINARY.name, "CFBundlePackageType": "APPL", "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__, "LSMinimumSystemVersion": "13.0",
        "LSUIElement": True,  # menu bar only: no Dock icon
    }))
    subprocess.run(["swiftc", "-O", "-swift-version", "5", "-parse-as-library", "-o", str(BINARY), str(SOURCE)],
                   check=True, capture_output=True, text=True)
    # Signed for this machine only, so macOS will let it post notifications.
    subprocess.run(["codesign", "--force", "--sign", "-", str(paths.APP)], check=True, capture_output=True)
    return paths.APP
