"""Personal data in tool output. Found by rule: card numbers, government ID numbers, bank account numbers, email
addresses and phone numbers. Found by a small model, when it is installed (redactd.guard.people): names, street
addresses and dates of birth.

Each kind has a setting:
  always  replace it without asking
  ask     ask first (when asking is on), as for a secret
  off     never look for it

Secrets have the same setting (`secret`: always, ask or off), so one file holds every choice.

A value is replaced by a placeholder such as [EMAIL_1]. The same value gets the same placeholder for as long as the
guard runs, so the agent can still tell rows apart, join and count them without seeing the data. When the model's reply
uses a placeholder, the real value is put back on this machine (setting `restore`).

Well-known test values (example.com addresses, published test card numbers, 555 phone numbers) are left alone, and so
are your own git email address and anything on the `allow` list.

Standard library only.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

KINDS = {"card": "card number", "id": "government ID number", "iban": "bank account number",
         "email": "email address", "phone": "phone number", "name": "name", "address": "street address", "dob": "date of birth"}
BY_MODEL = ("name", "address", "dob")
MODES = ("always", "ask", "off")
# Secrets have a setting too. They are found by the secrets model, not here.
SECRET_MODES = MODES
CONTROLS = {"secret": "secret", **KINDS}      # everything with a setting, in the order the app lists it
DEFAULT = {"secret": "ask", "card": "always", "id": "always", "iban": "always", "email": "ask", "phone": "ask",
           "name": "ask", "address": "ask", "dob": "ask", "allow": [],
           "restore": True}   # put real values back into the model's reply on this machine (redactd.proxy.restore)


def digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def luhn(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def normal(kind: str, value: str) -> str:
    """One spelling per value, so `4539 1488 0343 6467` and `4539148803436467` are the same card."""
    if kind == "email":
        return value.lower()
    if kind == "iban":
        return re.sub(r"\s", "", value).upper()
    if kind in BY_MODEL:
        return " ".join(value.casefold().split())
    return digits(value)


# ---- card numbers: the issuer's prefix and length must fit, and the check digit must be right

CARD = re.compile(r"(?<![\w.+-])\d(?:[ -]?\d){12,18}(?![\w-]|\.\d)")
ISSUERS = ((r"4", (13, 16, 19)), (r"5[1-5]|2(?:2[2-9]|[3-6]\d|7[01]|720)", (16,)), (r"3[47]", (15,)),
           (r"6011|65|64[4-9]", (16,)), (r"35(?:2[89]|[3-8]\d)", (16,)), (r"30[0-5]|36|38", (14,)))
TEST_CARDS = {"4242424242424242", "4111111111111111", "4012888888881881", "4000056655665556", "4000000000000002",
              "5555555555554444", "5105105105105100", "5200828282828210", "2223003122003222", "378282246310005",
              "371449635398431", "6011111111111117", "6011000990139424", "3566002020360505", "30569309025904", "38520000023237"}


def is_card(text: str) -> bool:
    n = digits(text)
    if len(set(re.findall(r"[ -]", text))) > 1 or n in TEST_CARDS or len(set(n)) < 4:
        return False
    return any(re.match(prefix, n) and len(n) in sizes for prefix, sizes in ISSUERS) and luhn(n)


# ---- government IDs: US Social Security numbers (written with dashes) and Canadian Social Insurance numbers

SSN = re.compile(r"(?<![\w.-])(\d{3})-(\d{2})-(\d{4})(?![\w-])")
SIN = re.compile(r"(?<![\w.-])\d{3}([ -])\d{3}\1\d{3}(?![\w-]|[ ]\d)")
TEST_IDS = {"123456789", "078051120", "219099999", "046454286", "111111118"}


def is_ssn(m: re.Match) -> bool:
    area, group, serial = m.groups()
    return not (area in ("000", "666") or area[0] == "9" or group == "00" or serial == "0000" or digits(m[0]) in TEST_IDS)


def is_sin(text: str) -> bool:
    n = digits(text)
    return n[0] not in "08" and n not in TEST_IDS and len(set(n)) > 2 and luhn(n)


# ---- bank accounts: international account numbers, checked by their own check digits

IBAN = re.compile(r"(?<![\w-])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?(?![\w-])")
TEST_IBANS = {"GB82WEST12345698765432", "DE89370400440532013000", "GB33BUKB20201555555555", "FR1420041010050500013M02606"}


def is_iban(text: str) -> bool:
    s = normal("iban", text)
    if not 15 <= len(s) <= 34 or s in TEST_IBANS:
        return False
    moved = s[4:] + s[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


# ---- email addresses

EMAIL = re.compile(r"(?<![\w.+/@-])[A-Za-z0-9][\w.+-]{0,63}@((?:[A-Za-z0-9-]+\.)+([A-Za-z]{2,24}))(?![\w-])")
NOT_PEOPLE = {"git", "hg", "svn", "noreply", "no-reply", "donotreply", "do-not-reply", "root", "user", "username", "you", "name",
              "email", "someone", "nobody", "postmaster", "mailer-daemon", "foo", "bar", "test", "admin", "info", "support", "hello"}
TEST_DOMAINS = re.compile(r"(^|\.)(example\.(com|org|net)|example|test|invalid|local|localhost|localdomain|noreply\.github\.com|"
                          r"email\.com|domain\.com|company\.com|acme\.com|yourdomain\.com|mydomain\.com)$")
FILE_ENDINGS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "ico", "js", "ts", "tsx", "jsx", "py", "rb", "go", "rs", "json", "yaml",
                "yml", "toml", "css", "html", "md", "txt", "lock", "map", "so", "zip", "gz", "whl", "service", "git"}


def is_email(m: re.Match, text: str) -> bool:
    local, domain, ending = m[0].split("@")[0].lower(), m[1].lower(), m[2].lower()
    if local in NOT_PEOPLE or ending in FILE_ENDINGS or TEST_DOMAINS.search(domain):
        return False
    return not re.match(r":[\w~/.]", text[m.end():m.end() + 2])     # user@host:path is a remote, not a mailbox


# ---- phone numbers: written with a country code, or in the North American form with separators

PHONE_INTL = re.compile(r"(?<![\w.+-])\+[1-9]\d{0,2}(?:[ .-]?\(?\d{1,4}\)?){2,5}(?![\w-])")
PHONE_NA = re.compile(r"(?<![\w.+-])(?:1[ .-])?(?:\(([2-9]\d{2})\) ?|([2-9]\d{2})[ .-])([2-9]\d{2})[ .-](\d{4})(?![\w-]|\.\d)")


def is_phone(m: re.Match, text: str) -> bool:
    n = digits(m[0])
    if m.re is PHONE_INTL:
        line_start = m.start() == 0 or text[m.start() - 1] == "\n"   # a `+` that opens a line is a diff, not a country code
        return 8 <= len(n) <= 15 and not line_start and len(set(n)) > 3 and "555" not in n[:7]
    return m[3] != "555" and len(set(n)) > 3


def find(text: str, kinds=KINDS, model=None) -> list[tuple[int, int, str]]:
    """Every personal value in `text` as (start, end, kind), in order, with no two overlapping. `model` is the
    personal-data tagger, text -> [(start, end, kind)]; where it and a rule overlap, the rule's answer is kept."""
    hits = []
    if "card" in kinds:
        hits += [(*m.span(), "card") for m in CARD.finditer(text) if is_card(m[0])]
    if "id" in kinds:
        hits += [(*m.span(), "id") for m in SSN.finditer(text) if is_ssn(m)]
        hits += [(*m.span(), "id") for m in SIN.finditer(text) if is_sin(m[0])]
    if "iban" in kinds:
        hits += [(*m.span(), "iban") for m in IBAN.finditer(text) if is_iban(m[0])]
    if "email" in kinds and "@" in text:
        hits += [(*m.span(), "email") for m in EMAIL.finditer(text) if is_email(m, text)]
    if "phone" in kinds:
        hits += [(*m.span(), "phone") for rule in (PHONE_INTL, PHONE_NA) for m in rule.finditer(text) if is_phone(m, text)]
    if model and any(k in kinds for k in BY_MODEL):
        hits += [(a, b, kind) for a, b, kind in model(text) if kind in kinds and kind in BY_MODEL
                 and not any(a < y and b > x for x, y, _ in hits)]
    out = []
    for a, b, kind in sorted(hits, key=lambda h: (h[0], -h[1])):
        if not out or a >= out[-1][1]:
            out.append((a, b, kind))
    return out


def own_identity() -> list[str]:
    """Your own git email address: an agent working in your repositories sees it all day."""
    try:
        r = subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True, timeout=5)
        return [r.stdout.strip()] if r.returncode == 0 and r.stdout.strip() else []
    except (OSError, subprocess.SubprocessError):
        return []


class Policy:
    """The settings, read from a JSON file and read again whenever the file changes."""

    def __init__(self, path: Path | None = None, own=(), settings: dict | None = None):
        self.path, self.own, self.stamp = path, [v.lower() for v in own], None
        self.model = None     # the personal-data tagger, when it is installed (redactd.guard.people.load_people)
        self.settings = {**DEFAULT, **(settings or {})}
        self.load()

    def load(self):
        if not self.path:
            return
        try:
            stamp = self.path.stat().st_mtime_ns
        except OSError:
            stamp = 0
        if stamp == self.stamp:
            return
        self.stamp, self.settings = stamp, dict(DEFAULT)
        if stamp:
            try:
                saved = json.loads(self.path.read_text())
                self.settings.update({k: v for k, v in saved.items() if k in DEFAULT})
            except (OSError, ValueError, AttributeError):
                pass

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.settings, indent=2) + "\n")
        self.stamp = None

    def modes(self) -> dict[str, str]:
        """The setting of every kind, secrets included; a value that is not a valid setting reads as the default."""
        self.load()
        ok = lambda k: SECRET_MODES if k == "secret" else MODES
        return {k: self.settings.get(k) if self.settings.get(k) in ok(k) else DEFAULT[k] for k in CONTROLS}

    def set(self, kind: str, mode: str) -> bool:
        """Change one kind's setting and save it. False when the kind or the setting is not one we know."""
        if kind not in CONTROLS or mode not in (SECRET_MODES if kind == "secret" else MODES):
            return False
        self.load()
        self.settings[kind] = mode
        self.save()
        return True

    def allowed(self, kind: str, value: str) -> bool:
        skip = {str(v).lower() for v in self.settings.get("allow") or []} | set(self.own)
        return value.lower() in skip or normal(kind, value) in skip

    def spans(self, text: str) -> list[tuple[int, int, str, str]]:
        """(start, end, kind, mode) for each value found; mode is "always" or "ask"."""
        modes = self.modes()
        hits = [h for h in find(text, [k for k in KINDS if modes[k] != "off"], self.model) if not self.allowed(h[2], text[h[0]:h[1]])]
        return [(a, b, k, modes[k]) for a, b, k in hits]


class Labels:
    """value -> placeholder, the same one every time. Kept in memory only."""

    def __init__(self, keep: int = 20000):
        self.keep, self.names, self.counts = keep, {}, {}
        self.values = {}      # placeholder -> the value as it was first written

    def __call__(self, kind: str, value: str) -> str:
        key = (kind, normal(kind, value))
        if key not in self.names:
            self.counts[kind] = self.counts.get(kind, 0) + 1
            self.names[key] = f"[{kind.upper()}_{self.counts[kind]}]"
            self.values[self.names[key]] = value
            while len(self.names) > self.keep:
                self.values.pop(self.names.pop(next(iter(self.names))), None)
        return self.names[key]
