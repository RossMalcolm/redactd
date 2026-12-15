import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("REDACTD_HOME", tempfile.mkdtemp())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from redactd import pii  # noqa: E402
from redactd.events import Events  # noqa: E402
from redactd.proxy.redact import Redactor  # noqa: E402

CARD, CARD2, SSN, IBAN = "4539 1488 0343 6467", "4539148803436467", "536-90-4399", "DE44 5001 0517 5407 3249 31"
KEY = "sk-made-up-secret-0000"


def body(text):
    result = {"type": "tool_result", "tool_use_id": "t1", "content": text}
    return json.dumps({"messages": [{"role": "user", "content": [result]}]}).encode()


def sent(raw):
    return json.loads(raw)["messages"][0]["content"][0]["content"]


def find_key(text, command=None):
    i = text.find(KEY)
    return [] if i < 0 else [(i, i + len(KEY))]


def redactor(settings=None, guard=lambda text, command=None: []):
    r = Redactor(guard=guard)
    r.pii = pii.Policy(settings={"restore": False, **(settings or {})})
    return r


def kinds(text):
    return [(k, text[a:b]) for a, b, k in pii.find(text)]


class Rules(unittest.TestCase):
    def test_finds_each_kind(self):
        for text, want in [(f"card {CARD} ok", ("card", CARD)), (f"n={CARD2}.", ("card", CARD2)), (f"ssn {SSN}", ("id", SSN)),
                           ("sin 130-692-544", ("id", "130-692-544")), (f"pay {IBAN} now", ("iban", IBAN)),
                           ("to jane.doe@corp-mail.io,", ("email", "jane.doe@corp-mail.io")), ("call +44 20 7946 0958 now", ("phone", "+44 20 7946 0958")),
                           ("tel (415) 867-5309", ("phone", "(415) 867-5309")), ("tel 415.867.5309", ("phone", "415.867.5309"))]:
            self.assertEqual(kinds(text), [want], text)

    def test_leaves_test_values_and_lookalikes_alone(self):
        for text in ["card 4242 4242 4242 4242", "id 1234567890123456", "4539148803436468", "ssn 123-45-6789", "ssn 900-12-3456",
                     "git@github.com:a/b.git", "me@example.com", "icon@2x.png", "pkg@1.2.3", "scp bob@host.io:/tmp/x", "https://bob@host.io/x",
                     "+1234567 lines changed", "call 415-555-0199", "0.4539148803436467", "2024-01-15 10:22:33", "range 100-200-300",
                     "4539-1488-0343-6467-aaaa", "GB82 WEST 1234 5698 7654 32", "DE44 5001 0517 5407 3249 32", "12345+someone@users.noreply.github.com"]:
            self.assertEqual(kinds(text), [], text)

    def test_one_spelling_per_value(self):
        labels = pii.Labels()
        self.assertEqual(labels("card", CARD), labels("card", CARD2))
        self.assertEqual(labels("email", "A@b.io"), "[EMAIL_1]")
        self.assertEqual(labels("email", "a@B.io"), "[EMAIL_1]")
        self.assertEqual(labels("email", "c@b.io"), "[EMAIL_2]")


class Settings(unittest.TestCase):
    def test_each_value_carries_its_kinds_setting(self):
        self.assertEqual([m for *_, m in pii.Policy().spans("a@x.io b@x.io")], ["ask", "ask"])
        self.assertEqual([m for *_, m in pii.Policy(settings={"email": "always"}).spans("a@x.io")], ["always"])
        # a settings file from before the 5-or-more setting was removed: "bulk" reads as the default
        self.assertEqual([m for *_, m in pii.Policy(settings={"email": "bulk", "bulk": 5}).spans("a@x.io")], ["ask"])

    def test_off_allow_and_own_address(self):
        self.assertEqual(pii.Policy(settings={"card": "off"}).spans(CARD), [])
        self.assertEqual(pii.Policy(settings={"allow": [CARD2]}).spans(CARD), [])
        self.assertEqual(pii.Policy(settings={"email": "always"}, own=["Me@Corp.io"]).spans("me@corp.io"), [])

    def test_file_is_read_again_when_it_changes(self):
        path = Path(tempfile.mkdtemp()) / "pii.json"
        p = pii.Policy(path)
        self.assertEqual(len(p.spans(CARD)), 1)
        p.settings["card"] = "off"
        p.save()
        self.assertEqual(pii.Policy(path).spans(CARD), [])
        self.assertEqual(p.spans(CARD), [])
        path.write_text("not json")
        os.utime(path, ns=(1, 1))
        self.assertEqual(len(p.spans(CARD)), 1)     # an unreadable file means the defaults, not nothing


class InRequests(unittest.TestCase):
    def test_card_becomes_a_placeholder_and_stays_the_same(self):
        r = redactor()
        new, stats = r.body(body(f"paid with {CARD} today"))
        self.assertEqual(sent(new), "paid with [CARD_1] today")
        self.assertEqual((stats["redacted"], stats["pii"], stats["status"]), (1, 1, "ok"))
        self.assertEqual(sent(r.body(body(f"again {CARD2} and {SSN}"))[0]), "again [CARD_1] and [ID_1]")

    def test_without_a_policy_nothing_personal_is_touched(self):
        new, _ = Redactor(guard=lambda t, c=None: []).body(body(f"paid with {CARD} today"))
        self.assertIn(CARD, new.decode())

    def test_secret_and_personal_data_in_one_output(self):
        new, stats = redactor(guard=find_key).body(body(f"key={KEY} card={CARD}"))
        self.assertEqual(sent(new), "key=[REDACTED] card=[CARD_1]")
        self.assertEqual(stats["pii"], 1)

    def test_one_email_is_replaced_and_so_is_a_list(self):
        r = redactor()
        self.assertEqual(sent(r.body(body("author: jane@corp-mail.io"))[0]), "author: [EMAIL_1]")
        self.assertEqual(sent(redactor(settings={"email": "off"}).body(body("author: jane@corp-mail.io"))[0]), "author: jane@corp-mail.io")
        r = redactor()
        rows = "\n".join(f"user{i}@corp-mail.io,row {i}" for i in range(6))
        out = sent(r.body(body(rows))[0])
        self.assertNotIn("@", out)
        self.assertIn("[EMAIL_6],row 5", out)
        # once replaced, the same address is replaced wherever it shows up next, even alone
        self.assertEqual(sent(r.body(body("mail to user3@corp-mail.io please"))[0]), "mail to [EMAIL_4] please")

    def test_send_as_is_covers_what_was_asked_but_not_always_kinds(self):
        r = redactor(guard=find_key)
        asked = []
        r.ask = lambda items: asked.append(items) or "allow"
        rows = " ".join(f"u{i}@corp-mail.io" for i in range(5))
        out = sent(r.body(body(f"{rows} key={KEY} card={CARD}"))[0])
        self.assertEqual(out, f"{rows} key={KEY} card=[CARD_1]")
        self.assertEqual(sorted({i["what"] for i in asked[0]}), ["email address", "secret"])
        self.assertEqual(len(asked[0]), 6)
        r.body(body(f"{rows} and again"))
        self.assertEqual(len(asked), 1)     # allowed values are not asked about twice

    def test_a_note_tells_the_model_it_can_use_placeholders(self):
        from redactd.proxy.redact import NOTE
        out = sent(redactor(settings={"restore": True}).body(body(f"card {CARD} here"))[0])
        self.assertEqual(out, "card [CARD_1] here" + NOTE)
        plain = "nothing personal in this output"
        self.assertEqual(sent(redactor(settings={"restore": True}).body(body(plain))[0]), plain)

    def test_always_kinds_are_not_asked_about(self):
        r = redactor()
        r.ask = lambda items: self.fail("asked")
        self.assertEqual(sent(r.body(body(f"card {CARD} here"))[0]), "card [CARD_1] here")

    def test_events_say_what_it_was(self):
        r = redactor()
        r.events = Events()
        r.body(body(f"card {CARD} here"))
        e = r.events.recent()[0]
        self.assertEqual((e["what"], e["placeholder"], e["status"]), ("card number", "[CARD_1]", "redacted"))
        self.assertEqual(r.events.value(e["id"]), CARD)

    def test_a_long_list_is_counted_not_listed(self):
        r = redactor(settings={"email": "always"})
        r.events = Events()
        r.body(body("\n".join(f"user{i}@corp-mail.io" for i in range(50))))
        rows = r.events.recent()
        self.assertEqual(len(rows), 21)
        self.assertEqual(rows[-1]["where"], "and 30 more in the same output")


if __name__ == "__main__":
    unittest.main()
