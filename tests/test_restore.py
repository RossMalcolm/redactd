import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("REDACTD_HOME", tempfile.mkdtemp())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from redactd import pii  # noqa: E402
from redactd.proxy.redact import Redactor  # noqa: E402
from redactd.proxy.restore import Events, Restorer, Stream  # noqa: E402

VALUES = {"[EMAIL_1]": "ada@corp-mail.io", "[CARD_2]": "4539 1488 0343 6467", "[NAME_1]": 'Ada "The" Pell'}


def sse(events):
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


def parse(raw):
    return [json.loads(l[5:]) for l in raw.decode().splitlines() if l.startswith("data:")]


def claude(pieces, kind="text_delta", field="text", index=0):
    return ([{"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}}]
            + [{"type": "content_block_delta", "index": index, "delta": {"type": kind, field: p}} for p in pieces]
            + [{"type": "content_block_stop", "index": index}])


def joined(events, field="text"):
    return "".join(e["delta"][field] for e in events if e["type"] == "content_block_delta")


class Replies(unittest.TestCase):
    def test_swaps_known_placeholders_only(self):
        r = Restorer(VALUES.get)
        self.assertEqual(r.swap("mail [EMAIL_1] and [EMAIL_9], list [0] [REDACTED]"), "mail ada@corp-mail.io and [EMAIL_9], list [0] [REDACTED]")
        self.assertEqual(r.count, 1)

    def test_json_source_gets_json_escapes(self):
        out = Restorer(VALUES.get).swap('{"to": "[NAME_1]"}', encoded=True)
        self.assertEqual(json.loads(out), {"to": 'Ada "The" Pell'})

    def test_a_placeholder_split_over_events(self):
        for pieces in (["mail ", "[EMA", "IL_1] now"], ["mail [", "EMAIL", "_", "1", "] now"], ["mail [EMAIL_1", "] now"], ["mail [EMAIL_1] now"]):
            out = parse(Stream(Restorer(VALUES.get))(sse(claude(pieces))))
            self.assertEqual(joined(out), "mail ada@corp-mail.io now", pieces)

    def test_a_held_tail_is_sent_when_the_block_ends(self):
        out = parse(Stream(Restorer(VALUES.get))(sse(claude(["see items [", "AB"]))))
        self.assertEqual(joined(out), "see items [AB")
        self.assertEqual(out[-1]["type"], "content_block_stop")

    def test_tool_call_arguments(self):
        pieces = ['{"command": "mail -s hi [EMA', 'IL_1]", "who": "[NAME', '_1]"}']
        out = parse(Stream(Restorer(VALUES.get))(sse(claude(pieces, "input_json_delta", "partial_json"))))
        self.assertEqual(json.loads(joined(out, "partial_json")), {"command": "mail -s hi ada@corp-mail.io", "who": 'Ada "The" Pell'})

    def test_bytes_split_anywhere_and_blocks_kept_apart(self):
        raw = sse(claude(["a [EMAIL", "_1]"], index=0) + claude(["b [CARD", "_2] c"], index=1))
        for size in (1, 7, 50, 4096):
            s = Stream(Restorer(VALUES.get))
            out = b"".join(s(raw[i:i + size]) for i in range(0, len(raw), size)) + s(b"")
            events = parse(out)
            self.assertEqual(joined([e for e in events if e.get("index") == 0]), "a ada@corp-mail.io")
            self.assertEqual(joined([e for e in events if e.get("index") == 1]), "b 4539 1488 0343 6467 c")

    def test_untouched_events_keep_their_bytes_and_reasoning_is_left_alone(self):
        raw = (b"event: ping\ndata: {\"type\": \"ping\"}\n\n: comment\n\n"
               + sse([{"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "use [EMAIL_1]"}}]))
        s = Stream(Restorer(VALUES.get))
        self.assertEqual(s(raw) + s(b""), raw)

    def test_openai_events(self):
        ev = Events(Restorer(VALUES.get))
        a = ev.event({"type": "response.function_call_arguments.delta", "item_id": "i1", "delta": '{"cmd":"echo [EMA'})
        b = ev.event({"type": "response.function_call_arguments.delta", "item_id": "i1", "delta": 'IL_1]"}'})
        self.assertEqual(json.loads(a[0]["delta"] + b[0]["delta"]), {"cmd": "echo ada@corp-mail.io"})
        done = ev.event({"type": "response.output_item.done", "item": {"type": "function_call", "arguments": '{"cmd":"echo [EMAIL_1]"}'}})
        self.assertEqual(json.loads(done[0]["item"]["arguments"]), {"cmd": "echo ada@corp-mail.io"})
        kept = ev.event({"type": "response.output_item.done", "item": {"type": "reasoning", "summary": [{"text": "[EMAIL_1]"}]}})
        self.assertEqual(kept[0]["item"]["summary"][0]["text"], "[EMAIL_1]")

    def test_a_whole_json_reply(self):
        reply = {"content": [{"type": "thinking", "thinking": "[EMAIL_1]", "signature": "x"}, {"type": "text", "text": "to [EMAIL_1]"},
                             {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "mail [EMAIL_1]"}}]}
        out = json.loads(Restorer(VALUES.get).reply(json.dumps(reply).encode()))["content"]
        self.assertEqual((out[0]["thinking"], out[1]["text"], out[2]["input"]["command"]), ("[EMAIL_1]", "to ada@corp-mail.io", "mail ada@corp-mail.io"))
        same = json.dumps({"content": [{"type": "text", "text": "nothing here"}]}).encode()
        self.assertIs(Restorer(VALUES.get).reply(same), same)


class RoundTrip(unittest.TestCase):
    def setUp(self):
        self.r = Redactor(guard=lambda text, command=None: [])
        self.r.pii = pii.Policy(settings={"email": "always"})
        result = {"type": "tool_result", "tool_use_id": "t1", "content": "owner: ada@corp-mail.io, card 4539 1488 0343 6467"}
        self.first = {"messages": [{"role": "user", "content": [result]}]}
        self.sent = json.loads(self.r.body(json.dumps(self.first).encode())[0])

    def test_the_provider_never_gets_the_value_back(self):
        self.assertTrue(self.sent["messages"][0]["content"][0]["content"].startswith("owner: [EMAIL_1], card [CARD_1]\n\n[redactd:"))
        restorer = self.r.restorer()
        call = restorer.whole({"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "notify [EMAIL_1]"}})
        self.assertEqual(call["input"]["command"], "notify ada@corp-mail.io")        # what the agent runs
        text = {"type": "text", "text": restorer.swap("I told [EMAIL_1].")}
        nxt = {"messages": self.first["messages"] + [{"role": "assistant", "content": [text, call]},
                                                     {"role": "user", "content": "thanks, and say hi to ada@corp-mail.io"}]}
        out = json.loads(self.r.body(json.dumps(nxt).encode())[0])["messages"]
        self.assertEqual(out[1]["content"][0]["text"], "I told [EMAIL_1].")
        self.assertEqual(out[1]["content"][1]["input"]["command"], "notify [EMAIL_1]")
        self.assertIn("ada@corp-mail.io", out[2]["content"])                          # what you type yourself is yours

    def test_openai_history(self):
        restorer = self.r.restorer()
        args = restorer.swap('{"cmd":"notify [EMAIL_1]"}', encoded=True)
        body = {"input": [{"type": "function_call", "call_id": "c1", "name": "shell", "arguments": args},
                          {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": restorer.swap("told [EMAIL_1]")}]}]}
        out = json.loads(self.r.body(json.dumps(body).encode())[0])["input"]
        self.assertEqual((out[0]["arguments"], out[1]["content"][0]["text"]), ('{"cmd":"notify [EMAIL_1]"}', "told [EMAIL_1]"))

    def test_restore_can_be_turned_off(self):
        self.r.pii.settings["restore"] = False
        self.assertIsNone(self.r.restorer())
        self.assertIsNone(Redactor(guard=lambda t, c=None: []).restorer())


if __name__ == "__main__":
    unittest.main()
