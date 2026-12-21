"""Redact secrets inside a screenshot: read its text on the device, ask the text guard, paint over flagged lines.

Two settings:
  cheap     one reading of the image as it is; the text guard decides.
  thorough  three readings (as is, enlarged 2x, enlarged 3x with more contrast), and besides the text guard a plain
            rule that flags any long mixed token. Slower and paints more.

`known` values (already redacted from text in the same run) are also searched for, allowing a few wrong characters.
Returns None for the image when anything fails, so the caller can withhold it.

The reading and painting is done by a helper process, one per guard, that answers JSON lines: on macOS imgguard.swift
(Apple's Vision framework), compiled once with `swiftc`; on Linux imgguard_linux.py (RapidOCR), whose models are
downloaded once. `redactd setup` does either.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "imgguard.swift"
from redactd.paths import HELPER as BINARY, OCR  # noqa: E402
PASSES = {"cheap": [(1.0, 1.0)], "thorough": [(1.0, 1.0), (2.0, 1.0), (3.0, 1.6)]}
TOKEN = re.compile(r"[A-Za-z0-9_\-+/=.]{20,}")
MAX_WRONG = 3


def long_mixed_tokens(text: str) -> list[tuple[int, int]]:
    """Thorough only: any run of 20 or more key-like characters holding both letters and digits."""
    return [m.span() for m in TOKEN.finditer(text)
            if re.search(r"\d", m[0]) and re.search(r"[A-Za-z]", m[0]) and not m[0].startswith(("http", "www."))]


def near(text: str, value: str, wrong: int = MAX_WRONG) -> list[tuple[int, int]]:
    """Places where `value` appears in `text` with at most `wrong` substituted characters."""
    n, out = len(value), []
    for i in range(len(text) - n + 1):
        bad = 0
        for a, b in zip(text[i:i + n], value):
            if a != b:
                bad += 1
                if bad > wrong:
                    break
        else:
            out.append((i, i + n))
    return out


def ocr_models_missing() -> list[str]:
    """Linux: the screenshot reader's model files that are not downloaded yet (`redactd setup` fetches them)."""
    from redactd.proxy.imgguard_linux import MODELS
    return [name for name in MODELS if not (OCR / name).exists()]


def build_helper(force: bool = False) -> list[str]:
    """The command that starts the screenshot reader. On macOS, compile it first if it is missing or older than its source."""
    from redactd import system
    if not system.SCREENSHOT_READER:
        raise OSError(system.not_here("The screenshot reader"))
    if system.LINUX:
        if missing := ocr_models_missing():
            raise OSError(f"the screenshot reader's models are not downloaded ({', '.join(missing)}); run `redactd setup`")
        return [sys.executable, "-m", "redactd.proxy.imgguard_linux", str(OCR)]
    if force or not BINARY.exists() or BINARY.stat().st_mtime < SOURCE.stat().st_mtime:
        BINARY.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["swiftc", "-O", "-o", str(BINARY), str(SOURCE)], check=True, capture_output=True)
    return [str(BINARY)]


class ImageGuard:
    def __init__(self, guard, mode: str = "cheap", pad: int = 6):
        """guard(texts) -> one list of [start, end] spans per text."""
        self.guard, self.mode, self.pad, self.proc = guard, mode, pad, None

    def _helper(self):
        if self.proc is None or self.proc.poll() is not None:
            self.proc = subprocess.Popen(build_helper(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        return self.proc

    def _ask(self, command: dict) -> dict:
        p = self._helper()
        p.stdin.write(json.dumps(command) + "\n")
        p.stdin.flush()
        answer = json.loads(p.stdout.readline())
        if not answer.get("ok"):
            raise RuntimeError(answer.get("error", "helper failed"))
        return answer

    def flagged(self, lines: list[dict], known=()) -> list[dict]:
        """Lines of one reading that hold a secret, by the text guard, a known value or (thorough) the token rule."""
        text, starts, pos = "", [], 0
        for l in lines:
            starts.append(pos)
            text += l["text"] + "\n"
            pos = len(text)
        if not text.strip():
            return []
        spans = [tuple(s) for s in self.guard([text])[0]]
        for v in known:
            if len(v) >= 8:
                spans += near(text, v)
        if self.mode == "thorough":
            spans += long_mixed_tokens(text)
        hit = []
        for l, a in zip(lines, starts):
            b = a + len(l["text"])
            # at least 8 characters of the line itself: a span that only brushes a neighbouring line does not count
            if any(s < b and e > a and len(text[max(s, a):min(e, b)].strip()) >= 8 for s, e in spans):
                hit.append(l)
        return hit

    def redact(self, data: bytes, media_type: str = "image/jpeg", known=()) -> tuple[bytes | None, dict]:
        """Returns (image to send, stats). The image is the original when nothing was flagged, None on failure."""
        t0 = time.perf_counter()
        stats = {"mode": self.mode, "status": "ok", "lines": 0, "boxes": 0, "area": 0.0, "read_ms": 0.0, "judge_ms": 0.0, "paint_ms": 0.0}
        ext = ".png" if "png" in media_type else ".jpg"
        try:
            with tempfile.TemporaryDirectory() as d:
                src, out = Path(d) / ("in" + ext), Path(d) / ("out" + ext)
                src.write_bytes(data)
                boxes, texts = [], []
                for scale, contrast in PASSES[self.mode]:
                    r = self._ask({"op": "read", "path": str(src), "scale": scale, "contrast": contrast})
                    stats["read_ms"] += r["ms"]
                    stats["lines"] = max(stats["lines"], len(r["lines"]))
                    t = time.perf_counter()
                    hit = self.flagged(r["lines"], known)
                    stats["judge_ms"] += 1000 * (time.perf_counter() - t)
                    boxes += [l["box"] for l in hit]
                    texts += [l["text"] for l in hit]
                stats["boxes"], stats["flagged_text"] = len(boxes), texts
                if boxes:
                    p = self._ask({"op": "paint", "path": str(src), "out": str(out), "boxes": boxes, "pad": float(self.pad)})
                    stats["paint_ms"], stats["area"] = p["ms"], round(p["area"], 4)
                    data = out.read_bytes()
        except Exception as e:  # fail closed
            stats["status"] = f"image_guard_error: {type(e).__name__}"
            data = None
        stats["ms"] = round(1000 * (time.perf_counter() - t0), 1)
        stats["judge_ms"] = round(stats["judge_ms"], 1)
        return data, stats

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        if self.proc:
            self.proc.stdout.close()
