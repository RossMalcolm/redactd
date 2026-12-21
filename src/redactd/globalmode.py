"""Global mode: every Claude Code session goes through the guard, however it was started.

Two things are changed on this machine, and `disable` undoes both:

- Claude Code's own user settings file gets the proxy variables in its `env` block. Claude Code applies that block to
  every session it starts (terminal, desktop app, editor), so no session needs `redactd run`.
- A login item keeps the guard running, because with those variables set a Claude Code session cannot reach its
  provider unless the guard is up. On macOS it is a launchd agent; on Linux, a systemd user service, plus an
  autostart entry that opens the tray app when you log in (the launchd agent opens the menu bar app itself).

Only keys this module set are touched again; a value the user changed afterwards is left alone.
"""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

from redactd import paths, system

LABEL = os.environ.get("REDACTD_LAUNCH_LABEL") or "dev.redactd.guard"
SETTINGS = Path(os.environ.get("REDACTD_CLAUDE_SETTINGS") or "~/.claude/settings.json").expanduser()
AGENTS = Path(os.environ.get("REDACTD_LAUNCH_AGENTS") or "~/Library/LaunchAgents").expanduser()
PLIST = AGENTS / f"{LABEL}.plist"
UNITS = Path(os.environ.get("REDACTD_SYSTEMD_UNITS")
             or Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "systemd" / "user").expanduser()
UNIT = UNITS / f"{LABEL}.service"
AUTOSTART = Path(os.environ.get("REDACTD_AUTOSTART")
                 or Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "autostart").expanduser() / f"{LABEL}.tray.desktop"
STATE = paths.HOME / "global.json"          # what was set, so it can be undone exactly
BACKUP = SETTINGS.with_name(SETTINGS.name + ".before-redactd")


def is_on() -> bool:
    return STATE.exists()


def state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _read_settings() -> dict:
    if not SETTINGS.exists():
        return {}
    try:
        data = json.loads(SETTINGS.read_text())
    except ValueError as e:
        raise SystemExit(f"{SETTINGS} is not valid JSON ({e}); fix it first. Nothing was changed.")
    if not isinstance(data, dict) or not isinstance(data.get("env", {}), dict):
        raise SystemExit(f"{SETTINGS} does not have the expected shape. Nothing was changed.")
    return data


def _write_settings(data: dict):
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS.with_name(SETTINGS.name + ".redactd-tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    if SETTINGS.exists():
        shutil.copymode(SETTINGS, tmp)
    tmp.replace(SETTINGS)


def set_claude_env(env: dict) -> dict:
    """Add `env` to Claude Code's settings. Returns the earlier value of each key (None if it had none)."""
    data = _read_settings()
    if SETTINGS.exists() and not BACKUP.exists():
        shutil.copy2(SETTINGS, BACKUP)
    block = data.setdefault("env", {})
    before = {k: block.get(k) for k in env}
    block.update(env)
    _write_settings(data)
    return before


def unset_claude_env(ours: dict, before: dict):
    """Take our keys out again, putting back what was there. A key the user has since changed is left alone."""
    if not SETTINGS.exists():
        return
    data = _read_settings()
    block = data.get("env", {})
    for k, v in ours.items():
        if block.get(k) == v:
            if before.get(k) is None:
                block.pop(k, None)
            else:
                block[k] = before[k]
    if not block:
        data.pop("env", None)
    _write_settings(data)


def plist(command: list[str]) -> bytes:
    env = {k: v for k, v in os.environ.items() if k.startswith("REDACTD_")}
    return plistlib.dumps({
        "Label": LABEL, "ProgramArguments": command, "RunAtLoad": True, "KeepAlive": True, "ProcessType": "Interactive",
        "StandardOutPath": str(paths.LOG), "StandardErrorPath": str(paths.LOG), **({"EnvironmentVariables": env} if env else {})})


def _quote(arg: str) -> str:
    """One argument for a systemd ExecStart= or Environment= line: quoted, with systemd's own % and $ escaped."""
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def unit(command: list[str]) -> str:
    """The systemd user service: start at login, restart if it stops, log where `redactd start` logs."""
    env = {**{k: v for k, v in os.environ.items() if k.startswith("REDACTD_")}, "REDACTD_HOME": str(paths.HOME)}
    lines = ["[Unit]", "Description=redactd: keeps secrets out of what coding agents send to their model provider", "",
             "[Service]", "ExecStart=" + " ".join(_quote(a) for a in command), "Restart=always", "RestartSec=2",
             *(f"Environment={_quote(f'{k}={v}')}" for k, v in sorted(env.items())),
             f"StandardOutput=append:{paths.LOG}", f"StandardError=append:{paths.LOG}", "",
             "[Install]", "WantedBy=default.target", ""]
    return "\n".join(lines)


def _desktop_quote(arg: str) -> str:
    """One argument for a desktop entry's Exec= line: quoted as the XDG spec asks, % doubled."""
    for c in "\\\"`$":
        arg = arg.replace(c, "\\" + c)
    return '"' + arg.replace("\\", "\\\\").replace("%", "%%") + '"'


def autostart(sock: Path) -> str:
    """The XDG autostart entry that opens the tray app at login (Linux)."""
    command = " ".join(_desktop_quote(a) for a in (sys.executable, "-m", "redactd.ui.tray", str(sock)))
    env = " ".join(_desktop_quote(f"{k}={v}") for k, v in sorted({**{k: v for k, v in os.environ.items() if k.startswith("REDACTD_")},
                                                                 "REDACTD_HOME": str(paths.HOME)}.items()))
    return ("[Desktop Entry]\nType=Application\nName=redactd\nComment=What redactd hid, and its questions before it redacts\n"
            f"Exec=env {env} {command}\nIcon=security-high\nTerminal=false\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\n")


def service_file() -> Path:
    """The login item's file: a launchd plist on macOS, a systemd unit on Linux."""
    return PLIST if system.MAC else UNIT


def _run(*command) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(command, 1, "", str(e))


def _start_service() -> subprocess.CompletedProcess:
    if system.MAC:
        domain = f"gui/{os.getuid()}"
        _run("launchctl", "bootout", f"{domain}/{LABEL}")
        return _run("launchctl", "bootstrap", domain, str(PLIST))
    _run("systemctl", "--user", "daemon-reload")
    return _run("systemctl", "--user", "enable", "--now", UNIT.name)


def _stop_service():
    if system.MAC:
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}")
    else:
        _run("systemctl", "--user", "disable", "--now", UNIT.name)


def enable(env: dict, command: list[str], service: bool = True):
    """Turn global mode on. `env` is what an agent needs to use the guard; `command` starts the guard.
    service=False writes the login item without starting it (for tests)."""
    before = set_claude_env(env)
    STATE.write_text(json.dumps({"env": env, "before": before, "settings": str(SETTINGS), "since": time.time()}))
    path = service_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    if system.MAC:
        path.write_bytes(plist(command))
    else:
        path.write_text(unit(command))
        if system.MENU_BAR_APP:
            AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
            AUTOSTART.write_text(autostart(paths.SOCK))
    if service:
        r = _start_service()
        if r.returncode:
            disable(service=False)
            if not system.MAC:
                _run("systemctl", "--user", "daemon-reload")
            raise SystemExit(f"could not add the login item ({r.stderr.strip() or r.returncode}). Nothing was changed.")


def disable(service: bool = True):
    s = state()
    if service:
        _stop_service()
    service_file().unlink(missing_ok=True)
    AUTOSTART.unlink(missing_ok=True)
    if service and not system.MAC:
        _run("systemctl", "--user", "daemon-reload")
    if s:
        unset_claude_env(s.get("env", {}), s.get("before", {}))
    STATE.unlink(missing_ok=True)


def problems() -> list[str]:
    """What is wrong with global mode right now, for `doctor`. Empty when it is healthy or off."""
    if not is_on():
        return []
    out, s = [], state()
    if not service_file().exists():
        out.append("the login item is gone, so the guard will not start by itself")
    try:
        block = json.loads(SETTINGS.read_text()).get("env", {}) if SETTINGS.exists() else {}
    except ValueError:
        block = {}
    if block.get("HTTPS_PROXY") != s.get("env", {}).get("HTTPS_PROXY"):
        out.append(f"{SETTINGS} no longer points Claude Code at the guard")
    return out
