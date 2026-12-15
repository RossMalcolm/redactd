"""The redactd background process: one local proxy with the guard inside it.

It listens on 127.0.0.1 only. Traffic to the model providers in `paths.HOSTS` is decrypted on this machine, tool
output and screenshots in it are redacted, and it is sent on. Traffic to any other host passes through untouched and
still encrypted. Nothing an agent sends is written to disk: the log and `stats.json` hold counts and timings only.

If the guard fails on a request, the request is refused instead of sent.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import threading
import time

from redactd import __version__, paths
from redactd.events import Events
from redactd.proxy.redact import Redactor

COUNTED = ("strings", "redacted", "pii", "images", "images_redacted", "images_withheld")


class Stats:
    def __init__(self, port: int, images: str, long_output: str = "CPU", ask: bool = False):
        self.data = {"version": __version__, "pid": os.getpid(), "port": port, "screenshots": images, "long_output": long_output, "ask": ask,
                     "started": time.time(),
                     "last": None, "requests": 0, "errors": 0, **{k: 0 for k in COUNTED}}
        self.write()

    def add(self, stats: dict | None, error: bool = False):
        self.data["errors"] += bool(error or (stats and stats.get("status") != "ok"))
        if stats:
            self.data["requests"] += 1
            self.data["last"] = time.time()
            for k in COUNTED:
                self.data[k] += stats.get(k) or 0
        self.write()

    def write(self):
        tmp = paths.STATS.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data))
        tmp.replace(paths.STATS)


class Guard:
    """mitmproxy add-on: redact tool results in requests to the provider hosts."""

    def __init__(self, redactor: Redactor, stats: Stats, hosts=paths.HOSTS):
        self.redactor, self.stats, self.hosts, self.lock = redactor, stats, hosts, threading.Lock()

    def guarded(self, host: str) -> bool:
        return any(host == h or host.endswith("." + h) for h in self.hosts)

    def redact(self, body: bytes) -> bytes:
        with self.lock:
            new, stats = self.redactor.body(body)
            self.stats.add(stats)
        return new

    async def request(self, flow):
        body = flow.request.get_content(strict=False) or b""
        if not body or not self.guarded(flow.request.pretty_host):
            return
        try:
            new = await asyncio.to_thread(self.redact, body)
        except Exception as e:  # fail closed: refuse the request
            from mitmproxy import http
            self.stats.add(None, error=True)
            flow.response = http.Response.make(502, f"redactd could not check this request ({type(e).__name__}); it was not sent.\n")
            return
        if new is not body:
            flow.request.set_content(new)

    async def websocket_message(self, flow):
        message = flow.websocket.messages[-1]
        if not (message.from_client and message.is_text and self.guarded(flow.request.pretty_host)):
            return
        try:
            new = await asyncio.to_thread(self.redact, message.content)
        except Exception:
            self.stats.add(None, error=True)
            message.drop()
            return
        if new is not message.content:
            message.content = new


async def serve(port: int, images: str, gpu: bool | None, ask: float = 0, open_app: bool = False):
    from mitmproxy.options import Options
    from mitmproxy.tools.dump import DumpMaster

    from redactd.guard.load import load_guard
    guard = load_guard(paths.MODEL, gpu=gpu, say=lambda m: print(m, flush=True))
    redactor = Redactor(guard=guard)
    redactor.image_mode = images
    redactor.events = events = Events()
    from redactd import pii
    redactor.pii = pii.Policy(paths.PII, own=pii.own_identity())
    if ask:   # hold the request and let the user choose; no app open or no answer in `ask` seconds means redact
        redactor.ask = lambda items: events.ask(items, ask)
    master = DumpMaster(Options(), with_termlog=False, with_dumper=False)
    master.options.update(
        listen_host="127.0.0.1", listen_port=port, confdir=str(paths.CONF),
        # only these hosts are decrypted; everything else is passed through as it is
        allow_hosts=[rf"(^|\.){re.escape(h)}(:\d+)?$" for h in paths.HOSTS])
    master.addons.add(Guard(redactor, Stats(port, images, getattr(guard, "long_output", "CPU"), bool(ask))))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, master.shutdown)
    ui = await events.serve(paths.SOCK, {"version": __version__, "port": port, "screenshots": images, "ask": bool(ask)})
    print(f"redactd {__version__} listening on 127.0.0.1:{port}, screenshots: {images}", flush=True)
    if open_app and paths.APP.exists():   # started at login, with nobody to run `redactd ui`
        import subprocess
        subprocess.Popen(["open", "-g", str(paths.APP), "--args", str(paths.SOCK)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        await master.run()
    finally:
        ui.close()
        paths.SOCK.unlink(missing_ok=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=paths.PORT)
    ap.add_argument("--images", choices=paths.IMAGE_MODES, default="redact")
    ap.add_argument("--cpu", action="store_true", help="never use the Apple GPU")
    ap.add_argument("--open-app", action="store_true", help="open the menu bar app once the guard is listening")
    ap.add_argument("--ask", type=float, default=0, metavar="SECONDS", help="ask before redacting, and redact if there is no answer in this long")
    args = ap.parse_args(argv)
    paths.HOME.mkdir(parents=True, exist_ok=True)
    paths.PID.write_text(str(os.getpid()))
    try:
        asyncio.run(serve(args.port, args.images, False if args.cpu else None, args.ask, args.open_app))
    finally:
        paths.PID.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
