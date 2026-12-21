"""On-device text reader and painter for screenshots on Linux. The Linux counterpart of imgguard.swift (macOS Vision).

Reads text with RapidOCR (PaddleOCR's PP-OCRv6 models on onnxruntime, the same runtime as the guard) and paints with
Pillow. Run as `python -m redactd.proxy.imgguard_linux MODEL_DIR`; it speaks the same protocol as the Mac's helper, one
JSON command per line on stdin and one JSON answer per line on stdout:
  {"op":"read","path":P,"scale":1,"contrast":1}   -> {"ok":true,"ms":..,"lines":[{"text":..,"box":[x,y,w,h]}]}
  {"op":"paint","path":P,"out":Q,"boxes":[[x,y,w,h]],"pad":6} -> {"ok":true,"ms":..,"area":share of image covered}
Boxes are fractions of the image, origin at the bottom left (Vision's convention), so imageguard.py is the same on both.

The models are downloaded and checked by `redactd setup` (MODELS below); this helper never downloads anything.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

# name -> (url, sha256, megabytes). PP-OCRv6 small, as pinned by RapidOCR 3.10 (Apache-2.0, like the models).
MODELS = {
    "PP-OCRv6_det_small.onnx": ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx",
                                "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f", 10),
    "PP-OCRv6_rec_small.onnx": ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
                                "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884", 21),
}
DET, REC = MODELS


def engine(model_dir: Path):
    """RapidOCR with redactd's own copies of the models. No angle classifier: screenshots are upright."""
    from rapidocr import RapidOCR
    for name in MODELS:
        if not (model_dir / name).exists():
            raise FileNotFoundError(f"missing {model_dir / name}; run `redactd setup`")
    return RapidOCR(params={"Global.use_cls": False, "Global.log_level": "error",
                            "Det.model_path": str(model_dir / DET), "Rec.model_path": str(model_dir / REC)})


def load(path: str):
    from PIL import Image
    with Image.open(path) as im:
        return im.convert("RGB")


def prepared(img, scale: float, contrast: float):
    """Enlarged and, for contrast, made grey with the contrast raised: the Mac's thorough readings."""
    from PIL import Image, ImageEnhance
    if scale != 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.Resampling.LANCZOS)
    if contrast != 1:
        img = ImageEnhance.Contrast(img.convert("L")).enhance(contrast).convert("RGB")
    return img


def box(points, w: int, h: int) -> list[float]:
    """A text line's corner points in pixels (top-left origin) -> [x, y, w, h] as fractions, origin at the bottom left."""
    xs, ys = [float(p[0]) for p in points], [float(p[1]) for p in points]   # RapidOCR gives numpy float32
    x0, x1 = max(0.0, min(xs)), min(float(w), max(xs))
    y0, y1 = max(0.0, min(ys)), min(float(h), max(ys))
    return [x0 / w, 1 - y1 / h, (x1 - x0) / w, (y1 - y0) / h]


def read(ocr, c: dict) -> dict:
    original = load(c["path"])
    img = prepared(original, float(c.get("scale", 1)), float(c.get("contrast", 1)))
    r = ocr(img)
    lines = [{"text": str(t), "box": box(b, img.width, img.height)} for b, t in zip(r.boxes if r.boxes is not None else [], r.txts or ())]
    return {"ok": True, "lines": lines, "width": original.width, "height": original.height}


def paint(c: dict) -> dict:
    from PIL import ImageDraw
    img = load(c["path"])
    w, h, pad = img.width, img.height, float(c.get("pad", 6))
    draw, area = ImageDraw.Draw(img), 0.0
    for b in c["boxes"]:
        if len(b) != 4:
            continue
        left, right = b[0] * w - pad, (b[0] + b[2]) * w + pad
        top, bottom = (1 - b[1] - b[3]) * h - pad, (1 - b[1]) * h + pad
        draw.rectangle([left, top, right, bottom], fill=(0, 0, 0))
        area += max(0.0, min(right, w) - max(left, 0)) * max(0.0, min(bottom, h) - max(top, 0))
    out = c["out"]
    if out.lower().endswith(".png"):
        img.save(out, "PNG")
    else:
        img.save(out, "JPEG", quality=85)
    return {"ok": True, "area": area / (w * h)}


def main(argv: list[str]) -> int:
    answers = sys.stdout
    sys.stdout = sys.stderr   # only answers go to stdout, whatever a library prints
    ocr, failed = None, None
    for line in sys.stdin:
        t, c = time.perf_counter(), None
        try:
            c = json.loads(line)
            if c.get("op") == "read":
                if ocr is None and failed is None:
                    try:
                        ocr = engine(Path(argv[0]))
                    except Exception as e:
                        failed = f"cannot start the reader: {e}"
                answer = read(ocr, c) if ocr else {"ok": False, "error": failed}
            elif c.get("op") == "paint":
                answer = paint(c)
            else:
                answer = {"ok": False, "error": "bad command"}
        except Exception as e:
            answer = {"ok": False, "error": f"{c.get('op', 'command') if isinstance(c, dict) else 'command'} failed: {type(e).__name__}"}
        answer["ms"] = round((time.perf_counter() - t) * 1000)
        try:
            out = json.dumps(answer)
        except (TypeError, ValueError) as e:
            out = json.dumps({"ok": False, "error": f"cannot encode the answer: {e}", "ms": answer["ms"]})
        answers.write(out + "\n")
        answers.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
