"""What this operating system can do, in one place. Everything else asks here instead of checking `sys.platform`.

The screenshot reader reads the text in screenshots on the device, so the lines holding a secret can be painted over:
Apple's Vision framework on macOS (a Swift helper built on the Mac), RapidOCR on Linux (Python, with models that
`redactd setup` downloads). Without it screenshots are withheld instead.

The app that shows what was hidden and asks before redacting is a menu bar app on macOS (Swift, built on the Mac) and
a system tray app on Linux (Python and Qt, redactd.ui.tray). Both read the same socket.

Global mode keeps the guard running with a launchd login item on macOS and a systemd user service on Linux.

Long output is checked on a GPU when there is one PyTorch can use: the Apple GPU on a Mac with Apple silicon, an NVIDIA
GPU (CUDA) on Linux. Everywhere else, and on Linux without PyTorch, it is checked on the CPU.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
NAME = "macOS" if MAC else "Linux" if LINUX else sys.platform
MACHINE = "this Mac" if MAC else "this computer"   # for messages
LOGIN_ITEM = "a login item" if MAC else "a systemd user service"
APP_NAME = "the menu bar app" if MAC else "the tray app"
APP_PLACE = "the menu bar" if MAC else "the system tray"
READER_FIX = "install RapidOCR in redactd's environment (`pip install rapidocr pillow`), then run `redactd setup`"
TRAY_FIX = "install PySide6 in redactd's environment (`pip install PySide6-Essentials`), then run `redactd ui`"

# Reads the text in screenshots: Apple's Vision framework, or RapidOCR and Pillow (installed with redactd on Linux)
SCREENSHOT_READER = MAC or (LINUX and all(importlib.util.find_spec(m) is not None for m in ("rapidocr", "PIL")))
MENU_BAR_APP = MAC or (LINUX and importlib.util.find_spec("PySide6") is not None)   # shows what was hidden, and asks
GLOBAL_MODE = MAC or LINUX # a launchd login item, or a systemd user service
GPU = MAC or LINUX         # a GPU path exists here: Apple GPU (mps) or NVIDIA GPU (cuda), if PyTorch can use it
GPU_NAME = "Apple GPU" if MAC else "NVIDIA GPU"
CPU_TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
DEFAULT_IMAGES = "redact" if SCREENSHOT_READER else "withhold"


def default_home() -> Path:
    if MAC:
        return Path("~/Library/Application Support/redactd").expanduser()
    return Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser() / "redactd"


def gpu_device(torch) -> str | None:
    """The PyTorch device for long output, or None to stay on the CPU."""
    if not GPU:
        return None
    if MAC:
        return "mps" if torch.backends.mps.is_available() else None
    return "cuda" if torch.cuda.is_available() else None


def nvidia_gpu() -> bool:
    """Is there an NVIDIA GPU with its driver loaded? (Without PyTorch: the driver's own files.)"""
    return LINUX and (Path("/proc/driver/nvidia/version").exists() or shutil.which("nvidia-smi") is not None)


def pytorch_fix() -> str:
    """How to install the right PyTorch into redactd's own environment, for this machine (Linux).

    PyTorch from PyPI on Linux bundles NVIDIA's CUDA libraries (about 5.4 GB installed with PyTorch), which help only with an
    NVIDIA GPU. Without one, the CPU-only build (about 800 MB installed) is all the full model needs."""
    pip = f"{sys.executable} -m pip install torch"
    if nvidia_gpu():
        return f"install PyTorch with `{pip}` (about 5.4 GB installed, with NVIDIA's CUDA libraries), then run `redactd setup` for the full weights"
    return (f"install the CPU-only PyTorch with `{pip} --index-url {CPU_TORCH_INDEX}` (about 800 MB installed; there is no NVIDIA "
            "GPU here, so the usual 5.4 GB build would add nothing), then run `redactd setup` for the full weights")


def gpu_usable() -> bool:
    """Is there a GPU that PyTorch can use here? Imports PyTorch, so it takes a second or two."""
    if not GPU or importlib.util.find_spec("torch") is None:
        return False
    try:
        import torch
    except ImportError:
        return False
    return gpu_device(torch) is not None


def open_app(app: Path, sock: Path, *, wait: bool = True):
    """Open the menu bar app (macOS) or tray app (Linux) in the background. Raises OSError where there is none.
    Opening it again when it is already open does nothing: macOS keeps one copy, and the tray app holds a lock."""
    if not MENU_BAR_APP:
        raise OSError(f"{APP_NAME} is not available on {NAME}" + ("; to fix: " + TRAY_FIX if LINUX else ""))
    if LINUX:
        subprocess.Popen([sys.executable, "-m", "redactd.ui.tray", str(sock)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return
    command = ["open", "-g", str(app), "--args", str(sock)]
    if wait:
        subprocess.run(command, check=True, capture_output=True)
    else:
        subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def not_here(what: str) -> str:
    """The message for a part that this operating system does not have yet."""
    return f"{what} is not available on {NAME} yet."
