"""What the guard has redacted, for the menu bar app and `redactd events`.

Events live only in this process's memory: the newest 200, gone when redactd stops. Nothing here is written to disk.
A client connects to a Unix socket that only the current user can open, and gets one JSON object per line. The
list it gets shows where each secret was and its first four characters; the full value is sent only when the client
asks for one event by id.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections import deque
from pathlib import Path

KEEP = 200
MANY = 20             # one tool output lists at most this many values; the rest are counted in one line
CONTEXT = 70          # characters of the line shown on each side of a hidden value
HIDDEN = "█" * 6  # stands in for the value in the context line


def context(text: str, a: int, b: int) -> str:
    """The line the value was on, with the value replaced, cut to a readable width."""
    start = max(text.rfind("\n", 0, a) + 1, a - CONTEXT)
    end = text.find("\n", b)
    end = min(len(text) if end < 0 else end, b + CONTEXT)
    return (("…" if start > 0 and text[start - 1] != "\n" else "") + text[start:a] + HIDDEN + text[b:end]
            + ("…" if end < len(text) and text[end] != "\n" else "")).strip()


def preview(value: str) -> str:
    return value[:4] + "…"


class Events:
    def __init__(self, keep: int = KEEP):
        self.items: deque[dict] = deque(maxlen=keep)
        self.lock, self.next_id = threading.Lock(), 1
        self.loop: asyncio.AbstractEventLoop | None = None
        self.listeners: set[asyncio.Queue] = set()
        self.apps: set[asyncio.Queue] = set()      # listeners that can show a question (the menu bar app)
        self.pending: dict[int, dict] = {}         # questions waiting for an answer
        self.next_ask = 1
        self.policy = None                         # a redactd.pii.Policy: the per-kind settings the app can show and change

    # ---- called by the redactor, from a worker thread

    def add(self, kind: str, value: str = "", where: str = "", command: str | None = None, **extra) -> dict:
        """kind: text | screenshot | screenshot_withheld. `value` stays in memory and is never part of public()."""
        with self.lock:
            e = {"id": self.next_id, "ts": time.time(), "kind": kind, "command": (command or "")[:300], "where": where[:400],
                 "preview": preview(value) if value else "", "length": len(value), **extra, "_value": value}
            self.next_id += 1
            self.items.append(e)
        if self.loop and self.listeners:
            self.loop.call_soon_threadsafe(self._tell, e)
        return e

    def text(self, text: str, spans, command: str | None, tool: str = "", path: str = "", cwd: str = "", status: str = "redacted"):
        """`path` is the file the tool was asked for, `cwd` the folder the agent works in, `line` the line of the output.

        A span is [start, end] or [start, end, {what, status, placeholder}] with its own details.
        """
        source = {"tool": tool[:60], "path": path[:500], "cwd": cwd[:500]}
        for a, b, *more in spans[:MANY]:
            self.add("text", text[a:b], context(text, a, b), command, **source, **{"status": status, **(more[0] if more else {})},
                     line=text.count("\n", 0, a) + 1, lines=text.count("\n") + 1)
        if len(spans) > MANY:
            self.add("text", "", f"and {len(spans) - MANY} more in the same output", command, **source, status=status)

    def screenshot(self, lines: list[str], withheld: bool = False, tool: str = "", path: str = "", cwd: str = ""):
        """`lines` are the lines of text the screenshot reader found a secret on; each whole line was painted over."""
        source = {"tool": tool[:60], "path": path[:500], "cwd": cwd[:500]}
        if withheld:
            self.add("screenshot_withheld", where="A screenshot could not be checked and was replaced with a note.", **source)
        for line in lines:
            self.add("screenshot", line, "Painted over before the screenshot was sent.", **source)

    # ---- shared

    @staticmethod
    def public(e: dict) -> dict:
        return {k: v for k, v in e.items() if not k.startswith("_")}

    def recent(self) -> list[dict]:
        with self.lock:
            return [self.public(e) for e in self.items]

    def value(self, ident) -> str | None:
        with self.lock:
            return next((e["_value"] for e in self.items if e["id"] == ident), None)

    def clear(self):
        with self.lock:
            self.items.clear()

    def ask(self, items: list[dict], timeout: float) -> str | None:
        """Ask the user, through the menu bar app, whether to redact. Blocks the calling thread.

        Returns "allow", "redact", or None when no app is open or nobody answered in time.
        """
        if not (self.loop and self.apps and items):
            return None
        done = threading.Event()
        with self.lock:
            ident, self.next_ask = self.next_ask, self.next_ask + 1
            q = self.pending[ident] = {"done": done, "answer": None,
                                       "message": {"type": "ask", "ask": ident, "deadline": time.time() + timeout, "items": items}}
        self.loop.call_soon_threadsafe(self._send, q["message"], True)
        done.wait(timeout)
        with self.lock:
            answer = self.pending.pop(ident)["answer"]
        self.loop.call_soon_threadsafe(self._send, {"type": "ask_done", "ask": ident, "answer": answer}, True)
        return answer

    def answer(self, ident, allow: bool):
        with self.lock:
            q = self.pending.get(ident)
            if q and q["answer"] is None:
                q["answer"] = "allow" if allow is True else "redact"
                q["done"].set()

    def settings(self) -> dict:
        """Each kind's setting, for the app: {"type": "settings", "modes": {"secret": "ask", "email": "ask", ...}}."""
        from redactd.pii import CONTROLS
        p = self.policy
        return {"type": "settings", "modes": p.modes() if p else {}, "names": CONTROLS}

    def _send(self, message: dict, apps_only: bool = False):
        for q in list(self.apps if apps_only else self.listeners):
            q.put_nowait(message)

    def _tell(self, e: dict):
        for q in list(self.listeners):
            q.put_nowait({"type": "event", **self.public(e)})

    # ---- the socket

    async def serve(self, path: Path, hello: dict):
        """Listen on a Unix socket readable only by this user."""
        self.loop = asyncio.get_running_loop()
        path.unlink(missing_ok=True)
        old = os.umask(0o177)
        try:
            server = await asyncio.start_unix_server(lambda r, w: self._client(r, w, hello), path=str(path))
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        return server

    async def _client(self, reader, writer, hello: dict):
        q: asyncio.Queue = asyncio.Queue()
        send = lambda obj: writer.write((json.dumps(obj) + "\n").encode())
        send({"type": "hello", **hello})
        for e in self.recent():
            send({"type": "event", "backlog": True, **e})
        send(self.settings())
        send({"type": "ready"})
        self.listeners.add(q)

        async def push():
            while True:
                send(await q.get())
                await writer.drain()
        pusher = asyncio.create_task(push())
        try:
            await writer.drain()
            while line := await reader.readline():
                try:
                    ask = json.loads(line)
                except ValueError:
                    continue
                if "reveal" in ask:
                    send({"type": "value", "id": ask["reveal"], "value": self.value(ask["reveal"])})
                elif ask.get("app"):          # the menu bar app: it can show questions
                    self.apps.add(q)
                    with self.lock:
                        waiting = [p["message"] for p in self.pending.values() if p["answer"] is None]
                    for message in waiting:
                        send(message)
                elif "answer" in ask:
                    self.answer(ask["answer"], ask.get("allow"))
                elif "set" in ask:            # {"set": "email", "mode": "always"}; every open client hears the result
                    if self.policy and self.policy.set(str(ask["set"]), str(ask.get("mode"))):
                        self._send(self.settings())
                    else:
                        send(self.settings())
                elif ask.get("settings"):     # the file may have been changed with `redactd pii`
                    send(self.settings())
                elif ask.get("clear"):
                    self.clear()
                    send({"type": "cleared"})
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            pusher.cancel()
            self.listeners.discard(q)
            self.apps.discard(q)
            writer.close()


def ask(path: Path, request: dict | None = None, wait: float = 3.0) -> list[dict]:
    """Small blocking client: the hello line, the backlog, and the reply to one request."""
    import socket
    out = []
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(wait)
        s.connect(str(path))
        f = s.makefile("rwb")
        while (line := f.readline()):
            out.append(json.loads(line))
            if out[-1]["type"] == "ready":
                break
        if request:
            f.write((json.dumps(request) + "\n").encode())
            f.flush()
            out.append(json.loads(f.readline()))
    return out
