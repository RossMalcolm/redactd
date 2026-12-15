"""Redact tool output in outgoing model requests, as an egress proxy would.

Only tool results are touched: Claude `tool_result` blocks (Messages API) and Codex
`*_call_output` items (Responses API). Prompts, instructions and the agent's own messages pass
unchanged. Each distinct string is judged once and the answer is
cached, so the conversation history that clients resend on every turn costs nothing extra and
redaction stays identical across turns. Fails closed: if the guard is unreachable the tool
output is withheld.

Personal data (redactd.pii) is found by rule in the same tool output and replaced by placeholders such as [EMAIL_1].

Standard library only.
"""
from __future__ import annotations

import base64
import hashlib
import os
import json
import re
import threading
import time
import urllib.request

MASK = "[REDACTED]"
WITHHELD = "[guard unavailable: tool output withheld]"
MIN_LEN = 8
# Added to a tool output whose personal data was replaced, when values are put back in replies. Without it the model
# rightly refuses to act on a placeholder it takes for missing data.
NOTE = ("\n\n[redactd: personal data above was replaced by placeholders such as [EMAIL_1] before it was sent to you. "
        "Each placeholder stands for one real value. To use a value in a tool call or in your answer, write its placeholder "
        "exactly as shown: the real value is put in its place on the user's machine before the tool runs.]")


def apply(text: str, spans) -> str:
    """spans: [start, end] or [start, end, replacement]."""
    merged: list[list] = []
    for a, b, *mask in sorted(spans, key=lambda s: (s[0], s[1])):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b, mask[0] if mask else MASK])
    out, pos = [], 0
    for a, b, mask in merged:
        out += [text[pos:a], mask]
        pos = b
    return "".join(out + [text[pos:]])


def tool_outputs(body):
    """Yield (container, key) for each tool-output value in a request body."""
    def walk(obj):
        if isinstance(obj, dict):
            t = obj.get("type")
            if t == "tool_result" and "content" in obj:
                yield obj, "content"
                return
            if isinstance(t, str) and t.endswith("_output") and "output" in obj:
                yield obj, "output"
                return
            for v in obj.values():
                yield from walk(v)
        elif isinstance(obj, list):
            for v in obj:
                yield from walk(v)
    yield from walk(body)


def latest(body) -> set[int]:
    """The tool outputs the agent has just produced, as id()s of their containers: those in the last message
    (Messages API), or at the end of `input` after the last item that is not a tool output (Responses API).
    Anything earlier is history the provider was already sent, or would have been before a restart."""
    out: set[int] = set()
    if not isinstance(body, dict):
        return out
    messages = body.get("messages")
    if isinstance(messages, list) and messages:
        out |= {id(c) for c, _ in tool_outputs(messages[-1])}
    items = body.get("input")
    if isinstance(items, list):
        for item in reversed(items):
            found = [id(c) for c, _ in tool_outputs(item)]
            if not found:
                break
            out |= set(found)
    return out


def commands(body) -> dict[str, str]:
    """Tool call id -> shell command, from the agent's own calls in the same request."""
    found = {}

    def walk(obj):
        if isinstance(obj, dict):
            call, args = obj.get("call_id") or obj.get("id"), obj.get("input", obj.get("arguments"))
            if obj.get("type") in ("tool_use", "function_call") and isinstance(call, str):
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = None
                if isinstance(args, dict) and isinstance(args.get("command", args.get("cmd")), str):
                    found[call] = args.get("command", args.get("cmd"))
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    walk(body)
    return found


PATH_KEYS = ("file_path", "path", "notebook_path", "filename", "url", "pattern")
CWD = re.compile(r"(?:Primary working directory|Working directory|Current working directory|cwd):\s*(/[^\n<\"\\]+)|<cwd>([^<]+)</cwd>")


def sources(body) -> dict[str, dict]:
    """Tool call id -> {tool, path, cwd}: where each tool output came from, as far as the request says. For display only."""
    found, cwd = {}, ""

    def walk(obj):
        nonlocal cwd
        if isinstance(obj, dict):
            call, args = obj.get("call_id") or obj.get("id"), obj.get("input", obj.get("arguments"))
            if obj.get("type") in ("tool_use", "function_call") and isinstance(call, str):
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = None
                args = args if isinstance(args, dict) else {}
                path = next((args[k] for k in PATH_KEYS if isinstance(args.get(k), str)), "")
                where = next((args[k] for k in ("workdir", "cwd") if isinstance(args.get(k), str)), "")
                found[call] = {"tool": str(obj.get("name") or ""), "path": path, "cwd": where}
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
        elif isinstance(obj, str) and not cwd and len(obj) < 200_000:
            m = CWD.search(obj)
            if m:
                cwd = (m.group(1) or m.group(2)).strip()
    walk(body)
    for s in found.values():
        s["cwd"] = s["cwd"] or cwd
    return found


REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def _text(content) -> str:
    """The plain text of one message's content, without tool calls, tool output or client reminders."""
    if isinstance(content, str):
        parts = [content]
    else:
        parts = [p.get("text") for p in content or [] if isinstance(p, dict) and p.get("type") in ("text", "input_text", "output_text")
                 and isinstance(p.get("text"), str)]
    return " ".join(REMINDER.sub("", p).strip() for p in parts if p).strip()


def intents(body) -> dict[str, dict]:
    """Tool call id -> what the agent was doing when it made the call, in its own and the user's words. For display only.

    said: the agent's text just before the call; purpose: the call's own description, if it has one;
    asked: the user's latest message before the call.
    """
    found, said, asked = {}, "", ""
    turns = body.get("messages") if isinstance(body.get("messages"), list) else body.get("input")
    for turn in turns if isinstance(turns, list) else []:
        if not isinstance(turn, dict):
            continue
        role, content = turn.get("role"), turn.get("content")
        calls = [turn] if turn.get("type") == "function_call" else [p for p in content if isinstance(p, dict) and p.get("type") == "tool_use"] if isinstance(content, list) else []
        if role == "user" and _text(content):
            asked, said = _text(content), ""
        elif role == "assistant" and _text(content):
            said = _text(content)
        for c in calls:
            args = c.get("input", c.get("arguments"))
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = None
            purpose = args.get("description") if isinstance(args, dict) and isinstance(args.get("description"), str) else ""
            ident = c.get("call_id") or c.get("id")
            if isinstance(ident, str):
                found[ident] = {"said": said[-600:], "purpose": purpose[:300], "asked": asked[-400:]}
    return found


def strings(obj, path=()):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from strings(v, path + (i,))
    elif isinstance(obj, dict):
        if obj.get("type") == "image":  # image data is not text; see withhold_images
            return
        for k, v in obj.items():
            if k not in ("type", "id", "call_id", "tool_use_id", "media_type"):
                yield from strings(v, path + (k,))


IMAGE_NOTE = "[screenshot withheld by the guard: it cannot check images for secrets. Use the page's text instead.]"


def withhold_images(content) -> int:
    """Replace image blocks in one tool output with a note. The text guard cannot read an image."""
    count = 0
    for i, part in enumerate(content if isinstance(content, list) else []):
        if isinstance(part, dict) and part.get("type") == "image":
            content[i] = {"type": "text", "text": IMAGE_NOTE}
            count += 1
    return count


def image_blocks(content):
    """Yield (list, index) for each base64 image block in one tool output."""
    for i, part in enumerate(content if isinstance(content, list) else []):
        src = part.get("source") if isinstance(part, dict) and part.get("type") == "image" else None
        if isinstance(src, dict) and isinstance(src.get("data"), str):
            yield content, i


def put(obj, path, value):
    if not path:
        return value
    obj[path[0]] = put(obj[path[0]], path[1:], value)
    return obj


class Recent(dict):
    """A dict that keeps only the newest `size` entries, so a proxy that runs for weeks does not grow."""

    def __init__(self, size: int):
        super().__init__()
        self.size = size

    def __setitem__(self, key, value):
        self.pop(key, None)
        super().__setitem__(key, value)
        while len(self) > self.size:
            del self[next(iter(self))]

    def update(self, other):
        for k, v in dict(other).items():
            self[k] = v


class Redactor:
    def __init__(self, url: str | None = None, timeout: float = 20, guard=None):
        """guard(text, command) -> spans runs the model in this process; without it, `url` is a guard server."""
        self.url, self.timeout, self.guard_fn = (url or "").rstrip("/"), timeout, guard
        self.cache = Recent(4000)        # tool output seen -> its redacted form, so resent history is not judged twice
        self.known = Recent(500)         # values redacted from text, also looked for in screenshots
        self.image_cache = Recent(200)
        self.image_guard = None
        self.image_mode = None  # pass, withhold, redact or redact_thorough; None reads GUARD_IMAGES
        self.events = None      # an Events object, told about each new redaction (redactd.events)
        self.ask = None         # ask(items) -> "allow" | "redact" | None; None (nobody answered) means redact
        self.allowed = Recent(500)       # values the user chose to send as they are; not asked about or redacted again
        self.pii = None         # a redactd.pii.Policy; None leaves personal data alone
        from redactd.pii import Labels
        self.labels = Labels()  # personal value -> its placeholder, the same one for the whole run
        self.restored = Recent(5000)     # values put back into a reply (redactd.proxy.restore) -> their placeholder
        self.lock = None        # held by the caller around body(); let go of while a question waits for its answer
        self.asking: dict[str, threading.Event] = {}   # tool output a question is open about -> set when it is answered
        self.hold = 60          # the longest another request waits for that answer

    def _unlocked(self, fn):
        """Run `fn` without the caller's lock, so a question that waits for the user does not hold up other requests."""
        if self.lock is None or not self.lock.locked():
            return fn()
        self.lock.release()
        try:
            return fn()
        finally:
            self.lock.acquire()

    def restorer(self):
        """A Restorer for one reply, or None when there is nothing to put back or the setting is off."""
        if not (self.pii and self.labels.values and self.pii.settings.get("restore", True)):
            return None
        from redactd.proxy.restore import Restorer
        return Restorer(self.labels.values.get, self.restored)

    def hide_again(self, body) -> int:
        """The agent sends the model's own earlier messages back as history, now holding the values that were put
        back for it. Swap those for their placeholders again, so the provider gets what the model first wrote."""
        if not self.restored or not isinstance(body, dict):
            return 0
        pairs = sorted(self.restored.items(), key=lambda p: -len(p[0]))
        count = 0

        def hide(text: str, encoded: bool) -> str:
            nonlocal count
            for value, label in pairs:
                for v in {value, json.dumps(value, ensure_ascii=False)[1:-1], json.dumps(value)[1:-1]} if encoded else {value}:
                    if v in text:
                        count += text.count(v)
                        text = text.replace(v, label)
            return text

        def walk(obj, key=None):
            if isinstance(obj, str):
                return hide(obj, key == "arguments")
            if isinstance(obj, list):
                return [walk(v, key) for v in obj]
            if isinstance(obj, dict) and obj.get("type") not in ("thinking", "redacted_thinking", "reasoning", "image"):
                return {k: v if k in ("signature", "encrypted_content", "id", "call_id", "type") else walk(v, k) for k, v in obj.items()}
            return obj

        turns = body.get("messages") if isinstance(body.get("messages"), list) else body.get("input")
        for i, turn in enumerate(turns if isinstance(turns, list) else []):
            if isinstance(turn, dict) and (turn.get("role") == "assistant" or turn.get("type") in ("function_call", "custom_tool_call")):
                turns[i] = walk(turn)
        return count

    def _pii(self, text: str, taken=()) -> list[list]:
        """Personal values to act on in `text` as [start, end, kind, mode], leaving out any that overlap `taken`."""
        if not self.pii:
            return []
        return [[a, b, kind, mode] for a, b, kind, mode in self.pii.spans(text) if not any(a < y and b > x for x, y, *_ in taken)]

    def _mask(self, kind: str, value: str) -> str:
        return MASK if kind == "secret" else self.labels(kind, value)

    def secret_mode(self) -> str:
        """always, ask or off: the user's setting for secrets. ask is the default, and means redact when asking is off."""
        return self.pii.modes()["secret"] if self.pii else "ask"

    def _image_spans(self, texts: list[str]) -> list[list]:
        off = self.secret_mode() == "off"
        return [([] if off else list(spans)) + [s[:2] for s in self._pii(t, spans)] for t, spans in zip(texts, self._guard(texts, [None] * len(texts)))]

    def _images(self, slots, mode: str, body=None) -> dict:
        """GUARD_IMAGES=redact or redact_thorough: paint over secrets in screenshots; withhold one that cannot be checked."""
        from redactd.proxy.imageguard import ImageGuard
        if self.image_guard is None:
            self.image_guard = ImageGuard(self._image_spans, "thorough" if mode.endswith("thorough") else "cheap")
        out = {"images": 0, "images_redacted": 0, "images_withheld": 0, "image_stats": []}
        where = None
        for c, k in slots:
            for content, i in list(image_blocks(c[k])):
                src = content[i]["source"]
                h = hashlib.sha256(src["data"].encode()).hexdigest()
                if h not in self.image_cache:
                    try:
                        data, stats = self.image_guard.redact(base64.b64decode(src["data"]), src.get("media_type", "image/jpeg"), sorted(self.known))
                    except Exception as e:  # fail closed
                        data, stats = None, {"status": f"image_guard_error: {type(e).__name__}"}
                    new = None if data is None else base64.b64encode(data).decode()
                    self.image_cache[h] = (new, new is not None and new != src["data"])
                    if self.events and (new is None or new != src["data"]):
                        if where is None:
                            where = sources(body) if body is not None else {}
                        self.events.screenshot(stats.get("flagged_text") or [], withheld=new is None,
                                               **where.get(c.get("tool_use_id") or c.get("call_id"), {}))
                    out["image_stats"].append({k2: v for k2, v in stats.items() if k2 != "flagged_text"})
                new, changed = self.image_cache[h]
                out["images"] += 1
                if new is None:
                    content[i] = {"type": "text", "text": IMAGE_NOTE}
                    out["images_withheld"] += 1
                elif changed:
                    src["data"] = new
                    out["images_redacted"] += 1
        return out

    def _guard(self, texts: list[str], cmds: list) -> list[list]:
        if self.guard_fn:
            return [[[int(s[0]), int(s[1])] for s in self.guard_fn(t, c)] for t, c in zip(texts, cmds)]
        req = urllib.request.Request(self.url + "/redact", data=json.dumps({"texts": texts, "commands": cmds}).encode(),
                                     headers={"content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.load(r)["spans"]

    def _ask(self, body, items, key, found) -> set:
        """Tell the user what was found and, when asking is on, let them choose. Returns the hashes to send as they are.

        Values already redacted once in this run are redacted again without asking. No answer means redact.
        """
        src, why, call = sources(body), intents(body), {}
        for c, _, _, s, cmd in items:
            call.setdefault(key(s, cmd), c.get("tool_use_id") or c.get("call_id"))
        from redactd.pii import KINDS
        new = lambda s, sp: sp[3] == "ask" and s[sp[0]:sp[1]].strip() not in self.known
        fresh = [(s, [sp for sp in spans if new(s, sp)], cmd, h) for s, spans, cmd, h in found if any(new(s, sp) for sp in spans)]
        answer = None
        if self.ask and fresh:
            from redactd.events import context, preview
            asked = [{"command": (cmd or "")[:300], **src.get(call.get(h), {}), **why.get(call.get(h), {}),
                      "where": context(s, a, b)[:400], "preview": preview(s[a:b]), "length": b - a, "what": KINDS.get(kind, "secret"),
                      **({} if kind == "secret" else {"value": s[a:b][:200]}),   # shown in the question, so the user can see what they are sending
                      "line": s.count("\n", 0, a) + 1, "lines": s.count("\n") + 1}
                     for s, spans, cmd, h in fresh for a, b, kind, _ in spans]
            answer = self._unlocked(lambda: self.ask(asked))
        sent = {h for _, _, _, h in fresh} if answer == "allow" else set()
        if self.events:
            for s, spans, cmd, h in found:
                self.events.text(s, [[a, b, {"what": KINDS.get(kind, "secret"), "status": "sent" if h in sent and mode == "ask" else "redacted",
                                             **({} if kind == "secret" else {"placeholder": self.labels(kind, s[a:b])})}]
                                     for a, b, kind, mode in spans], cmd, **src.get(call.get(h), {}))
        return sent

    def body(self, raw: bytes) -> tuple[bytes, dict | None]:
        """Returns (new body, stats); stats is None when the body has no tool output."""
        try:
            body = json.loads(raw)
        except ValueError:
            return raw, None
        hidden = self.hide_again(body)
        slots = list(tool_outputs(body))
        if not slots:
            return (json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode() if hidden else raw), None
        t0 = time.perf_counter()
        # GUARD_IMAGES=withhold drops screenshots; the default sends them unchanged and unchecked.
        image_mode = self.image_mode or os.environ.get("GUARD_IMAGES", "pass")
        withheld = sum(withhold_images(c[k]) for c, k in slots) if image_mode == "withhold" else 0
        ran = commands(body)
        items = [(c, k, p, s, ran.get(c.get("tool_use_id") or c.get("call_id"))) for c, k in slots
                 for p, s in strings(c[k]) if len(s) >= MIN_LEN]
        key = lambda s, cmd: hashlib.sha256(json.dumps([s, cmd]).encode()).hexdigest()
        # Another request is already asking about some of this output: wait for that answer, do not ask twice.
        open_ = {key(s, cmd) for *_, s, cmd in items} & set(self.asking)
        if open_:
            waits = [self.asking[h] for h in open_]
            self._unlocked(lambda: [e.wait(self.hold) for e in waits])
        new = list({key(s, cmd): (s, cmd) for *_, s, cmd in items if key(s, cmd) not in self.cache}.items())
        # Only output the agent has just produced is asked about. Older output is history: after a restart it is
        # all unseen again, and asking about every value in a long conversation helps nobody. It is redacted.
        late = latest(body)
        current = {key(s, cmd) for c, _, _, s, cmd in items if id(c) in late}
        status, held = "ok", None
        if new:
            try:
                replacements, found, pii = {}, [], 0
                spans_for = self._guard([s for _, (s, _) in new], [cmd for _, (_, cmd) in new])
                secrets = self.secret_mode()
                for (h, (s, cmd)), spans in zip(new, spans_for, strict=True):
                    if any(type(a) is not int or type(b) is not int or not 0 <= a < b <= len(s) for a, b in spans):
                        raise ValueError("invalid guard span")
                    spans = [] if secrets == "off" else [[a, b, "secret", secrets] for a, b in spans]
                    spans = [sp for sp in spans + self._pii(s, spans) if s[sp[0]:sp[1]].strip() not in self.allowed]
                    if h not in current:
                        spans = [[a, b, kind, "always"] for a, b, kind, _ in spans]
                    if spans:
                        found.append((s, spans, cmd, h))
                    else:
                        replacements[h] = s
                done = threading.Event()
                mine = [h for _, _, _, h in found]
                self.asking.update({h: done for h in mine})
                try:
                    sent = self._ask(body, items, key, found) if found else set()
                finally:
                    for h in mine:
                        self.asking.pop(h, None)
                    held = done     # set below, once the answer is in the cache
                for s, spans, cmd, h in found:
                    keep = [sp for sp in spans if not (h in sent and sp[3] == "ask")]   # "always" kinds are replaced whatever the answer
                    replacements[h] = apply(s, [[a, b, self._mask(kind, s[a:b])] for a, b, kind, _ in keep])
                    if self.pii and self.pii.settings.get("restore", True) and any(kind != "secret" for _, _, kind, _ in keep):
                        replacements[h] += NOTE
                    pii += sum(kind != "secret" for _, _, kind, _ in keep)
                    for sp in spans:
                        (self.known if sp in keep else self.allowed)[s[sp[0]:sp[1]].strip()] = True
                self.cache.update(replacements)
            except Exception as e:  # fail closed, and do not cache the failure
                status = f"guard_error: {type(e).__name__}"
            finally:
                if held is not None:
                    held.set()
        redacted = 0
        for c, k, p, s, cmd in items:
            out = self.cache.get(key(s, cmd), WITHHELD)
            if out != s:
                redacted += 1
                c[k] = put(c[k], p, out)
        images = self._images(slots, image_mode, body) if image_mode.startswith("redact") else {}
        withheld += images.get("images_withheld", 0)
        stats = {"ts": time.time(), "strings": len(items), "new": len(new), "redacted": redacted, "pii": pii if new and status == "ok" else 0,
                 "status": status, "ms": round(1000 * (time.perf_counter() - t0), 2), **images, "images_withheld": withheld}
        if not redacted and not withheld and not images.get("images_redacted") and not hidden:
            return raw, stats
        return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode(), stats
