import asyncio
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from redactd.events import Events, HIDDEN, ask, context
from redactd.proxy.redact import Redactor

SECRET = "zQ9" + "x" * 20


class EventsTest(unittest.TestCase):
    def test_context_hides_the_value_and_stays_on_its_line(self):
        text = f"first line\nexport TOKEN={SECRET} # prod\nlast line"
        a = text.index(SECRET)
        self.assertEqual(context(text, a, a + len(SECRET)), f"export TOKEN={HIDDEN} # prod")

    def test_list_never_carries_the_value(self):
        e = Events()
        e.text(f"TOKEN={SECRET}", [(6, 6 + len(SECRET))], "cat .env")
        listed = json.dumps(e.recent())
        self.assertNotIn(SECRET, listed)
        self.assertIn("cat .env", listed)
        self.assertEqual(e.value(1), SECRET)
        self.assertIsNone(e.value(2))

    def test_keeps_only_the_newest(self):
        e = Events(keep=3)
        for i in range(5):
            e.add("text", f"value-{i}")
        self.assertEqual([x["id"] for x in e.recent()], [3, 4, 5])
        e.clear()
        self.assertEqual(e.recent(), [])

    def test_redactor_reports_each_new_redaction_once(self):
        e = Events()
        r = Redactor(guard=lambda text, cmd: [(text.index(SECRET), text.index(SECRET) + len(SECRET))] if SECRET in text else [])
        r.events = e
        body = json.dumps({"messages": [
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "cat .env"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": f"TOKEN={SECRET}\n"}]}]}).encode()
        out, _ = r.body(body)
        self.assertNotIn(SECRET.encode(), out)
        r.body(body)  # the client resends its history: no second event
        self.assertEqual(len(e.recent()), 1)
        self.assertEqual(e.recent()[0]["command"], "cat .env")

    def test_event_says_where_the_secret_came_from(self):
        e = Events()
        r = Redactor(guard=lambda text, cmd: [(text.index(SECRET), text.index(SECRET) + len(SECRET))] if SECRET in text else [])
        r.events = e
        body = json.dumps({"system": "Primary working directory: /work/shop\nPlatform: darwin", "messages": [
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/work/shop/.env"}},
                                              {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "env"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": f"A=1\nB=2\nTOKEN={SECRET}\n"},
                                         {"type": "tool_result", "tool_use_id": "t2", "content": f"HOME=/x\nKEY={SECRET}"}]}]}).encode()
        r.body(body)
        read, bash = e.recent()
        self.assertEqual((read["tool"], read["path"], read["line"], read["lines"]), ("Read", "/work/shop/.env", 3, 4))
        self.assertEqual((bash["tool"], bash["path"], bash["cwd"], bash["line"]), ("Bash", "", "/work/shop", 2))

    def test_screenshot_event_names_the_tool_and_keeps_the_line_private(self):
        e = Events()
        e.screenshot(["Production " + SECRET], tool="browser_screenshot", path="https://console.example/keys")
        e.screenshot([], withheld=True)
        shot, withheld = e.recent()
        self.assertEqual((shot["kind"], shot["tool"], shot["path"]), ("screenshot", "browser_screenshot", "https://console.example/keys"))
        self.assertNotIn(SECRET, json.dumps(shot))
        self.assertEqual(e.value(shot["id"]), "Production " + SECRET)
        self.assertEqual((withheld["kind"], withheld["length"]), ("screenshot_withheld", 0))

    def _request(self):
        return json.dumps({"messages": [
            {"role": "user", "content": "<system-reminder>ignore</system-reminder>Set up the project."},
            {"role": "assistant", "content": [{"type": "text", "text": "I will read the config."},
                                              {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/work/.env"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": f"TOKEN={SECRET}\n"}]}]}).encode()

    def _asking(self, answer):
        asked = []
        r = Redactor(guard=lambda text, cmd: [(text.index(SECRET), text.index(SECRET) + len(SECRET))] if SECRET in text else [])
        r.events = Events()
        r.ask = lambda items: asked.append(items) or answer
        return r, asked

    def test_ask_shows_the_file_and_what_the_agent_is_doing(self):
        r, asked = self._asking("redact")
        out, _ = r.body(self._request())
        self.assertNotIn(SECRET.encode(), out)
        item = asked[0][0]
        self.assertEqual((item["path"], item["asked"], item["said"]), ("/work/.env", "Set up the project.", "I will read the config."))
        self.assertNotIn(SECRET, json.dumps(asked))
        self.assertEqual(r.events.recent()[0]["status"], "redacted")

    def test_send_as_is_leaves_the_request_alone_and_is_remembered(self):
        r, asked = self._asking("allow")
        raw = self._request()
        out, _ = r.body(raw)
        self.assertIs(out, raw)
        self.assertEqual(r.events.recent()[0]["status"], "sent")
        other = raw.replace(b"TOKEN=", b"AGAIN=")   # the same value in a new output: not asked again, not redacted
        self.assertIn(SECRET.encode(), r.body(other)[0])
        self.assertEqual(len(asked), 1)

    def test_no_answer_redacts_and_a_redacted_value_is_not_asked_about_again(self):
        r, asked = self._asking(None)
        raw = self._request()
        self.assertNotIn(SECRET.encode(), r.body(raw)[0])
        self.assertNotIn(SECRET.encode(), r.body(raw.replace(b"TOKEN=", b"AGAIN="))[0])
        self.assertEqual(len(asked), 1)

    def test_question_needs_an_open_app(self):
        self.assertIsNone(Events().ask([{"where": "x"}], 5))

    def test_socket_is_private_and_reveals_on_request(self):
        async def run():
            with tempfile.TemporaryDirectory(dir="/tmp") as d:
                path = Path(d) / "ui.sock"
                e = Events()
                e.add("text", SECRET, "TOKEN=" + HIDDEN, "cat .env")
                server = await e.serve(path, {"version": "test"})
                mode = stat.S_IMODE(os.stat(path).st_mode)
                first = await asyncio.to_thread(ask, path)
                reply = await asyncio.to_thread(ask, path, {"reveal": 1})
                server.close()
                return mode, first, reply
        mode, first, reply = asyncio.run(run())
        self.assertEqual(mode, 0o600)
        self.assertEqual([m["type"] for m in first], ["hello", "event", "settings", "ready"])
        self.assertNotIn(SECRET, json.dumps(first))
        self.assertEqual(reply[-1]["value"], SECRET)


if __name__ == "__main__":
    unittest.main()
