"""What the Linux tray app shows, without Qt: titles, places, notifications and the question's wording.

These follow the macOS app (RedactdBar.swift) so the two read the same. Kept apart from the window code so they can be
tested without a display.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

ORDER = ["secret", "card", "id", "iban", "email", "phone"]          # the order of the settings rows, as on a Mac
CHOICES = [("always", "Redact all"), ("ask", "Ask"), ("off", "Allow all")]
REVEAL_SECONDS = 30


@dataclass
class Event:
    id: int
    ts: float = 0
    kind: str = "text"
    command: str = ""
    context: str = ""
    preview: str = ""
    length: int = 0
    tool: str = ""
    path: str = ""
    cwd: str = ""
    line: int = 0
    lines: int = 0
    sent: bool = False
    what: str = ""
    placeholder: str = ""
    value: str = ""        # only in a question's items: the value being asked about
    said: str = ""         # what the agent wrote just before the call
    purpose: str = ""
    asked: str = ""        # the user's latest message

    @classmethod
    def from_message(cls, m: dict, ident: int | None = None) -> "Event":
        return cls(id=m.get("id", 0) if ident is None else ident, ts=m.get("ts") or 0, kind=m.get("kind") or "text",
                   command=m.get("command") or "", context=m.get("where") or "", preview=m.get("preview") or "",
                   length=m.get("length") or 0, tool=m.get("tool") or "", path=m.get("path") or "", cwd=m.get("cwd") or "",
                   line=m.get("line") or 0, lines=m.get("lines") or 0, sent=m.get("status") == "sent",
                   what=m.get("what") or "", placeholder=m.get("placeholder") or "", value=m.get("value") or "",
                   said=m.get("said") or "", purpose=m.get("purpose") or "", asked=m.get("asked") or "")

    @property
    def title(self) -> str:
        if self.kind == "screenshot":
            return "Screenshot" + (f" · {self.tool}" if self.tool else "")
        if self.kind == "screenshot_withheld":
            return "Screenshot withheld" + (f" · {self.tool}" if self.tool else "")
        if self.command:
            return self.command
        if self.path:
            return (self.tool + " " if self.tool else "") + os.path.basename(self.path)
        return self.tool or "Tool output"

    @property
    def place(self) -> str:
        """The file's full path, or the folder a command ran in, and the line of the output."""
        home = os.path.expanduser("~")
        short = lambda p: "~" + p[len(home):] if p.startswith(home) else p
        parts = []
        if self.path:
            parts.append(short(self.path))
        if self.cwd and not self.path.startswith("/"):
            parts.append("in " + short(self.cwd))
        if self.line:
            parts.append(f"line {self.line} of {self.lines}" if self.lines > 1 else f"line {self.line}")
        return " · ".join(parts)

    @property
    def personal(self) -> bool:
        return bool(self.what) and self.what != "secret"

    @property
    def swap(self) -> str:
        """'email address → [EMAIL_1]' for personal data; empty for a secret."""
        return self.what + (f" → {self.placeholder}" if self.placeholder else "") if self.personal else ""


def plural(kind: str, n: int) -> str:
    if n == 1:
        return kind
    return "dates of birth" if kind == "date of birth" else kind + ("es" if kind.endswith("s") else "s")


def article(word: str) -> str:
    return ("an " if word[:1] in "aeiou" else "a ") + word


def notification(batch: list[Event]) -> tuple[str, str]:
    """Title and body for one notification about a burst of new redactions."""
    e = batch[0]
    source = f"the output of {e.command[:80]}" if e.command else "a tool output"
    if len(batch) > 1:
        return (f"redactd hid {len(batch)} values" if any(x.personal for x in batch) else f"redactd hid {len(batch)} secrets",
                "Before they were sent to the model provider. Open the shield in the tray to see them.")
    if e.kind == "screenshot":
        return "redactd painted over a secret", "A line of text in a screenshot was hidden before it was sent."
    if e.kind == "screenshot_withheld":
        return "redactd withheld a screenshot", "It could not be checked, so it was not sent."
    return (f"redactd replaced {article(e.what)}" if e.personal else "redactd hid a secret",
            f"In {source}, {e.length} characters. Open the shield in the tray to see it.")


@dataclass
class Ask:
    """A question from the guard: it is holding a request until the user chooses, or the deadline passes."""
    id: int
    deadline: float
    items: list[Event] = field(default_factory=list)

    @classmethod
    def from_message(cls, m: dict) -> "Ask":
        return cls(m["ask"], m.get("deadline") or 0, [Event.from_message(x, i) for i, x in enumerate(m.get("items") or [])])

    def groups(self) -> list[tuple[str, list[tuple[str, int]]]]:
        """What was found: one group per kind, one (text, times) row per different value."""
        order: list[str] = []
        rows: dict[str, list[list]] = {}
        for e in self.items:
            k = e.what if e.personal else "secret"
            if k not in rows:
                order.append(k)
                rows[k] = []
            text = e.value or f"starts {e.preview} · {e.length} characters"
            same = next((r for r in rows[k] if e.value and r[0] == e.value), None)
            if same:
                same[1] += 1
            else:
                rows[k].append([text, 1])
        return [(k, [(t, n) for t, n in rows[k]]) for k in order]

    def sources(self) -> list[str]:
        """The commands or files the values came from, each once."""
        seen, out = set(), []
        for e in self.items:
            s = e.title + ("" if not e.path or e.command else "  " + e.place)
            if s not in seen:
                seen.add(s)
                out.append(s)
        return out

    def question(self) -> str:
        """'Send this secret to the model?', 'Send 6 email addresses and 6 phone numbers to the model?'"""
        found = self.groups()
        if len(self.items) == 1 and found:
            return f"Send this {found[0][0]} to the model?"
        parts = [f"{len(rows)} {plural(k, len(rows))}" for k, rows in found]
        listed = ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0]
        return f"Send {listed} to the model?"
