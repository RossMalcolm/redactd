"""Load guard v4: tagger v4 with the format rules, the hash filter and the hex rule."""
from __future__ import annotations

import os
import threading
from pathlib import Path

THRESHOLD = 0.9
LONG_TEXT = 2000  # characters; longer texts go to the Apple GPU when there is one. This is the evaluated split:
# on saved secret sets, sending shorter text to the half-precision GPU model missed one or two more secrets.


def load_guard(model: Path, threshold: float = THRESHOLD, gpu: bool | None = None, say=print):
    """Returns guard(text, command=None) -> spans. gpu=None uses the Apple GPU for long text if PyTorch and the full
    model are there. Safe to call from several threads."""
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")  # no "PyTorch was not found" note on CPU-only installs
    from transformers import AutoTokenizer

    from redactd.guard.baselines import formats, merge
    from redactd.guard.hashes import drop_hashes, unexplained_hex
    from redactd.guard.reads import retag
    from redactd.guard.tagger import Backend, ort_fn, torch_mask_fn
    if not (model / "onnx" / "tagger-int8.onnx").exists():
        raise FileNotFoundError(f"no model at {model}: run `redactd setup` first")
    tok = AutoTokenizer.from_pretrained(model)
    small = tagger = Backend(tok, ort_fn(model / "onnx" / "tagger-int8.onnx"), threshold=threshold)
    if gpu is not False:
        try:
            import torch
            from transformers import AutoModelForTokenClassification
            if not torch.backends.mps.is_available() or not (model / "model.safetensors").exists():
                raise ImportError("no Apple GPU or no full model")
            full = AutoModelForTokenClassification.from_pretrained(model, dtype=torch.float16)
            large = Backend(tok, None, threshold=threshold, token_mask_fn=torch_mask_fn(full, "mps", max_windows=4))
            large("warm up token=abc123def456ghi789")
            tagger = lambda text: (large if len(text) >= LONG_TEXT else small)(text)
            say("long output: Apple GPU")
        except ImportError as e:
            if gpu:
                raise
            say(f"long output: CPU ({e})")
    device = "Apple GPU" if tagger is not small else "CPU"
    lock = threading.Lock()

    def guard(text: str, command: str | None = None):
        with lock:
            return merge([*drop_hashes(text, [*retag(text, tagger), *unexplained_hex(text)], command), *formats(text)])
    guard("warm up token=abc123def456ghi789")
    guard.long_output = device
    return guard
