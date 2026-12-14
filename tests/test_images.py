import base64
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from redactd.proxy.imageguard import long_mixed_tokens, near  # noqa: E402
from redactd.proxy.redact import IMAGE_NOTE, Redactor  # noqa: E402

SECRET = "Qz7pLm94xTvb2kkR8sWd"


def body(image=b"not a real image"):
    block = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(image).decode()}}
    result = {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "page loaded"}, block]}
    return json.dumps({"messages": [{"role": "user", "content": [result]}]}).encode()


def parts(raw):
    return json.loads(raw)["messages"][0]["content"][0]["content"]


class FakeImageGuard:
    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    def redact(self, data, media_type, known):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer, {"status": "ok"}


class Images(unittest.TestCase):
    def redactor(self, mode, answer=None):
        r = Redactor("http://127.0.0.1:9")
        r._guard = lambda texts, commands: [[] for _ in texts]
        r.image_mode = mode
        r.image_guard = FakeImageGuard(answer)
        return r

    def test_pass_leaves_the_request_alone(self):
        raw = body()
        new, stats = self.redactor("pass").body(raw)
        self.assertEqual(new, raw)

    def test_withhold_replaces_the_image_with_a_note(self):
        new, stats = self.redactor("withhold").body(body())
        self.assertEqual(parts(new)[1], {"type": "text", "text": IMAGE_NOTE})
        self.assertEqual(stats["images_withheld"], 1)

    def test_redact_swaps_in_the_painted_image_once(self):
        r = self.redactor("redact", b"painted")
        new, stats = r.body(body())
        self.assertEqual(base64.b64decode(parts(new)[1]["source"]["data"]), b"painted")
        self.assertEqual(stats["images_redacted"], 1)
        again, _ = r.body(body())  # resent history: same answer, no second reading
        self.assertEqual(parts(again), parts(new))
        self.assertEqual(r.image_guard.calls, 1)

    def test_redact_withholds_an_image_it_cannot_check(self):
        for answer in (None, RuntimeError("reader failed")):
            new, stats = self.redactor("redact", answer).body(body())
            self.assertEqual(parts(new)[1], {"type": "text", "text": IMAGE_NOTE})
            self.assertEqual(stats["images_withheld"], 1)

    def test_near_allows_a_few_misread_characters(self):
        misread = SECRET.replace("Q", "O").replace("7", "T")
        self.assertTrue(near(f"key {misread} end", SECRET))
        self.assertFalse(near("key AAAAAAAAAAAAAAAAAAAA end", SECRET))

    def test_long_mixed_tokens(self):
        text = f"token {SECRET} for the administrator account, https://example.com/docs"
        self.assertEqual([text[a:b] for a, b in long_mixed_tokens(text)], [SECRET])


if __name__ == "__main__":
    unittest.main()
