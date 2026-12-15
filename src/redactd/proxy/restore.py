"""Put real values back into the model's reply, on this machine.

The model was sent placeholders such as [EMAIL_1] (redactd.pii). When its reply uses one, in a tool call or in its
text, the placeholder is swapped for the real value before the reply reaches the agent, so the tool runs on the real
data. The provider never saw the value. The redactor hides it again when the agent sends its own message back as
history (`Redactor.hide_again`).

Replies are streamed: a placeholder can arrive split over several events, so a tail that could be the start of one is
held until the next event of the same block. The model's reasoning is never changed: providers sign it.

Standard library only.
"""
from __future__ import annotations

import copy
import json
import re

PLACE = re.compile(r"\[[A-Z]{2,8}_\d{1,6}\]")
PARTIAL = re.compile(r"\[(?:[A-Z]{0,8}|[A-Z]{2,8}_\d{0,6})$")     # a tail that may still become a placeholder
ENCODED = ("arguments", "partial_json")                            # fields that hold JSON written out as text
SIGNED = ("thinking", "redacted_thinking", "reasoning")            # blocks the provider signs; left as they are


class Restorer:
    """lookup(placeholder) -> real value or None. `count` is how many it has put back."""

    def __init__(self, lookup, restored=None):
        self.lookup, self.restored, self.count = lookup, restored, 0

    def swap(self, text: str, encoded: bool = False) -> str:
        """`encoded`: the text is JSON source, so the value goes in with JSON's escapes."""
        if "[" not in text:
            return text

        def put(m):
            value = self.lookup(m[0])
            if value is None:
                return m[0]
            self.count += 1
            if self.restored is not None:
                self.restored[value] = m[0]
            return json.dumps(value, ensure_ascii=False)[1:-1] if encoded else value
        return PLACE.sub(put, text)

    def whole(self, obj, key=None):
        """Swap in every text of a complete reply (or a complete event), in place where it can; returns the result."""
        if isinstance(obj, str):
            return self.swap(obj, key in ENCODED)
        if isinstance(obj, list):
            for i, v in enumerate(obj):
                obj[i] = self.whole(v, key)
        elif isinstance(obj, dict) and obj.get("type") not in SIGNED:
            for k, v in obj.items():
                if k not in ("signature", "encrypted_content", "data", "id", "type"):
                    obj[k] = self.whole(v, k)
        return obj

    def reply(self, raw: bytes) -> bytes:
        """A reply that came in one piece, as JSON."""
        try:
            body = json.loads(raw)
        except ValueError:
            return raw
        before = self.count
        self.whole(body)
        return raw if self.count == before else json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


class Events:
    """The events of one streamed reply, one JSON object at a time."""

    def __init__(self, restorer: Restorer):
        self.r, self.held, self.last = restorer, {}, {}

    def _feed(self, key, text: str, encoded: bool) -> str:
        text = self.held.pop(key, "") + text
        m = PARTIAL.search(text)
        if m:
            self.held[key], text = text[m.start():], text[:m.start()]
        return self.r.swap(text, encoded)

    def _flush(self, key) -> list[dict]:
        """What was held for a block that is now ending, as one more event of the same shape as its last."""
        tail, (event, path) = self.held.pop(key, ""), self.last.pop(key, (None, None))
        if not tail or event is None:
            return []
        extra = copy.deepcopy(event)
        target = extra
        for k in path[:-1]:
            target = target[k]
        target[path[-1]] = self.r.swap(tail, path[-1] in ENCODED or "arguments" in str(extra.get("type")))
        return [extra]

    def event(self, e) -> list:
        """One event in, the events to send out. Usually the same one, changed."""
        if not isinstance(e, dict):
            return [e]
        t = e.get("type") if isinstance(e.get("type"), str) else ""
        if t == "content_block_delta" and isinstance(e.get("delta"), dict):                    # Claude
            d, key = e["delta"], ("claude", e.get("index"))
            field = {"text_delta": "text", "input_json_delta": "partial_json"}.get(d.get("type"))
            if field and isinstance(d.get(field), str):
                self.last[key] = (copy.deepcopy(e), ("delta", field))
                d[field] = self._feed(key, d[field], field == "partial_json")
            return [e]
        if t == "content_block_stop":
            return self._flush(("claude", e.get("index"))) + [e]
        if t.startswith("response.") and t.endswith(".delta") and isinstance(e.get("delta"), str):  # OpenAI Responses
            if any(s in t for s in SIGNED):
                return [e]
            key = ("openai", e.get("item_id"), e.get("content_index"), t[:-len(".delta")])
            self.last[key] = (copy.deepcopy(e), ("delta",))
            e["delta"] = self._feed(key, e["delta"], "arguments" in t)
            return [e]
        if t.startswith("response."):
            out = []
            if t.endswith(".done"):
                out = self._flush(("openai", e.get("item_id"), e.get("content_index"), t[:-len(".done")]))
            self.r.whole(e)       # `done` and `completed` events repeat the full text
            return out + [e]
        return [e]

    def message(self, text: str) -> str:
        """One websocket message holding one event."""
        try:
            e = json.loads(text)
        except ValueError:
            return text
        before = self.r.count
        out = self.event(e)
        if self.r.count == before and len(out) == 1 and not self.held:
            return text
        # A websocket message cannot become two, so a held tail is dropped from the live text here. The `done` event
        # that follows repeats the full text, with every placeholder swapped.
        return json.dumps(out[-1], ensure_ascii=False, separators=(",", ":"))


class Stream:
    """A server-sent-events body, rewritten as it passes. Call it with each chunk of bytes, then with b"" at the end."""

    def __init__(self, restorer: Restorer):
        self.events, self.buf = Events(restorer), b""

    def __call__(self, chunk: bytes) -> bytes:
        if not chunk:
            rest, self.buf = self.buf, b""
            return rest
        self.buf += chunk
        out = []
        while True:
            ends = [(i, len(sep)) for sep in (b"\r\n\r\n", b"\n\n") if (i := self.buf.find(sep)) >= 0]
            if not ends:
                break
            i, n = min(ends)
            block, self.buf = self.buf[:i + n], self.buf[i + n:]
            out.append(self._block(block))
        return b"".join(out)

    def _block(self, block: bytes) -> bytes:
        """One event: its `event:` line, if any, and one `data:` line of JSON. Anything else passes as it is."""
        lines = block.decode("utf-8", "replace").splitlines()
        data = [l for l in lines if l.startswith("data:")]
        if len(data) != 1 or "�" in block.decode("utf-8", "replace"):
            return block
        try:
            e = json.loads(data[0][5:])
        except ValueError:
            return block
        before, was = self.events.r.count, json.dumps(e, sort_keys=True)
        out = self.events.event(e)
        if len(out) == 1 and self.events.r.count == before and json.dumps(out[0], sort_keys=True) == was:
            return block
        head = [l for l in lines if l and not l.startswith("data:")]
        return b"".join(("\n".join(head + ["data: " + json.dumps(o, ensure_ascii=False, separators=(",", ":"))]) + "\n\n").encode() for o in out)
