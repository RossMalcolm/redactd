"""redactd: keep secrets out of what an agent sends to its model provider.

    redactd setup               download the model, make a local certificate, build the screenshot reader
    redactd run claude          start the guard if needed, then start the agent behind it
    redactd status              is it running, and what has it redacted
    redactd ui                  open the menu bar or tray app: a notice for each redaction, and what was hidden
    redactd events              list what was hidden since the guard started
    redactd stop                stop the background process
    redactd doctor              check the installation
    redactd scrub FILE          redact a file or piped text and print it
    redactd env                 print the variables `run` sets, to start an agent yourself
    redactd global on|off       guard every Claude Code session on this machine, not only ones started with `run`
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

from redactd import __version__, paths, system

RELEASE = "https://github.com/nathanvonhatten/EDSL-model/releases/download/v4/"
ARCHIVES = {  # name -> (sha256, megabytes)
    "tagger-v4-cpu.tar.gz": ("ea15339e556d3febaf81af79454cc8d459a15ccf2afb3a87032eab812b551abf", 100),
    "tagger-v4-weights.tar.gz": ("62bd3330a957e43a47657d9f48c7963bae7ed568ff31f4a7c3738201c2318ca9", 560),
}
MASK = "[REDACTED]"


def say(mark: str, text: str):
    print(f"  {mark} {text}")


# ---- setup

TOOLS_FIX = "install Apple's command line tools with `xcode-select --install` (free, about 2 GB, no Xcode needed), then run `redactd setup` again"


def apple_tools() -> bool:
    """Are Apple's command line tools installed? They hold the Swift compiler that builds the screenshot reader and the app."""
    try:
        r = subprocess.run(["xcode-select", "-p"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and Path(r.stdout.strip()).exists()


READER_COST = "without it screenshots are withheld instead of redacted. Text is still redacted"


def missing() -> list[tuple[str, str]]:
    """What this machine lacks, each with what it costs you and how to fix it. Empty when nothing is missing."""
    import platform
    out = []
    if system.LINUX:
        if not system.SCREENSHOT_READER:
            out.append(("RapidOCR", f"{READER_COST}. To fix: {system.READER_FIX}"))
        if not system.MENU_BAR_APP:
            out.append(("PySide6", "without it there is no tray app, so redactd redacts without asking you first and "
                                   "`redactd ui` does not work. To fix: " + system.TRAY_FIX))
    elif not system.MAC:
        out.append(("macOS", f"redactd is built for macOS and Linux, not {system.NAME}; it may not work here"))
    elif platform.machine() != "arm64":
        out.append(("an Apple-silicon Mac", "this Mac has an Intel processor: long output is checked on the CPU, several times slower. Nothing else changes"))
    if system.MAC and not apple_tools():
        out.append(("Apple's command line tools",
                    "without them the screenshot reader and the menu bar app cannot be built, so screenshots are withheld instead of "
                    "redacted and redactd redacts without asking you first. Text is still redacted. To fix: " + TOOLS_FIX))
    if system.MAC and int(platform.mac_ver()[0].split(".")[0] or 0) < 13:
        out.append(("macOS 13 or newer", "the menu bar app needs it, so on this version redactd redacts without asking you first"))
    return out


def download(url: str, target: Path, want: str, mb: int, retry: str):
    """Download one file to `target`, showing progress, and keep it only if its SHA-256 is `want`."""
    name = target.name
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(name + ".part")
    digest, done = hashlib.sha256(), 0
    try:
        r = urllib.request.urlopen(url, timeout=60)
    except OSError as e:
        raise SystemExit(f"could not download {name} ({mb} MB) from {url.rsplit('/', 1)[0]}/: {e}\n{retry}")
    with r, partial.open("wb") as f:
        total = int(r.headers.get("content-length") or mb * 1_000_000)
        while chunk := r.read(1 << 20):
            f.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            print(f"\r    {name}: {100 * done // total}% of {total // 1_000_000} MB", end="", flush=True)
    print()
    if digest.hexdigest() != want:
        partial.unlink()
        raise SystemExit(f"{name}: checksum does not match, nothing was installed")
    partial.replace(target)


def fetch(name: str):
    """Download one model archive, check its SHA-256, and unpack it."""
    want, mb = ARCHIVES[name]
    target = paths.MODEL.parent / name
    download(RELEASE + name, target, want, mb, "Check your connection and run `redactd setup` again; what is already "
             "downloaded is kept. `--model-from DIR` installs from a copy instead.")
    with tarfile.open(target) as t:
        t.extractall(paths.MODEL.parent, filter="data")
    target.unlink()


def fetch_ocr_models() -> int:
    """Linux: download the screenshot reader's models that are not there yet. Returns how many were downloaded."""
    from redactd.proxy.imageguard import ocr_models_missing
    from redactd.proxy.imgguard_linux import MODELS
    todo = ocr_models_missing()
    for name in todo:
        url, want, mb = MODELS[name]
        download(url, paths.OCR / name, want, mb, "Check your connection and run `redactd setup` again; until then "
                 "screenshots are withheld instead of redacted.")
    return len(todo)


READER_CHECK = "redactd check 7Q2K9"


def reader_works() -> bool:
    """Does the screenshot reader read a line of text? Renders one with Pillow and reads it back."""
    import tempfile
    from PIL import Image, ImageDraw, ImageFont
    from redactd.proxy.imageguard import ImageGuard
    g = ImageGuard(lambda texts: [[] for _ in texts])
    try:
        with tempfile.TemporaryDirectory() as d:
            img = Image.new("RGB", (480, 80), "white")
            ImageDraw.Draw(img).text((20, 20), READER_CHECK, fill="black", font=ImageFont.load_default(32))
            img.save(Path(d) / "check.png")
            lines = g._ask({"op": "read", "path": str(Path(d) / "check.png"), "scale": 1.0, "contrast": 1.0})["lines"]
        return any("7Q2K9" in l["text"] for l in lines)
    except (OSError, RuntimeError, ValueError):
        return False
    finally:
        g.close()


def make_certificate():
    """Create this machine's own certificate authority and a bundle that adds it to the usual public ones."""
    import certifi
    from mitmproxy.certs import CertStore
    if not paths.CA.exists():
        paths.CONF.mkdir(parents=True, exist_ok=True)
        CertStore.from_store(paths.CONF, "mitmproxy", 2048)
    paths.BUNDLE.write_text(Path(certifi.where()).read_text() + "\n" + paths.CA.read_text())


def build_reason(e: Exception) -> str:
    """Why a Swift build failed (or, on Linux, why the tray app could not start), in a line the user can act on."""
    if system.LINUX:
        return f"To fix: {system.TRAY_FIX}." if not system.MENU_BAR_APP else f"({e})"
    if not apple_tools():
        return "To fix: " + TOOLS_FIX + "."
    detail = (getattr(e, "stderr", None) or str(e)).strip().splitlines()
    return "Apple's command line tools are installed but the build failed" + (f": {detail[-1][:200]}" if detail else "") + \
           ". Updating them (Software Update, or `xcode-select --install`) usually fixes it."


def setup(args) -> int:
    paths.HOME.mkdir(parents=True, exist_ok=True)
    print(f"redactd keeps its files in {paths.HOME}")
    lacking = missing()
    for name, cost in lacking:
        say("!", f"missing: {name}. {cost[0].upper() + cost[1:]}.")
    if args.model_from:
        src = Path(args.model_from).expanduser()
        if not (src / "onnx" / "tagger-int8.onnx").exists():
            raise SystemExit(f"no model in {src}")
        shutil.copytree(src, paths.MODEL, dirs_exist_ok=True)
        say("✓", f"model copied from {src}")
    elif paths.ONNX.exists():
        say("✓", "model already there")
    else:
        fetch("tagger-v4-cpu.tar.gz")
        say("✓", "model downloaded and checked")
    if (paths.MODEL / "model.safetensors").exists():
        say("✓", "full weights already there")
    elif args.small:
        say("·", "full weights skipped: long output will be checked on the CPU, which is several times slower")
    elif system.LINUX and not args.model_from and importlib.util.find_spec("torch") is None:
        if short_output_reliable() is False:
            say("!", "the 8-bit model misses secrets on this processor: in a check with made-up secrets it found none of "
                     "the ones without a known format. Keys with a known format (sk-proj-, ghp_ ...) are still caught. "
                     "To fix: " + system.pytorch_fix())
        elif system.nvidia_gpu():
            say("·", "full weights skipped: long output is checked on the CPU. For your NVIDIA GPU, several times faster: "
                     + system.pytorch_fix())
        else:
            say("·", "full weights skipped: the 8-bit model works on this processor and there is no NVIDIA GPU, so they "
                     "would add nothing")
    elif not system.GPU and not args.model_from:
        say("·", f"full weights skipped: they are only used on a GPU, and long output is checked on the CPU on {system.NAME}")
    elif not args.model_from:
        fetch("tagger-v4-weights.tar.gz")
        say("✓", f"full weights downloaded and checked (long output runs on the {system.GPU_NAME})")
    make_certificate()
    say("✓", "local certificate ready (it is not added to your " + ("keychain)" if system.MAC else "system's trusted certificates)"))
    if system.SCREENSHOT_READER and system.LINUX:
        try:
            n = fetch_ocr_models()
            if reader_works():
                say("✓", "screenshot reader " + ("downloaded and checked" if n else "ready"))
            else:
                say("!", "screenshot reader downloaded but it could not read a test image, so screenshots will be withheld "
                         f"instead of redacted. See {paths.LOG} once the guard runs, or reinstall with `{sys.executable} -m pip "
                         "install --force-reinstall rapidocr pillow`")
        except SystemExit as e:
            say("!", f"screenshot reader not ready, so screenshots are withheld instead of redacted: {e}")
    elif system.SCREENSHOT_READER:
        try:
            from redactd.proxy.imageguard import build_helper
            build_helper()
            say("✓", "screenshot reader built")
        except (OSError, subprocess.CalledProcessError) as e:
            say("!", "screenshot reader not built, so screenshots are withheld instead of redacted. " + (build_reason(e) if apple_tools() else "It needs Apple's command line tools (above)."))
    if system.MENU_BAR_APP and system.MAC:
        try:
            from redactd.ui.build import build_app
            build_app()
            say("✓", "menu bar app built (open it with `redactd ui`)")
        except (OSError, subprocess.CalledProcessError) as e:
            say("!", "menu bar app not built, so redactd redacts without asking you first and `redactd ui` does not work. " + (build_reason(e) if apple_tools() else "It needs Apple's command line tools (above)."))
    elif system.LINUX:
        say("!" if not system.MENU_BAR_APP else "✓", "tray app ready (open it with `redactd ui`)" if system.MENU_BAR_APP
            else "tray app not available, so redactd redacts without asking you first. To fix: " + system.TRAY_FIX)
    print("Ready. Start an agent with:  redactd run claude" if not lacking else
          "Ready, with the limits marked ! above. Start an agent with:  redactd run claude")
    return 0


# ---- background process

def pid() -> int | None:
    """The background process's id, if it is alive and really is redactd."""
    try:
        n = int(paths.PID.read_text())
        command = subprocess.run(["ps", "-p", str(n), "-o", "command="], capture_output=True, text=True).stdout
        return n if "redactd.daemon" in command else None
    except (OSError, ValueError):
        return None


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def stats() -> dict:
    try:
        return json.loads(paths.STATS.read_text())
    except (OSError, ValueError):
        return {}


def port() -> int:
    return stats().get("port", paths.PORT) if pid() else paths.PORT


def need_setup():
    if not paths.ONNX.exists() or not paths.CA.exists() or not paths.BUNDLE.exists():
        raise SystemExit("redactd is not set up yet. Run:  redactd setup")


ASK_SECONDS = 20   # how long a request is held for your answer before the secret is redacted


def open_app():
    """Open the menu bar app if it is not open. The question before redacting is shown there, so asking needs it."""
    try:
        from redactd.ui.build import build_app
        system.open_app(build_app(), paths.SOCK)
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"redactd could not open {system.APP_NAME}, so it will redact without asking you first. " + build_reason(e), file=sys.stderr)


def images_setting(args) -> str:
    """The screenshot setting to start with. Redacting needs the screenshot reader (on Linux, RapidOCR)."""
    images = getattr(args, "images", None) or system.DEFAULT_IMAGES
    if images.startswith("redact") and not system.SCREENSHOT_READER:
        how = f"which is not installed; to fix: {system.READER_FIX}" if system.LINUX else f"which is not available on {system.NAME}"
        raise SystemExit(f"--images {images} needs the screenshot reader, {how}. "
                         "Or use --images withhold (the default here) or --images pass.")
    return images


def asking(args) -> bool:
    """Ask before redacting? The question is shown in the menu bar app, so without one redactd redacts without asking."""
    return system.MENU_BAR_APP and not getattr(args, "no_ask", False)


def start(args) -> int:
    need_setup()
    images = images_setting(args)
    if pid():
        s = stats()
        if getattr(args, "images", None) and s.get("screenshots") != args.images:
            print(f"redactd is already running with screenshots set to {s.get('screenshots')}. Run `redactd stop` first to change it.")
            return 1
        if not getattr(args, "quiet", False):
            print(f"redactd is already running on 127.0.0.1:{s.get('port')}")
        if s.get("ask"):
            open_app()
        return 0
    if listening(paths.PORT):
        raise SystemExit(f"port {paths.PORT} is in use by another program. Set REDACTD_PORT to another port.")
    command = [sys.executable, "-m", "redactd.daemon", "--port", str(paths.PORT), "--images", images]
    if getattr(args, "cpu", False):
        command.append("--cpu")
    ask = asking(args)
    if ask:
        command += ["--ask", str(ASK_SECONDS)]
    with paths.LOG.open("a") as log:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    print("starting redactd (loading the model)...", end="", flush=True, file=sys.stderr)
    for _ in range(600):
        if listening(paths.PORT):
            print(" ready", file=sys.stderr)
            if ask:
                open_app()
            return 0
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    print(file=sys.stderr)
    tail = "".join(paths.LOG.read_text(errors="replace").splitlines(keepends=True)[-8:])
    raise SystemExit(f"redactd did not start. Last lines of {paths.LOG}:\n{tail}")


def stop(args) -> int:
    from redactd import globalmode
    if globalmode.is_on():
        print(f"Global mode is on: every Claude Code session on {system.MACHINE} needs the guard, and it restarts by itself.\n"
              "Run `redactd global off` to stop it and put Claude Code's settings back.")
        return 1
    n = pid()
    if not n:
        print("redactd is not running")
        return 0
    p = port()
    os.kill(n, signal.SIGTERM)
    for _ in range(100):  # wait for the port too, so `start` right after `stop` works
        if not pid() and not listening(p):
            break
        time.sleep(0.1)
    print("redactd stopped. Agents started with `redactd run` can no longer reach their provider until it runs again.")
    return 0


def ago(ts) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    return f"{s} s ago" if s < 90 else f"{s // 60} min ago" if s < 5400 else f"{s // 3600} h ago"


def status(args) -> int:
    n, s = pid(), stats()
    if args.json:
        print(json.dumps({"running": bool(n), **(s if n else {})}))
        return 0 if n else 1
    if not n:
        print("redactd is not running. Start an agent with `redactd run claude`, or the guard alone with `redactd start`.")
        return 1
    print(f"redactd {s.get('version')} is running on 127.0.0.1:{s.get('port')} (process {n}, started {ago(s.get('started'))})")
    from redactd import globalmode
    rows = [("global mode", "on: every Claude Code session is guarded, and the guard starts at login" if globalmode.is_on()
             else "off: only agents started with `redactd run`"),
            ("asks before redacting", f"yes (in {system.APP_NAME}; redacts if you do not answer)" if s.get("ask") else "no"),
            ("screenshot setting", s.get("screenshots")), ("short output checked on", s.get("short_output", "CPU (8-bit)")),
            ("long output checked on", s.get("long_output", "CPU")),
            ("requests with tool output", f"{s.get('requests', 0)} (last {ago(s.get('last'))})"),
            ("tool outputs checked", s.get("strings", 0)), ("tool outputs redacted", s.get("redacted", 0)),
            ("personal values replaced", s.get("pii", 0)), ("put back in replies", s.get("restored", 0)),
            ("screenshots checked", s.get("images", 0)), ("screenshots painted", s.get("images_redacted", 0)),
            ("screenshots withheld", s.get("images_withheld", 0)), ("requests it could not check", s.get("errors", 0))]
    for name, value in rows:
        print(f"  {name:<28}{value}")
    return 0


# ---- running an agent

def environment(p: int) -> dict:
    proxy = f"http://127.0.0.1:{p}"
    return {
        "HTTPS_PROXY": proxy, "https_proxy": proxy, "NO_PROXY": "localhost,127.0.0.1,::1", "no_proxy": "localhost,127.0.0.1,::1",
        "NODE_USE_ENV_PROXY": "1",                      # Node-based agents (Claude Code) only use the proxy with this
        "NODE_EXTRA_CA_CERTS": str(paths.CA),           # Node adds this to its own list
        "SSL_CERT_FILE": str(paths.BUNDLE),             # other programs replace their list with this, so it holds both
        "REQUESTS_CA_BUNDLE": str(paths.BUNDLE),
        "CODEX_CA_CERTIFICATE": str(paths.CA),
        "REDACTD": "1",
    }


def run(args) -> int:
    if not args.agent:
        raise SystemExit("usage: redactd run AGENT [arguments]   for example: redactd run claude")
    program = shutil.which(args.agent[0])
    if not program:
        known = {"claude": "Claude Code (https://claude.com/claude-code)", "codex": "Codex CLI (https://github.com/openai/codex)",
                 "opencode": "OpenCode (https://opencode.ai)"}
        hint = f" Install {known[args.agent[0]]} first, or check that it is on your PATH." if args.agent[0] in known else \
               " Give the command you normally use to start your agent."
        raise SystemExit(f"{args.agent[0]}: command not found.{hint}")
    args.quiet = True
    if start(args):
        return 1
    os.execve(program, args.agent, {**os.environ, **environment(port())})


def global_(args) -> int:
    """Guard every Claude Code session on this machine, or stop doing so."""
    from redactd import globalmode as g
    if not system.GLOBAL_MODE:
        raise SystemExit(system.not_here("Global mode") + " Start each agent with `redactd run`, for example `redactd run claude`.")
    if args.state == "status":
        print("Global mode is " + ("on." if g.is_on() else "off."))
        for p in g.problems():
            print(f"  ! {p}")
        return 0
    if args.state == "off":
        if not g.is_on():
            print("Global mode is already off.")
            return 0
        g.disable()
        for _ in range(100):
            if not pid() and not listening(paths.PORT):
                break
            time.sleep(0.1)
        print(f"Global mode is off. The guard is stopped, {system.LOGIN_ITEM} is removed, and {g.SETTINGS} is as it was.\n"
              "Claude Code sessions that are open now were started with the guard's settings: close and reopen them, "
              "or they cannot reach their provider.")
        return 0
    need_setup()
    images = images_setting(args)
    if g.is_on():
        print("Global mode is already on.")
        return 0
    if pid():   # a guard started by hand would hold the port the login item needs
        os.kill(pid(), signal.SIGTERM)
        for _ in range(100):
            if not pid() and not listening(paths.PORT):
                break
            time.sleep(0.1)
    command = [sys.executable, "-m", "redactd.daemon", "--port", str(paths.PORT), "--images", images, "--open-app"]
    command += ["--ask", str(ASK_SECONDS)] if asking(args) else []
    command += ["--cpu"] if args.cpu else []
    g.enable(environment(paths.PORT), command)
    print("starting redactd (loading the model)...", end="", flush=True, file=sys.stderr)
    for _ in range(600):
        if listening(paths.PORT):
            break
        time.sleep(0.1)
    else:
        g.disable()
        raise SystemExit(f"\nthe guard did not start, so global mode was turned off again. See {paths.LOG}")
    print(" ready", file=sys.stderr)
    if system.LINUX and asking(args):   # on a Mac the login item opens the app; on Linux it opens at the next login
        open_app()
    print(f"Global mode is on.\n"
          f"  - {g.SETTINGS} now points Claude Code at the guard (a copy of the file as it was: {g.BACKUP.name}).\n"
          f"  - {system.LOGIN_ITEM[0].upper() + system.LOGIN_ITEM[1:]} ({g.service_file()}) keeps the guard running and restarts it if it stops.\n"
          "New Claude Code sessions are guarded, however they are started. Sessions already open are not; restart them.\n"
          "Turn it off with `redactd global off` before you remove or move redactd: while it is on, Claude Code cannot "
          "reach its provider without the guard.")
    return 0


def env(args) -> int:
    need_setup()
    for k, v in environment(port()).items():
        print(f"export {k}='{v}'")
    return 0


# ---- scrub and doctor

def apply(text: str, spans) -> str:
    """spans: (start, end) or (start, end, replacement)."""
    out, pos = [], 0
    for a, b, *mask in sorted(spans, key=lambda s: (s[0], s[1])):
        if a >= pos:
            out += [text[pos:a], mask[0] if mask else MASK]
            pos = b
    return "".join(out + [text[pos:]])


def scrub(args) -> int:
    need_setup()
    from redactd import pii
    from redactd.guard.load import load_guard
    text = Path(args.file).read_text(errors="replace") if args.file else sys.stdin.read()
    spans = [(a, b, MASK, "secret") for a, b in load_guard(paths.MODEL, gpu=False, say=lambda m: None)(text, args.command)]
    labels = pii.Labels()
    policy = pii.Policy(paths.PII, own=pii.own_identity())
    spans += [(a, b, labels(kind, text[a:b]), pii.KINDS[kind]) for a, b, kind, mode in policy.spans(text)
              if not any(a < y and b > x for x, y, *_ in spans)]
    sys.stdout.write(apply(text, [s[:3] for s in spans]))
    if args.show:
        for a, b, mask, what in sorted(spans):
            print(f"hidden {a}-{b}: {what}, {text[a:a + 4]}… ({b - a} characters)" + ("" if mask == MASK else f" -> {mask}"), file=sys.stderr)
    return 0


def pii_(args) -> int:
    """Show or change which kinds of personal data are replaced. A running guard picks a change up on its next request."""
    from redactd import pii
    policy, a = pii.Policy(paths.PII), args.args
    usage = ("usage:  redactd pii                      show the settings\n"
             f"        redactd pii KIND MODE            KIND: {', '.join(pii.KINDS)}; MODE: {', '.join(pii.MODES)}\n"
             f"        redactd pii secret MODE          secrets: {', '.join(pii.SECRET_MODES)}\n"
             "        redactd pii allow VALUE          never replace this value (forget VALUE undoes it)\n"
             "        redactd pii restore on|off       put real values back into the agent's tool calls on this machine\n"
             "        redactd pii off | on             every kind off, or back to the defaults")
    s = policy.settings
    if a in (["off"], ["on"]):
        s.update({k: "off" if a == ["off"] else pii.DEFAULT[k] for k in pii.KINDS})
    elif len(a) == 2 and a[0] in pii.CONTROLS and a[1] in (pii.SECRET_MODES if a[0] == "secret" else pii.MODES):
        s[a[0]] = a[1]
    elif len(a) == 2 and a[0] == "restore" and a[1] in ("on", "off"):
        s["restore"] = a[1] == "on"
    elif len(a) == 2 and a[0] in ("allow", "forget"):
        s["allow"] = sorted({v for v in s.get("allow") or [] if v != a[1]} | ({a[1]} if a[0] == "allow" else set()))
    elif a:
        print(usage, file=sys.stderr)
        return 2
    if a:
        policy.save()
    meaning = {"always": "replaced without asking", "ask": "asks first", "off": "left alone"}
    secret = policy.modes()["secret"]
    print(f"Secrets in tool output:\n  {'secret':<9}{'secret':<24}{secret:<8}"
          + {"always": "redacted without asking", "ask": "asks first", "off": "SENT AS THEY ARE: secrets are not redacted"}[secret])
    print("Personal data in tool output (a value is replaced by a placeholder such as [EMAIL_1]):")
    for kind, name in pii.KINDS.items():
        print(f"  {kind:<9}{name:<24}{s[kind]:<8}{meaning.get(s[kind], '')}")
    own = pii.own_identity()
    print(f"  never replaced: {', '.join(own + list(s.get('allow') or [])) or 'nothing'}" + ("  (the first is your git email)" if own else ""))
    print("  when the model's reply uses a placeholder: " + (f"the real value is put back on {system.MACHINE}, so tools run on real data"
                                                         if s.get("restore", True) else "it is left as it is (restore is off)"))
    print("Change one with `redactd pii KIND MODE`. Output the guard has already checked keeps its earlier result.")
    return 0


def ui(args) -> int:
    """Open the menu bar app. It shows redactions from the running guard and waits for one if none is running."""
    if not system.MENU_BAR_APP:
        raise SystemExit(f"{system.APP_NAME[0].upper() + system.APP_NAME[1:]} is not available. "
                         + (f"To fix: {system.TRAY_FIX}. " if system.LINUX else "") + "`redactd events` lists what was hidden.")
    from redactd.ui.build import build_app
    try:
        app = build_app()
    except (OSError, subprocess.CalledProcessError) as e:
        raise SystemExit(f"could not build {system.APP_NAME}. " + build_reason(e))
    system.open_app(app, paths.SOCK)
    print(f"redactd is in {system.APP_PLACE} (a shield icon). Quit it from its own panel.")
    return 0


def events(args) -> int:
    """Print what was hidden since the guard started. Values are shown as their first four characters."""
    from redactd.events import ask
    if not pid() or not paths.SOCK.exists():
        print("redactd is not running, so there is nothing to list. Redactions are kept in memory only.")
        return 1
    rows = [m for m in ask(paths.SOCK) if m["type"] == "event"]
    if args.json:
        print(json.dumps(rows))
        return 0
    if not rows:
        print("nothing redacted since redactd started")
    for m in rows:
        what = {"screenshot": "screenshot", "screenshot_withheld": "screenshot withheld"}.get(m["kind"], m["command"] or m.get("tool") or "tool output")
        what += "   [sent as is, your choice]" if m.get("status") == "sent" else ""
        what += f"   {m['what']}" + (f" -> {m['placeholder']}" if m.get("placeholder") else "") if m.get("what") not in (None, "secret") else ""
        print(f"{time.strftime('%H:%M:%S', time.localtime(m['ts']))}  {what[:60]}")
        print(f"          {m['where'][:120]}" + (f"   ({m['preview']} {m['length']} characters)" if m["length"] else ""))
        place = [m.get("path") or "", f"in {m['cwd']}" if m.get("cwd") and not str(m.get("path", "")).startswith("/") else "",
                 f"line {m['line']} of {m['lines']}" if m.get("line") else ""]
        if any(place):
            print("          " + " · ".join(x for x in place if x))
    return 0


def short_output_reliable() -> bool | None:
    """Does the 8-bit model find made-up secrets on this processor? None when the model is not there yet."""
    if not paths.ONNX.exists():
        return None
    import os as _os
    _os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
    from transformers import AutoTokenizer
    from redactd.guard.load import THRESHOLD, reliable
    from redactd.guard.tagger import Backend, ort_fn
    return reliable(Backend(AutoTokenizer.from_pretrained(paths.MODEL), ort_fn(paths.ONNX), threshold=THRESHOLD))


def gpu_check() -> tuple[str, bool, str]:
    """Long output is several times faster on a GPU; without it the guard still works, on the CPU."""
    import importlib.util
    name = f"long output on the {system.GPU_NAME}"
    if not (paths.MODEL / "model.safetensors").exists():
        return name, False, "full weights missing, so long output is checked on the CPU (slower); run `redactd setup`"
    if importlib.util.find_spec("torch") is None:
        return name, False, "PyTorch is not installed, so long output is checked on the CPU (slower)" + (
            "; to fix: " + system.pytorch_fix() if system.LINUX else "")
    s = stats() if pid() else {}
    if s.get("long_output", system.GPU_NAME) != system.GPU_NAME:
        return name, False, f"the running guard is using the CPU for long output (started with --cpu, or no {system.GPU_NAME})"
    return name, True, ""


def doctor(args) -> int:
    checks = [
        ("model", paths.ONNX.exists(), "run `redactd setup`"),
        ("local certificate", paths.CA.exists() and paths.BUNDLE.exists(), "run `redactd setup`"),
    ]
    if system.MAC:
        checks += [
            ("Apple's command line tools", apple_tools(), TOOLS_FIX + "; they build the screenshot reader and the menu bar app"),
            ("screenshot reader", paths.HELPER.exists(), "run `redactd setup`; until it is built screenshots are withheld instead of redacted"),
            ("menu bar app", (paths.APP / "Contents" / "MacOS" / "redactd-bar").exists(),
             "run `redactd setup`; until it is built redactd redacts without asking you first"),
        ]
        for name, cost in missing():
            if name != "Apple's command line tools":
                checks.append((name, False, cost))
        checks.append(gpu_check())
    elif system.LINUX:
        if system.nvidia_gpu():
            checks.append(gpu_check())
        if importlib.util.find_spec("torch") is None and short_output_reliable() is False:
            checks.append(("short output checked reliably", False, "the 8-bit model misses secrets on this processor; "
                           + system.pytorch_fix()))
        if not system.SCREENSHOT_READER:
            checks.append(("screenshot reader", False, f"{system.READER_FIX}; until then screenshots are withheld instead of redacted"))
        else:
            from redactd.proxy.imageguard import ocr_models_missing
            checks.append(("screenshot reader", not ocr_models_missing(),
                           "its models are not downloaded; run `redactd setup`. Until then screenshots are withheld instead of redacted"))
        checks.append(("tray app", system.MENU_BAR_APP, system.TRAY_FIX + "; until then redactd redacts without asking you first"))
    else:
        checks.append(("operating system", False, f"redactd is built for macOS and Linux, not {system.NAME}"))
    from redactd import globalmode
    if globalmode.is_on():
        wrong = globalmode.problems()
        checks.append(("global mode", not wrong, "; ".join(wrong) + ". Run `redactd global off`, then `redactd global on`"))
    n = pid()
    if n and stats().get("weak"):
        checks.append(("short output checked reliably", False, "the 8-bit model misses secrets on this processor, and the full "
                       "model needs PyTorch and the full weights: " + (system.pytorch_fix() if system.LINUX else
                                                                       "install PyTorch, then run `redactd setup`")
                       + "; then restart the guard"))
    checks.append(("background process", bool(n) and listening(port()), "not running; `redactd run` starts it"))
    if n:
        s = stats()
        checks.append(("every request checked", not s.get("errors"), f"{s.get('errors')} requests could not be checked and were refused; see {paths.LOG}"))
    bad = 0
    for name, ok, fix in checks:
        say("✓" if ok else "✗", name if ok else f"{name}: {fix}")
        bad += not ok and name not in ("background process", f"long output on the {system.GPU_NAME}", "an Apple-silicon Mac", "macOS 13 or newer")
    found = [a for a in ("claude", "codex", "opencode") if shutil.which(a)]
    say("·", "agents found: " + (", ".join(found) or "none of claude, codex, opencode"))
    say("·", f"files: {paths.HOME}")
    return 1 if bad else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="redactd", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"redactd {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup", help="download the model, make a local certificate, build the screenshot reader")
    p.add_argument("--small", action="store_true", help="skip the full weights (560 MB); long output is then checked on the CPU, several times slower")
    p.add_argument("--full", action="store_true", help=argparse.SUPPRESS)  # the default since 0.2
    p.add_argument("--model-from", metavar="DIR", help="copy the model from a folder instead of downloading it")
    p.set_defaults(fn=setup)
    for name, fn, text in (("start", start, "start the guard in the background"), ("run", run, "start an agent behind the guard")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--images", choices=paths.IMAGE_MODES, help=f"what to do with screenshots (default here: {system.DEFAULT_IMAGES})")
        p.add_argument("--cpu", action="store_true", help="never use the GPU")
        p.add_argument("--no-ask", action="store_true", help="redact without asking first")
        if name == "run":
            p.add_argument("agent", nargs=argparse.REMAINDER, help="the agent's command and its arguments")
        p.set_defaults(fn=fn)
    sub.add_parser("stop", help="stop the background process").set_defaults(fn=stop)
    p = sub.add_parser("global", help="guard every Claude Code session on this machine (on, off, status)")
    p.add_argument("state", choices=("on", "off", "status"))
    p.add_argument("--images", choices=paths.IMAGE_MODES, help=f"what to do with screenshots (default here: {system.DEFAULT_IMAGES})")
    p.add_argument("--cpu", action="store_true", help="never use the GPU")
    p.add_argument("--no-ask", action="store_true", help="redact without asking first")
    p.set_defaults(fn=global_)
    p = sub.add_parser("pii", help="which kinds of personal data are replaced (cards, IDs, bank accounts, emails, phones)")
    p.add_argument("args", nargs="*")
    p.set_defaults(fn=pii_)
    p = sub.add_parser("status", help="is it running, and what has it redacted")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=status)
    sub.add_parser("ui", help="open the menu bar app (macOS) or tray app (Linux)").set_defaults(fn=ui)
    p = sub.add_parser("events", help="list what was hidden since the guard started")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=events)
    sub.add_parser("doctor", help="check the installation").set_defaults(fn=doctor)
    sub.add_parser("env", help="print the variables `run` sets").set_defaults(fn=env)
    p = sub.add_parser("scrub", help="redact a file or piped text and print it")
    p.add_argument("file", nargs="?")
    p.add_argument("--command", help="the shell command that printed this text, if any")
    p.add_argument("--show", action="store_true", help="list what was hidden on standard error")
    p.set_defaults(fn=scrub)
    args = ap.parse_args(argv)
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
