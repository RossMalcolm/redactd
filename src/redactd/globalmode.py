"""Global mode: every Claude Code session goes through the guard, however it was started.

Two things are changed on this Mac, and `disable` undoes both:

- Claude Code's own user settings file gets the proxy variables in its `env` block. Claude Code applies that block to
  every session it starts (terminal, desktop app, editor), so no session needs `redactd run`.
- A login item (a launchd agent) keeps the guard running, because with those variables set a Claude Code session
  cannot reach its provider unless the guard is up.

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

from redactd import paths

LABEL = os.environ.get("REDACTD_LAUNCH_LABEL") or "dev.redactd.guard"
SETTINGS = Path(os.environ.get("REDACTD_CLAUDE_SETTINGS") or "~/.claude/settings.json").expanduser()
AGENTS = Path(os.environ.get("REDACTD_LAUNCH_AGENTS") or "~/Library/LaunchAgents").expanduser()
PLIST = AGENTS / f"{LABEL}.plist"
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


def _launchctl(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def enable(env: dict, command: list[str], launchd: bool = True):
    """Turn global mode on. `env` is what an agent needs to use the guard; `command` starts the guard."""
    before = set_claude_env(env)
    STATE.write_text(json.dumps({"env": env, "before": before, "settings": str(SETTINGS), "since": time.time()}))
    AGENTS.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plist(command))
    if launchd:
        domain = f"gui/{os.getuid()}"
        _launchctl("bootout", f"{domain}/{LABEL}")
        r = _launchctl("bootstrap", domain, str(PLIST))
        if r.returncode:
            disable(launchd=False)
            raise SystemExit(f"could not add the login item ({r.stderr.strip() or r.returncode}). Nothing was changed.")


def disable(launchd: bool = True):
    s = state()
    if launchd:
        _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    PLIST.unlink(missing_ok=True)
    if s:
        unset_claude_env(s.get("env", {}), s.get("before", {}))
    STATE.unlink(missing_ok=True)


def problems() -> list[str]:
    """What is wrong with global mode right now, for `doctor`. Empty when it is healthy or off."""
    if not is_on():
        return []
    out, s = [], state()
    if not PLIST.exists():
        out.append("the login item is gone, so the guard will not start by itself")
    try:
        block = json.loads(SETTINGS.read_text()).get("env", {}) if SETTINGS.exists() else {}
    except ValueError:
        block = {}
    if block.get("HTTPS_PROXY") != s.get("env", {}).get("HTTPS_PROXY"):
        out.append(f"{SETTINGS} no longer points Claude Code at the guard")
    return out
