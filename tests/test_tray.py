"""The Linux tray app's wording and grouping (redactd.ui.model), which follow the Mac app. No display needed."""
import unittest

from redactd.ui.model import Ask, Event, notification


def event(**m):
    return Event.from_message({"id": 1, **m})


class Wording(unittest.TestCase):
    def test_title_prefers_the_command_then_the_file(self):
        self.assertEqual(event(command="cat .env").title, "cat .env")
        self.assertEqual(event(tool="Read", path="/srv/app/.env").title, "Read .env")
        self.assertEqual(event(kind="screenshot", tool="browser").title, "Screenshot · browser")
        self.assertEqual(event().title, "Tool output")

    def test_place_shortens_the_home_folder(self):
        import os
        e = event(path=os.path.expanduser("~/app/.env"), line=3, lines=9)
        self.assertEqual(e.place, "~/app/.env · line 3 of 9")
        self.assertEqual(event(path="notes.txt", cwd="/srv/app", line=1, lines=1).place, "notes.txt · in /srv/app · line 1")

    def test_personal_data_shows_its_placeholder(self):
        e = event(what="email address", placeholder="[EMAIL_1]")
        self.assertTrue(e.personal)
        self.assertEqual(e.swap, "email address → [EMAIL_1]")
        self.assertEqual(event(what="secret").swap, "")

    def test_notifications(self):
        self.assertEqual(notification([event(command="cat .env", length=40)])[0], "redactd hid a secret")
        self.assertEqual(notification([event(what="email address")])[0], "redactd replaced an email address")
        self.assertEqual(notification([event(), event(what="phone number")])[0], "redactd hid 2 values")
        self.assertEqual(notification([event(kind="screenshot_withheld")])[0], "redactd withheld a screenshot")


class Question(unittest.TestCase):
    def ask(self, *items):
        return Ask.from_message({"ask": 7, "deadline": 0, "items": list(items)})

    def test_one_secret(self):
        a = self.ask({"what": "secret", "value": "abc", "command": "cat .env"})
        self.assertEqual(a.question(), "Send this secret to the model?")
        self.assertEqual(a.sources(), ["cat .env"])

    def test_values_are_grouped_by_kind_and_counted_once(self):
        a = self.ask(*[{"what": "email address", "value": f"e{i % 3}"} for i in range(5)],
                     *[{"what": "phone number", "value": "555"}] * 2)
        self.assertEqual(a.question(), "Send 3 email addresses and 1 phone number to the model?")
        groups = dict(a.groups())
        self.assertEqual(groups["email address"], [("e0", 2), ("e1", 2), ("e2", 1)])
        self.assertEqual(groups["phone number"], [("555", 2)])

    def test_a_value_the_guard_did_not_send_is_described(self):
        a = self.ask({"what": "secret", "preview": "sk-p…", "length": 47})
        self.assertEqual(a.groups(), [("secret", [("starts sk-p… · 47 characters", 1)])])


if __name__ == "__main__":
    unittest.main()
