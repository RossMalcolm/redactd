"""Rule-based redactors the guard model has to beat. Each maps text -> list of (start, end) spans to redact.

  known_prefix   credential formats with a recognisable prefix (gitleaks-style rules)
  key_value      values assigned to secret-sounding names, URL credentials, bearer headers
  entropy        long high-entropy strings (detect-secrets-style thresholds), no allowlist
  codex_like     only secret-named URL query parameters, mimicking the redaction seen from Codex
  rules          known_prefix + key_value + PEM blocks: the strongest rule set here
  rules_encoded  rules plus UTF-8 credentials inside bounded base64 fields
  formats        known_prefix + PEM blocks, also inside base64 fields: no guessing from variable names
"""
from __future__ import annotations

import base64
import binascii
import math
import re
from collections import Counter

KNOWN_PREFIX = [
    r"AKIA[0-9A-Z]{16}",
    r"gh[pousr]_[A-Za-z0-9]{36}",
    r"github_pat_[A-Za-z0-9]{22}_[A-Za-z0-9]{59}",
    r"[sr]k_(?:live|test)_[A-Za-z0-9]{16,}",
    r"sk-proj-[A-Za-z0-9_-]{20,}",
    r"sk-ant-[a-z0-9]+-[A-Za-z0-9_-]{20,}",
    r"xox[abpr]-[0-9A-Za-z-]{20,}",
    r"AIza[0-9A-Za-z_-]{35}",
    r"SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}",
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,}",
]
PEM = r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----"
PLACEHOLDER = re.compile(r"^(?:x+|\*+|<[^>]*>|\$\{[^}]*\}?|\{\{.*\}\}|changeme|redacted|masked|none|null|todo|your[-_a-z]*|"
                         r".*EXAMPLE|op://.*|os\.environ.*|.{0,7})$", re.I)
SECRET_NAME = r"(?:pass(?:word|wd)?|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|auth|credential|signing[_-]?key|jwt)"
KEY_VALUE = [
    # NAME=value, name: value, "name": "value", name = 'value' (the value group is what gets redacted)
    rf"(?i)(?<![A-Za-z0-9_])[A-Za-z0-9_]*{SECRET_NAME}[A-Za-z0-9_]*[\"']?[ \t]*[:=][ \t]*[\"']?(?P<v>(?!\\n)[^\s\"',;}}&)\\]+)",
    r"://[^:/@\s]+:(?P<v>[^@\s/]+)@",                       # scheme://user:password@host
    r"(?i)(?:authorization:\s*(?:bearer|token|basic)|x-api-key:)\s*(?P<v>[A-Za-z0-9._~+/=-]{8,})",
    rf"(?i)[?&][a-z_]*{SECRET_NAME}[a-z_]*=(?P<v>[^&\s)'\"]+)",
]
CODEX_LIKE = rf"(?i)[?&][a-z_]*(?:token|key|secret|password|sig)[a-z_]*=(?P<v>[^&\s)'\"]+)"
TOKEN = re.compile(r"[A-Za-z0-9+/=_.-]{20,}")
BASE64_FIELD = re.compile(r"(?<![A-Za-z0-9_+/-])[A-Za-z0-9_+/-]{24,}={0,2}(?![A-Za-z0-9_+/=-])")
BASE64_STANDARD_ALPHABET = bytes.maketrans(b"-_", b"+/")
MAX_BASE64_BYTES = 16384


def _spans(patterns: list[str], text: str, flags: int = 0) -> list[tuple[int, int]]:
    out = []
    for p in patterns:
        for m in re.finditer(p, text, flags):
            if "v" in m.re.groupindex:
                if m.group("v") is None or PLACEHOLDER.match(m.group("v")):
                    continue
                out.append(m.span("v"))
            else:
                out.append(m.span())
    return out


def known_prefix(text: str) -> list[tuple[int, int]]:
    return _spans(KNOWN_PREFIX, text)


def key_value(text: str) -> list[tuple[int, int]]:
    return _spans(KEY_VALUE, text)


def codex_like(text: str) -> list[tuple[int, int]]:
    return _spans([CODEX_LIKE], text)


def _entropy(s: str) -> float:
    counts = Counter(s)
    return -sum(c / len(s) * math.log2(c / len(s)) for c in counts.values())


def entropy(text: str) -> list[tuple[int, int]]:
    out = []
    for m in TOKEN.finditer(text):
        tok = m.group()
        is_hex = re.fullmatch(r"[0-9a-fA-F]+", tok) is not None
        if _entropy(tok) >= (3.0 if is_hex else 4.5):
            out.append(m.span())
    return out


def rules(text: str) -> list[tuple[int, int]]:
    return known_prefix(text) + key_value(text) + _spans([PEM], text, re.S)


def rules_encoded(text: str) -> list[tuple[int, int]]:
    return _with_base64(text, rules)


def _documentation_value(value: str) -> bool:
    """AWS's published EXAMPLE keys, and fillers such as sk_live_xxxxxxxx: a tail with at most 3 distinct characters."""
    return "EXAMPLE" in value or len(set(value[-12:])) <= 3


def _known_formats(text: str) -> list[tuple[int, int]]:
    keys = [(a, b) for a, b in known_prefix(text) if not _documentation_value(text[a:b])]
    return keys + _spans([PEM], text, re.S)


def formats(text: str) -> list[tuple[int, int]]:
    return _with_base64(text, _known_formats)


def merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Union of spans: sorted, with overlapping ones joined."""
    out: list[tuple[int, int]] = []
    for start, end in sorted(s[:2] for s in spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(end, out[-1][1]))
        else:
            out.append((start, end))
    return out


def _with_base64(text: str, find) -> list[tuple[int, int]]:
    """Spans from find(text), plus every base64 field whose decoded text find() matches."""
    spans = find(text)
    for field in BASE64_FIELD.finditer(text):
        start, end = field.span()
        if end - start > MAX_BASE64_BYTES:
            continue
        token = field.group().encode("ascii")
        unpadded = token.rstrip(b"=")
        try:
            decoded = base64.b64decode(unpadded + b"=" * (-len(unpadded) % 4), altchars=b"-_", validate=True)
            canonical = base64.b64encode(decoded)
            if token.translate(BASE64_STANDARD_ALPHABET) not in (canonical, canonical.rstrip(b"=")):
                continue
            decoded_text = decoded.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            continue
        if find(decoded_text):
            spans.append((start, end))
    return sorted(set(spans))


BASELINES = {"codex_like": codex_like, "known_prefix": known_prefix, "key_value": key_value,
             "entropy": entropy, "rules": rules, "rules_encoded": rules_encoded, "formats": formats}
