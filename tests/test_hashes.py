import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from redactd.guard.hashes import command_prints, drop_hashes, unexplained_hex  # noqa: E402
from redactd.proxy.redact import Redactor  # noqa: E402

H40, H64 = "3f9a1c07be52d8846a0e" * 2, "3f9a1c07be52d884" * 4


def left(text, value, command=None):
    i = text.index(value)
    return drop_hashes(text, [(i, i + len(value))], command)


class Hashes(unittest.TestCase):
    def test_public_hashes_are_left_alone(self):
        for text, h, cmd in (
                (H40 + "\n", H40, "git rev-parse HEAD"), (H40 + "\n", H40, "cd /repo && git log -1 --format=%H"),
                (H64 + "\n", H64, "git rev-parse HEAD"), (f"100644 blob {H64}\tREADME.md\n", H64, None),
                (H40 + " Fix a bug\n", H40, "git --no-pager log --format='%H %s' | head -5"),
                (f"100644 blob {H40}\tREADME.md\n", H40, None), (f"100644 {H40} 0\tREADME.md\n", H40, None),
                (f"{H40} refs/heads/main\n", H40, None), (f"commit {H40} (HEAD -> main)\n", H40, None),
                (f'  "image": "app@sha256:{H64}"', H64, None), (f'checksum = "{H64}"', H64, None),
                (f"{H64}  app.py\n", H64, "shasum -a 256 app.py"),
                ("x/y v1.2.3/go.mod h1:" + "A1b2" * 10 + "C3d=\n", "A1b2" * 10 + "C3d=", None)):
            self.assertEqual(left(text, h, cmd), [], (text, cmd))

    def test_secrets_that_look_like_hashes_are_kept(self):
        for text, v, cmd in (
                (f"DEBUG config loaded sync_handle={H64}", H64, None), (f"UPSTREAM_REF={H40}", H40, "git log -5"),
                (H40 + "\n", H40, None), (H40 + "\n", H40, "cat token.txt"), (H40 + "\n", H40, "git show HEAD:token.txt"),
                (H40 + "\n", H40, "git rev-parse HEAD; cat token.txt"), (H40 + "\n", H40, "echo $(cat token.txt)"),
                (H40 + "\n", H40, "git log -1 --format=%B"), (H40 + "\n", H40, "git rev-parse HEAD\ncat token.txt"),
                (f"+{H40}\n", H40, "git log -p"), (H64[:48] + "\n", H64[:48], "git rev-parse HEAD"),
                (f"{H64}  prod\n", H64, "cat users.txt"), (f"commit: {H40}", H40, None),
                (f"revision={H40}", H40, None), (f"token sha {H40}", H40, "git log")):
            i = text.index(v)
            self.assertEqual(left(text, v, cmd), [(i, i + len(v))], (text, cmd))

    def test_only_the_hash_part_of_a_span_is_released(self):
        text = f"100644 blob {H40}\tkey=Xy7-plokijuhYGT\n"
        kept = drop_hashes(text, [(0, len(text))])
        self.assertTrue(any("Xy7-plokijuhYGT" in text[a:b] for a, b in kept))
        self.assertFalse(any(H40[:12] in text[a:b] for a, b in kept))

    def test_unparsable_commands_release_nothing(self):
        for c in (None, "", "git log 'unclosed", "git log > f", "git rev-parse HEAD & env"):
            self.assertEqual(command_prints(c), set(), c)

    def test_proxy_sends_each_command_and_does_not_mix_cached_answers(self):
        def body(cmd):
            return json.dumps({"messages": [
                {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "shell", "input": {"command": cmd}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": H40}]}]}).encode()
        r, seen = Redactor("http://x"), []

        def guard(texts, cmds):
            seen.append(cmds)
            return [drop_hashes(t, [(0, len(t))], c) for t, c in zip(texts, cmds)]
        with mock.patch.object(r, "_guard", side_effect=guard):
            self.assertIn(H40.encode(), r.body(body("git rev-parse HEAD"))[0])
            self.assertNotIn(H40.encode(), r.body(body("cat token.txt"))[0])
        self.assertEqual(seen, [["git rev-parse HEAD"], ["cat token.txt"]])


class StderrMerge(unittest.TestCase):
    def test_merged_stderr_is_still_a_hash_command(self):
        self.assertEqual(command_prints("git rev-parse release-2.4 2>&1"), {"commit"})
        self.assertEqual(command_prints("git show-ref --verify refs/heads/x 2>&1; git log -1 --format=%H x 2>&1"), {"commit"})
        self.assertEqual(command_prints("shasum -a 256 a.txt 2>&1 | head -1"), {"sum"})
        for c in ("git rev-parse HEAD 2>&1 >out", "git rev-parse HEAD 2>err", "git rev-parse HEAD x2>&1", "cat f 2>&1"):
            self.assertEqual(command_prints(c), set(), c)


class UnexplainedHex(unittest.TestCase):
    V = "0952e2c6396e16db51fb33aa2b79cb38887432e2"

    def found(self, text, command=None):
        return [text[a:b] for a, b in drop_hashes(text, unexplained_hex(text), command)]

    def test_unnamed_values_in_any_format(self):
        for t in ("{}", "1:{}", "a/b:1:{}", "2026-12-09T02:14:07Z {}", "Output:\n{}\n", "peer_id={}", "| x | {} |"):
            self.assertEqual(self.found(t.format(self.V)), [self.V], t)

    def test_lines_that_name_a_hash(self):
        for t in ('"commit": "{}"', "sha256 {}", "ETag: {}", "md5={}", "parent {}"):
            self.assertEqual(self.found(t.format(self.V)), [], t)
        self.assertEqual(self.found(f"commit abc\n{self.V}\n"), [self.V])  # only its own line counts

    def test_known_hash_output(self):
        self.assertEqual(self.found(self.V + "\n", "git rev-parse HEAD"), [])
        self.assertEqual(self.found(f'uses: "actions/setup-python@{self.V}"'), [])
        self.assertEqual(self.found(f".git/objects/3e/{self.V[2:]}\n"), [])
        self.assertEqual(self.found(f"see https://gist.github.com/someone/{self.V[:32]} for"), [])
        self.assertEqual(self.found(f"// https://r8.googlesource.com/r8/+/{self.V}"), [])
        self.assertEqual(self.found(f"  chokidar@3.6.0: {self.V}{self.V[:24]}\n"), [])
        self.assertEqual(self.found(f"  chokidar: {self.V}{self.V[:24]}\n"), [self.V + self.V[:24]])  # no version, no release

    def test_not_random(self):
        for t in ("0" * 40, "1234567890" * 4, "abcdef" * 6, "a" * 31 + "1", "x" + self.V):
            self.assertEqual(self.found(t), [], t)


if __name__ == "__main__":
    unittest.main()
