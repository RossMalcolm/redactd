"""The Linux screenshot reader (proxy/imgguard_linux.py): its boxes, its painting, its protocol, and, where RapidOCR and its
models are installed, reading a planted key and painting it out."""
import json
import random
import re
import string
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from redactd import paths, system
from redactd.proxy import imageguard, imgguard_linux

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # the Mac: Pillow is a Linux dependency only
    Image = None

# Taken once, at import: other test modules point REDACTD_HOME at a temporary folder while the suite runs.
OCR = paths.OCR
HAVE_READER = Image is not None and system.SCREENSHOT_READER and system.LINUX and not imageguard.ocr_models_missing()


def fake_key(seed: int) -> str:
    """A made-up key, built at run time so no key-shaped text sits in the source."""
    r = random.Random(seed)
    return "sk-proj-" + "".join(r.choice(string.ascii_letters + string.digits) for _ in range(32))


def page(lines: list[str], size=(900, 60 * 5)) -> "Image.Image":
    img = Image.new("RGB", size, "white")
    d, font = ImageDraw.Draw(img), ImageFont.load_default(24)
    for i, text in enumerate(lines):
        d.text((24, 24 + 50 * i), text, fill=(30, 30, 30), font=font)
    return img


def helper(*commands: dict) -> list[dict]:
    p = subprocess.run([sys.executable, "-m", "redactd.proxy.imgguard_linux", str(OCR)],
                       input="".join(json.dumps(c) + "\n" for c in commands), capture_output=True, text=True, timeout=120)
    return [json.loads(l) for l in p.stdout.splitlines()]


@unittest.skipIf(Image is None, "Pillow is not installed")
class Painting(unittest.TestCase):
    def test_a_pixel_polygon_becomes_a_fraction_box_from_the_bottom_left(self):
        # a line 100..300 across, 20..40 down, in a 400x200 image
        x, y, w, h = imgguard_linux.box([[100, 20], [300, 20], [300, 40], [100, 40]], 400, 200)
        self.assertAlmostEqual(x, 0.25)
        self.assertAlmostEqual(y, 0.8)      # its bottom edge is 40 px down, so 160 px up
        self.assertAlmostEqual(w, 0.5)
        self.assertAlmostEqual(h, 0.1)

    def test_a_box_reaching_past_the_edge_is_clipped(self):
        x, y, w, h = imgguard_linux.box([[-5, -3], [410, -3], [410, 30], [-5, 30]], 400, 200)
        self.assertEqual((x, w), (0.0, 1.0))
        self.assertAlmostEqual(y + h, 1.0)

    def test_paint_covers_the_box_and_nothing_far_from_it(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "in.png", Path(d) / "out.png"
            Image.new("RGB", (400, 200), "white").save(src)
            box = imgguard_linux.box([[100, 20], [300, 20], [300, 40], [100, 40]], 400, 200)
            answer = imgguard_linux.paint({"path": str(src), "out": str(out), "boxes": [box], "pad": 6})
            with Image.open(out) as img:
                img.load()
            self.assertEqual(img.getpixel((200, 30)), (0, 0, 0))          # the middle of the line
            self.assertEqual(img.getpixel((95, 16)), (0, 0, 0))           # inside the padding
            self.assertEqual(img.getpixel((200, 100)), (255, 255, 255))   # well below it
            self.assertAlmostEqual(answer["area"], (212 * 32) / (400 * 200), places=3)

    def test_paint_keeps_the_format_and_drops_transparency(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "in.png"
            Image.new("RGBA", (50, 50), (255, 255, 255, 0)).save(src)
            for name, fmt in (("out.png", "PNG"), ("out.jpg", "JPEG")):
                imgguard_linux.paint({"path": str(src), "out": str(Path(d) / name), "boxes": [[0.1, 0.1, 0.2, 0.2]], "pad": 0})
                with Image.open(Path(d) / name) as img:
                    self.assertEqual(img.format, fmt)


class Protocol(unittest.TestCase):
    def test_bad_lines_get_an_answer_and_the_helper_keeps_going(self):
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable, "-m", "redactd.proxy.imgguard_linux", d],
                               input='not json\n{"op":"dance"}\n{"op":"read","path":"/nowhere.png"}\n',
                               capture_output=True, text=True, timeout=60)
        answers = [json.loads(l) for l in p.stdout.splitlines()]
        self.assertEqual(len(answers), 3)
        self.assertTrue(all(a["ok"] is False and "ms" in a for a in answers))
        self.assertIn("redactd setup", answers[2]["error"])                 # no models in d: says how to fix it

    def test_linux_starts_the_python_helper_once_its_models_are_there(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.multiple(system, MAC=False, LINUX=True, SCREENSHOT_READER=True), \
                mock.patch.object(imageguard, "OCR", Path(d)):
            with self.assertRaises(OSError) as e:
                imageguard.build_helper()
            self.assertIn("redactd setup", str(e.exception))
            for name in imgguard_linux.MODELS:
                (Path(d) / name).touch()
            self.assertEqual(imageguard.build_helper(), [sys.executable, "-m", "redactd.proxy.imgguard_linux", d])

    def test_without_its_models_a_screenshot_is_withheld(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.multiple(system, MAC=False, LINUX=True, SCREENSHOT_READER=True), \
                mock.patch.object(imageguard, "OCR", Path(d)):
            data, stats = imageguard.ImageGuard(lambda texts: [[] for _ in texts]).redact(b"\x89PNG", "image/png")
        self.assertIsNone(data)
        self.assertIn("image_guard_error", stats["status"])


@unittest.skipUnless(HAVE_READER, "RapidOCR or its models are not installed (run `redactd setup` on Linux)")
class Reading(unittest.TestCase):
    """Real reading with the downloaded models, and the whole path through ImageGuard."""

    def test_reads_lines_with_boxes_where_the_text_is(self):
        key = fake_key(1)
        with tempfile.TemporaryDirectory() as d:
            page(["Settings / API keys", f"Key: {key}", "Region: eu-west-2"]).save(Path(d) / "p.png")
            (r,) = helper({"op": "read", "path": str(Path(d) / "p.png"), "scale": 1, "contrast": 1})
        self.assertTrue(r["ok"], r)
        line = next(l for l in r["lines"] if key[8:20] in l["text"])
        x, y, w, h = line["box"]
        self.assertLess(abs((1 - y - h / 2) * 300 - 86), 15)     # second line: its middle about 86 px down
        self.assertLess(x * 900, 40)

    def test_thorough_readings_enlarge_and_raise_contrast(self):
        with tempfile.TemporaryDirectory() as d:
            page(["hello reader"]).save(Path(d) / "p.png")
            answers = helper(*({"op": "read", "path": str(Path(d) / "p.png"), "scale": s, "contrast": c}
                               for s, c in imageguard.PASSES["thorough"]))
        self.assertEqual(len(answers), 3)
        for a in answers:
            self.assertTrue(any("hello" in l["text"] for l in a["lines"]), a)

    def test_a_planted_key_is_painted_out_and_the_rest_stays_readable(self):
        keys = [fake_key(2), fake_key(3)]
        flag = lambda texts: [[m.span() for m in re.finditer(r"sk-proj-\w+", t)] for t in texts]
        g = imageguard.ImageGuard(flag)
        try:
            with tempfile.TemporaryDirectory() as d, mock.patch.object(imageguard, "OCR", OCR):
                page(["Keys for the shop project", f"live {keys[0]}", "Plan: Team", f"test {keys[1]}"]).save(Path(d) / "p.png")
                data, stats = g.redact((Path(d) / "p.png").read_bytes(), "image/png")
                self.assertEqual(stats["status"], "ok")
                self.assertEqual(stats["boxes"], 2)
                (Path(d) / "out.png").write_bytes(data)
                (after,) = helper({"op": "read", "path": str(Path(d) / "out.png"), "scale": 1, "contrast": 1})
        finally:
            g.close()
        text = "\n".join(l["text"] for l in after["lines"])
        for k in keys:
            self.assertNotIn(k[8:16], text)
        self.assertIn("Plan", text)
        self.assertIn("shop", text)


if __name__ == "__main__":
    unittest.main()
