"""Run the personal-data tagger: text in, names, street addresses and dates of birth out.

A separate model from the secrets tagger, started from its encoder and trained on made-up records only. It needs
PyTorch and runs on the Apple GPU in half precision when there is one, else on the CPU. Without the model or PyTorch,
redactd finds personal data by rule only (redactd.pii).
"""
from __future__ import annotations

import threading
from pathlib import Path

THRESHOLD = 0.9
TRIM_START, TRIM_END = " \t\"'", " \t\"',;"


def spans(text: str, marks: list[int], labels: list[str]) -> list[tuple[int, int, str]]:
    """Runs of one label, joined across a single unmarked character, trimmed, with one-character runs dropped."""
    out, i, n = [], 0, len(marks)
    while i < n:
        if not marks[i]:
            i += 1
            continue
        k, j = marks[i], i
        while j < n and (marks[j] == k or (not marks[j] and j + 1 < n and marks[j + 1] == k and text[j] != "\n")):
            j += 1
        a, b = i, j
        while a < b and text[a] in TRIM_START:
            a += 1
        while b > a and text[b - 1] in TRIM_END:
            b -= 1
        if plausible(text, a, b, labels[k]):
            out.append((a, b, labels[k]))
        i = j
    return out


def plausible(text: str, a: int, b: int, kind: str) -> bool:
    """Drop marks that cannot be what they claim: a piece of a word, a name with no letters, an address with no
    number, a birth date with no year. On real project output most false marks were of these shapes."""
    value = text[a:b]
    if (a > 0 and text[a - 1].isalnum() and value[:1].isalnum()) or (b < len(text) and text[b].isalnum() and value[-1:].isalnum()):
        return False        # starts or ends inside a word
    digits, letters = sum(c.isdigit() for c in value), sum(c.isalpha() for c in value)
    if kind == "name":
        return len(value) >= 3 and letters >= 3 and digits == 0
    if kind == "address":
        return len(value) >= 8 and digits >= 1 and letters >= 3
    if kind == "dob":
        return len(value) >= 6 and digits >= 4
    return len(value) >= 2


def load_people(model: Path, threshold: float = THRESHOLD, gpu: bool | None = None, say=print, max_len=512, stride=64, max_windows=4):
    """Returns tagger(text) -> [(start, end, kind)], or None when the model or PyTorch is missing."""
    if not (model / "model.safetensors").exists():
        return None
    try:
        import torch
        from transformers import AutoModelForTokenClassification, AutoTokenizer
    except ImportError:
        say("names, addresses and birth dates: not checked (PyTorch is not installed)")
        return None
    on_gpu = gpu is not False and torch.backends.mps.is_available()
    tok = AutoTokenizer.from_pretrained(model)
    net = AutoModelForTokenClassification.from_pretrained(model, dtype=torch.float16 if on_gpu else torch.float32).to("mps" if on_gpu else "cpu").eval()
    labels = [net.config.id2label[i] for i in range(net.config.num_labels)]
    lock = threading.Lock()

    @torch.inference_mode()
    def tagger(text: str):
        if not text.strip():
            return []
        enc = tok([text], truncation=True, max_length=max_len, stride=stride, padding=True, return_overflowing_tokens=True,
                  return_offsets_mapping=True, return_tensors="pt")
        marks = [0] * len(text)
        with lock:
            for i in range(0, len(enc["input_ids"]), max_windows):
                probs = net(input_ids=enc["input_ids"][i:i + max_windows].to(net.device),
                            attention_mask=enc["attention_mask"][i:i + max_windows].to(net.device)).logits.float().softmax(-1)
                best, which = probs.max(-1)
                for offsets, ps, ks in zip(enc["offset_mapping"][i:i + max_windows].tolist(), best.tolist(), which.tolist()):
                    for (a, b), p, k in zip(offsets, ps, ks):
                        if b > a and k and p >= threshold:
                            marks[a:b] = [k] * (b - a)
        return spans(text, marks, labels)
    tagger("warm up: Ada Pell, 12 Main St")
    say(f"names, addresses and birth dates: {'Apple GPU' if on_gpu else 'CPU'}")
    tagger.device = "Apple GPU" if on_gpu else "CPU"
    return tagger
