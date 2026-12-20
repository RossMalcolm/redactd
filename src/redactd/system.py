"""What this operating system can do, in one place. Everything else asks here instead of checking `sys.platform`.

macOS has everything. On Linux, text is guarded by the same guard, and two parts are not there yet:

- the screenshot reader (it uses Apple's Vision framework), so screenshots are withheld by default;
- the menu bar app, so redactd redacts without asking first and `redactd ui` does not work.

Global mode keeps the guard running with a launchd login item on macOS and a systemd user service on Linux.

Long output is checked on the Apple GPU on a Mac with Apple silicon, and on the CPU everywhere else.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
NAME = "macOS" if MAC else "Linux" if LINUX else sys.platform
MACHINE = "this Mac" if MAC else "this computer"   # for messages
LOGIN_ITEM = "a login item" if MAC else "a systemd user service"

SCREENSHOT_READER = MAC    # Apple's Vision framework reads the text in screenshots
MENU_BAR_APP = MAC         # shows what was hidden, and the question before redacting
GLOBAL_MODE = MAC or LINUX # a launchd login item, or a systemd user service
GPU = MAC                  # long output on the Apple GPU; there is no other GPU path yet
GPU_NAME = "Apple GPU"
DEFAULT_IMAGES = "redact" if SCREENSHOT_READER else "withhold"


def default_home() -> Path:
    if MAC:
        return Path("~/Library/Application Support/redactd").expanduser()
    return Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser() / "redactd"


def gpu_device(torch) -> str | None:
    """The PyTorch device for long output, or None to stay on the CPU."""
    return "mps" if GPU and torch.backends.mps.is_available() else None


def open_app(app: Path, sock: Path, *, wait: bool = True):
    """Open the menu bar app in the background. Raises OSError where there is none."""
    if not MENU_BAR_APP:
        raise OSError(f"the menu bar app is not available on {NAME} yet")
    command = ["open", "-g", str(app), "--args", str(sock)]
    if wait:
        subprocess.run(command, check=True, capture_output=True)
    else:
        subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def not_here(what: str) -> str:
    """The message for a part that this operating system does not have yet."""
    return f"{what} is not available on {NAME} yet."
