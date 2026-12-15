"""Each kind, secrets included, has its own setting: redact all, ask, or allow all."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from redactd import pii
from redactd.events import Events, ask
from redactd.proxy.redact import Redactor

KEY = "sk-live-9f8e7d6c5b4a39281716"
PHONE = "(415) 867-5309"


def find_key(text, command=None):
    i = text.find(KEY)
    return [] if i < 0 else [(i, i + len(KEY))]


def body(output):
    return json.dumps({"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": output}]}]}).encode()


def sent(raw):
    return json.loads(raw)["messages"][0]["content"][0]["content"]


def redactor(answer=None, **settings):
    r = Redactor(guard=find_key)
    r.pii = pii.Policy(settings={"restore": False, **settings})
    asked = []
    r.ask = lambda items: asked.append(items) or answer
    return r, asked


class Controls(unittest.TestCase):
    def test_secret_redact_all_does_not_ask_and_ignores_send_as_is(self):
        r, asked = redactor("allow", secret="always")
        self.assertEqual(sent(r.body(body(f"TOKEN={KEY} ok"))[0]), "TOKEN=[REDACTED] ok")
        self.assertEqual(asked, [])

    def test_secret_ask_is_the_default(self):
        r, asked = redactor("allow")
        raw = body(f"TOKEN={KEY} ok")
        self.assertIs(r.body(raw)[0], raw)
        self.assertEqual(len(asked), 1)

    def test_secret_allow_all_sends_it_and_still_replaces_personal_data(self):
        r, asked = redactor(None, secret="off", phone="always")
        self.assertEqual(sent(r.body(body(f"TOKEN={KEY} call {PHONE}"))[0]), f"TOKEN={KEY} call [PHONE_1]")
        self.assertEqual(asked, [])

    def test_one_kind_can_be_asked_about_while_another_is_allowed(self):
        r, asked = redactor(None, phone="ask", email="off")
        out = sent(r.body(body(f"call {PHONE} or write ada@northwind-mail.io"))[0])
        self.assertEqual(out, "call [PHONE_1] or write ada@northwind-mail.io")
        self.assertEqual([i["what"] for i in asked[0]], ["phone number"])

    def test_the_question_carries_personal_values_but_never_a_secret(self):
        r, asked = redactor(None, phone="ask")
        r.body(body(f"TOKEN={KEY} call {PHONE}"))
        by = {i["what"]: i for i in asked[0]}
        self.assertEqual(by["phone number"]["value"], PHONE)
        self.assertNotIn("value", by["secret"])
        self.assertNotIn(KEY, json.dumps(by["secret"]))

    def test_set_checks_the_kind_and_the_setting_and_saves(self):
        with tempfile.TemporaryDirectory() as d:
            p = pii.Policy(Path(d) / "pii.json")
            self.assertTrue(p.set("phone", "always"))
            self.assertTrue(p.set("secret", "off"))
            self.assertFalse(p.set("secret", "bulk"))      # the old 5-or-more setting is gone
            self.assertFalse(p.set("phone", "sometimes"))
            self.assertFalse(p.set("restore", "off"))
            again = pii.Policy(Path(d) / "pii.json").modes()
            self.assertEqual((again["phone"], again["secret"], again["email"]), ("always", "off", "ask"))

    def test_a_bad_value_in_the_file_reads_as_the_default(self):
        self.assertEqual(pii.Policy(settings={"secret": "bulk", "card": 7}).modes()["secret"], "ask")
        self.assertEqual(pii.Policy(settings={"card": 7}).modes()["card"], "always")

    def test_the_app_can_read_and_change_settings_over_the_socket(self):
        async def run():
            with tempfile.TemporaryDirectory(dir="/tmp") as d:
                e = Events()
                e.policy = pii.Policy(Path(d) / "pii.json")
                server = await e.serve(Path(d) / "ui.sock", {"version": "test"})
                first = await asyncio.to_thread(ask, Path(d) / "ui.sock")
                reply = await asyncio.to_thread(ask, Path(d) / "ui.sock", {"set": "phone", "mode": "always"})
                bad = await asyncio.to_thread(ask, Path(d) / "ui.sock", {"set": "phone", "mode": "nonsense"})
                server.close()
                return first, reply[-1], bad[-1], json.loads((Path(d) / "pii.json").read_text())
        first, reply, bad, saved = asyncio.run(run())
        start = next(m for m in first if m["type"] == "settings")
        self.assertEqual((start["modes"]["secret"], start["modes"]["phone"], start["names"]["phone"]), ("ask", "ask", "phone number"))
        self.assertEqual(reply["modes"]["phone"], "always")
        self.assertEqual(bad["modes"]["phone"], "always")
        self.assertEqual(saved["phone"], "always")


if __name__ == "__main__":
    unittest.main()
