"""Load guard v4: tagger v4 with the format rules, the hash filter and the hex rule."""
from __future__ import annotations

import os
import random
import string
import threading
from pathlib import Path

THRESHOLD = 0.9
LONG_TEXT = 2000  # characters; longer texts go to the GPU when there is one. This is the evaluated split:
# on saved secret sets, sending shorter text to the half-precision GPU model missed one or two more secrets.


def canaries() -> list[tuple[str, str]]:
    """Made-up secrets with no known format, which only the model can find: (text, secret). New ones each start."""
    rng = random.SystemRandom()
    r = lambda n: "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(n))
    out = []
    for line in ("aws_secret_access_key = {}", "DATABASE_URL=postgres://app:{}@db.internal:5432/prod", "key: {}"):
        value = r(32)
        out.append((f"import os\n{line.format(value)}\nprint('ok')\n", value))
    return out


def reliable(backend) -> bool:
    """Does this backend find made-up secrets that the full model finds? The 8-bit model loses precision on x86
    processors without VNNI (an onnxruntime limitation: its 8-bit maths saturates there) and then misses most
    secrets. Apple silicon is not affected."""
    for text, value in canaries():
        at = text.find(value)
        if not any(a <= at and at + len(value) <= b for a, b in backend(text)):
            return False
    return True


def load_guard(model: Path, threshold: float = THRESHOLD, gpu: bool | None = None, say=print):
    """Returns guard(text, command=None) -> spans. gpu=None uses a GPU (Apple or NVIDIA) if PyTorch and the full model
    are there. Safe to call from several threads.

    Short text goes to the 8-bit model on the CPU, as evaluated. If that model misses the canary secrets on this
    processor, short text goes to the full model instead: on the GPU in full precision when there is one, else on
    the CPU. Without PyTorch and the full weights the 8-bit model is kept and guard.weak is set, so doctor can say so.
    """
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")  # no "PyTorch was not found" note on CPU-only installs
    from transformers import AutoTokenizer

    from redactd import system
    from redactd.guard.baselines import formats, merge
    from redactd.guard.hashes import drop_hashes, unexplained_hex
    from redactd.guard.reads import retag
    from redactd.guard.tagger import Backend, ort_fn, torch_mask_fn
    if not (model / "onnx" / "tagger-int8.onnx").exists():
        raise FileNotFoundError(f"no model at {model}: run `redactd setup` first")
    tok = AutoTokenizer.from_pretrained(model)
    small = Backend(tok, ort_fn(model / "onnx" / "tagger-int8.onnx"), threshold=threshold)
    short_name, weak = "CPU (8-bit)", False
    full_weights = (model / "model.safetensors").exists()
    if not reliable(small):
        try:
            import torch
            from transformers import AutoModelForTokenClassification
            if not full_weights:
                raise ImportError("no full weights")
            device = system.gpu_device(torch) if gpu is not False else None
            full = AutoModelForTokenClassification.from_pretrained(model)          # full precision
            small = Backend(tok, None, threshold=threshold, token_mask_fn=torch_mask_fn(full, device or "cpu"))
            short_name = f"{system.GPU_NAME} (full model)" if device else "CPU (full model)"
            say(f"short output: {short_name}; the 8-bit model misses secrets on this processor")
        except ImportError as e:
            weak = True
            say(f"short output: CPU (8-bit), which misses secrets on this processor ({e}). "
                "To fix: " + (system.pytorch_fix() if system.LINUX else "install PyTorch, then run `redactd setup`") + ".")
    tagger = small
    long_name = "CPU" if short_name.startswith("CPU (8") else short_name.split(" (")[0]
    if gpu is not False:
        try:
            import torch
            from transformers import AutoModelForTokenClassification
            device = system.gpu_device(torch)
            if device is None or not full_weights:
                raise ImportError(f"no {system.GPU_NAME} or no full model")
            half = AutoModelForTokenClassification.from_pretrained(model, dtype=torch.float16)
            large = Backend(tok, None, threshold=threshold, token_mask_fn=torch_mask_fn(half, device, max_windows=4))
            large("warm up token=abc123def456ghi789")
            tagger = lambda text: (large if len(text) >= LONG_TEXT else small)(text)
            long_name = system.GPU_NAME
            say(f"long output: {system.GPU_NAME}")
        except ImportError as e:
            if gpu:
                raise
            say(f"long output: {long_name} ({e})")
    lock = threading.Lock()

    def guard(text: str, command: str | None = None):
        with lock:
            return merge([*drop_hashes(text, [*retag(text, tagger), *unexplained_hex(text)], command), *formats(text)])
    guard("warm up token=abc123def456ghi789")
    guard.long_output, guard.short_output, guard.weak = long_name, short_name, weak
    return guard
