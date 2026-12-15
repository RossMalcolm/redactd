"""A question must not hold up anything but the request it is about, and old output is never asked about."""
import json
import threading
import time
import unittest

from redactd.proxy.redact import Redactor

KEY = "sk-live-9f8e7d6c5b4a39281716"


def find_key(text, command=None):
    i = text.find(KEY)
    return [] if i < 0 else [(i, i + len(KEY))]


def body(*outputs, then=None):
    """One user message per output; `then` adds a plain user message after them."""
    messages = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": o}]} for i, o in enumerate(outputs)]
    return json.dumps({"messages": messages + ([{"role": "user", "content": then}] if then else [])}).encode()


class Waiting(unittest.TestCase):
    def setUp(self):
        self.r = Redactor(guard=find_key)
        self.r.lock = threading.Lock()
        self.asked, self.answer, self.go = [], "redact", threading.Event()

        def ask(items):
            self.asked.append(items)
            self.go.wait(5)
            return self.answer
        self.r.ask = ask

    def run_body(self, raw, out):
        with self.r.lock:
            out.append(self.r.body(raw)[0])

    def checked(self, raw):
        out = []
        self.run_body(raw, out)     # as the daemon does: with the lock held
        return out[0]

    def test_another_request_is_not_held_while_a_question_waits(self):
        first, other = [], []
        t = threading.Thread(target=self.run_body, args=(body(f"TOKEN={KEY}"), first))
        t.start()
        while not self.asked:
            time.sleep(0.01)
        t0 = time.perf_counter()
        self.run_body(body("nothing secret in this other session"), other)
        self.assertLess(time.perf_counter() - t0, 1)
        self.assertEqual(first, [])           # the first request is still waiting for its answer
        self.go.set()
        t.join(5)
        self.assertNotIn(KEY.encode(), first[0])

    def test_the_same_output_in_a_second_request_waits_and_is_not_asked_twice(self):
        self.answer = "allow"
        raw, first, second = body(f"TOKEN={KEY}"), [], []
        a = threading.Thread(target=self.run_body, args=(raw, first))
        a.start()
        while not self.asked:
            time.sleep(0.01)
        b = threading.Thread(target=self.run_body, args=(raw, second))
        b.start()
        time.sleep(0.2)
        self.assertEqual(second, [])
        self.go.set()
        a.join(5), b.join(5)
        self.assertEqual(len(self.asked), 1)
        self.assertIn(KEY.encode(), first[0])
        self.assertIn(KEY.encode(), second[0])

    def test_old_output_is_redacted_without_a_question(self):
        self.go.set()
        self.answer = "allow"
        out = self.checked(body(f"OLD={KEY}", "a later output with nothing in it"))
        self.assertNotIn(KEY.encode(), out)
        self.assertEqual(self.asked, [])
        out = self.checked(body(f"TOKEN={KEY} again", then="and now a new question from the user"))
        self.assertNotIn(KEY.encode(), out)
        self.assertEqual(self.asked, [])

    def test_the_newest_output_is_still_asked_about(self):
        self.go.set()
        self.answer = "allow"
        other = "sk-live-0a1b2c3d4e5f60718293"
        self.r.guard_fn = lambda t, c=None: [(t.index(k), t.index(k) + len(k)) for k in (KEY, other) if k in t]
        out = self.checked(body(f"OLD={other}", f"TOKEN={KEY}")).decode()
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(len(self.asked[0]), 1)
        self.assertIn(KEY, out)
        self.assertNotIn(other, out)

    def test_codex_outputs_at_the_end_of_input_are_the_newest(self):
        self.go.set()
        raw = json.dumps({"input": [{"type": "function_call_output", "call_id": "c0", "output": f"OLD={KEY}"},
                                    {"type": "message", "role": "user", "content": "carry on"},
                                    {"type": "function_call_output", "call_id": "c1", "output": f"NEW={KEY} x"}]}).encode()
        self.checked(raw)
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(len(self.asked[0]), 1)


if __name__ == "__main__":
    unittest.main()
