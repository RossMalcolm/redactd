"""Run the span tagger: text in, character ranges to redact out.

The model reads at most 512 tokens at a time, so longer text is cut into windows that overlap by 64 tokens and the marks
are joined. Two ways to run it:

  ort_fn         8-bit ONNX on the CPU (onnxruntime). Small and quick to load; used for short text.
  torch_mask_fn  the uncompressed model in PyTorch, e.g. half precision on an Apple GPU. Faster on long text.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np


class Backend:
    """Wraps a model function; turns text into redaction spans."""

    def __init__(self, tok, logits_fn, threshold=0.9, min_len=8, max_len=512, stride=64, token_mask_fn=None):
        self.tok, self.logits_fn, self.t, self.min_len, self.max_len, self.stride = tok, logits_fn, threshold, min_len, max_len, stride
        self.token_mask_fn = token_mask_fn

    def __call__(self, text: str) -> list[tuple[int, int]]:
        return self.batch([text])[0] if text else []

    def batch(self, texts: list[str]) -> list[list[tuple[int, int]]]:
        if not texts:
            return []
        enc = self.tok(texts, truncation=True, max_length=self.max_len, stride=self.stride, padding=True,
                       return_overflowing_tokens=True, return_offsets_mapping=True, return_tensors="np")
        ids = enc["input_ids"].astype(np.int64, copy=False)
        attention = enc["attention_mask"].astype(np.int64, copy=False)
        if self.token_mask_fn is None:
            logits = self.logits_fn(ids, attention)
            e = np.exp(logits - logits.max(-1, keepdims=True))
            marked = (e / e.sum(-1, keepdims=True))[..., 1] >= self.t
        else:
            marked = self.token_mask_fn(ids, attention, self.t)
        masks = [bytearray(len(text)) for text in texts]
        for sample, offsets, selected in zip(enc["overflow_to_sample_mapping"], enc["offset_mapping"], marked, strict=True):
            mask = masks[sample]
            for a, b in offsets[selected].tolist():
                if b > a:
                    mask[a:b] = b"\x01" * (b - a)
        return [self.spans(text, mask) for text, mask in zip(texts, masks, strict=True)]

    def spans(self, text: str, mask: bytearray) -> list[tuple[int, int]]:
        spans, start = [], None
        for i, m in enumerate(mask + b"\x00"):
            if m and start is None:
                start = i
            elif not m and start is not None:
                # bridge one-character gaps inside a run (tokenizers sometimes split mid-secret)
                if i + 1 < len(mask) and mask[i + 1] and not text[i].isspace():
                    continue
                if i - start >= self.min_len:  # no credential is shorter than this
                    spans.append((start, i))
                start = None
        return spans


def ort_fn(path: Path, providers=("CPUExecutionProvider",)):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    sess = ort.InferenceSession(str(path), opts, providers=list(providers))
    return lambda ids, mask: sess.run(["logits"], {"input_ids": ids, "attention_mask": mask})[0]


def torch_mask_fn(model, device, *, max_windows=16):
    import torch
    model = model.to(device).eval()

    @torch.inference_mode()
    def fn(ids, attention, threshold):
        selected = []
        for start in range(0, len(ids), max_windows):
            stop = start + max_windows
            logits = model(input_ids=torch.from_numpy(ids[start:stop]).to(device),
                           attention_mask=torch.from_numpy(attention[start:stop]).to(device)).logits.float()
            selected.append((logits.softmax(dim=-1)[..., 1] >= threshold).cpu().numpy())
        return np.concatenate(selected)

    return fn


def export_onnx(model, tok, out: Path) -> Path:
    """Write tagger.onnx and its 8-bit version tagger-int8.onnx (needs torch, onnx and onnxruntime)."""
    import torch
    out.mkdir(parents=True, exist_ok=True)
    path = out / "tagger.onnx"
    if not path.exists():
        enc = tok("token=abc123", return_tensors="pt")
        torch.onnx.export(model.cpu().eval(), (enc["input_ids"], enc["attention_mask"]), str(path),
                          input_names=["input_ids", "attention_mask"], output_names=["logits"],
                          dynamic_axes={"input_ids": {0: "b", 1: "t"}, "attention_mask": {0: "b", 1: "t"},
                                        "logits": {0: "b", 1: "t"}}, opset_version=17, dynamo=False)
    q = out / "tagger-int8.onnx"
    if not q.exists():
        from onnxruntime.quantization import QuantType, quantize_dynamic
        quantize_dynamic(str(path), str(q), weight_type=QuantType.QInt8)
    return path
