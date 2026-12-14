import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from redactd.guard.reads import retag  # noqa: E402


class Reads(unittest.TestCase):
    def find(self, text, pattern):
        seen = []

        def tagger(t):
            seen.append(t)
            return [m.span() for m in re.finditer(pattern, t)]
        return [text[a:b] for a, b in retag(text, tagger)], seen[0]

    def test_one_line_read(self):
        got, seen = self.find("Read file /w/a b/state/id, lines 1-1\n1: abc123", "abc123")
        self.assertEqual(got, ["abc123"])
        self.assertTrue(seen.endswith("\n     1→abc123"))

    def test_offsets_past_line_nine(self):
        text = "Read file /w/x, lines 8-12\n" + "\n".join(f"{n}: v{n} secret{n}" for n in range(8, 13))
        self.assertEqual(self.find(text, r"secret\d+")[0], [f"secret{n}" for n in range(8, 13)])

    def test_span_across_lines_and_into_the_number(self):
        text = "Read file /w/key, lines 1-3\n1: BEGIN\n2: body\n3: END"
        self.assertEqual(self.find(text, r"(?s)BEGIN.*END")[0], ["BEGIN\n2: body\n3: END"])
        self.assertEqual(self.find(text, r" 2→body")[0], ["body"])

    def test_header_secret_is_kept(self):
        self.assertEqual(self.find("Read file /w/tok123, lines 1-1\n1: x", "tok123")[0], ["tok123"])

    def test_other_text_is_untouched(self):
        for text in ("1: abc123", "x\nRead file /w/x, lines 1-1\n1: abc123", "Read file /w/x\n1: abc123", "", "abc123\n"):
            got, seen = self.find(text, "abc123")
            self.assertEqual(seen, text)
            self.assertEqual(got, re.findall("abc123", text))

    def test_unnumbered_and_empty_lines(self):
        text = "Read file /w/x, lines 1-3\n1: a\n2: \nabc123\n4: abc123"
        self.assertEqual(self.find(text, "abc123")[0], ["abc123", "abc123"])


if __name__ == "__main__":
    unittest.main()
