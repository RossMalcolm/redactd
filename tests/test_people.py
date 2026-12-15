import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("REDACTD_HOME", tempfile.mkdtemp())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from redactd import pii  # noqa: E402
from redactd.guard.people import load_people, plausible, spans  # noqa: E402
from redactd.proxy.redact import Redactor  # noqa: E402

LABELS = ["O", "name", "address", "dob"]
ROWS = "\n".join(f"{i},{n},{a}" for i, (n, a) in enumerate([("Ada Pell", "12 Larkspur Lane"), ("Bo Reyes", "88 Kestrel Rd"), ("Cy Okoro", "4410 Foundry Ave"),
                                                             ("Di Marsh", "7 Quarry Close"), ("Ed Novak", "901 Heron Blvd")]))


def stand_in(text):
    """A model that marks the made-up names and streets above, wherever they are."""
    out = []
    for line in ROWS.splitlines():
        _, name, street = line.split(",")
        out += [(i, i + len(v), k) for v, k in ((name, "name"), (street, "address")) if (i := text.find(v)) >= 0]
    return out


def marks(text, *ranges):
    m = [0] * len(text)
    for a, b, k in ranges:
        m[a:b] = [k] * (b - a)
    return m


class Shapes(unittest.TestCase):
    def test_runs_become_spans_and_bridge_one_character(self):
        text = "by Ada Pell, at 12 Main St"
        self.assertEqual(spans(text, marks(text, (3, 6, 1), (7, 11, 1), (16, 26, 2)), LABELS), [(3, 11, "name"), (16, 26, "address")])

    def test_pieces_of_words_and_wrong_shapes_are_dropped(self):
        for text, a, b, kind in [("namusyaka", 3, 9, "name"), ("Jekyll", 0, 2, "name"), ("id 4410", 3, 7, "name"), ("Lorem ipsum dolor", 0, 17, "address"),
                                 ("released August", 9, 15, "dob"), ("in 2015", 3, 7, "dob"), ("v12", 0, 3, "address")]:
            self.assertFalse(plausible(text, a, b, kind), (text[a:b], kind))
        for text, a, b, kind in [("by Ada Pell.", 3, 11, "name"), ("at 12 Main St, Leeds", 3, 20, "address"), ("born 1987-04-12", 5, 15, "dob"), ("17 Oct 2019", 0, 11, "dob")]:
            self.assertTrue(plausible(text, a, b, kind), (text[a:b], kind))

    def test_no_model_folder_means_no_tagger(self):
        self.assertIsNone(load_people(Path(tempfile.mkdtemp())))


class WithTheModel(unittest.TestCase):
    def test_a_rule_wins_where_both_mark(self):
        text = "card 4539 1488 0343 6467"
        hits = pii.find(text, model=lambda t: [(0, len(t), "address")])
        self.assertEqual([k for *_, k in hits], ["card"])

    def test_kinds_turned_off_are_not_asked_of_the_model(self):
        p = pii.Policy(settings={"name": "off", "address": "always"})
        p.model = stand_in
        self.assertEqual({k for *_, k, _ in p.spans(ROWS)}, {"address"})

    def test_a_table_of_people_is_replaced_and_names_can_be_allowed(self):
        r = Redactor(guard=lambda t, c=None: [])
        r.pii = pii.Policy(settings={"restore": False})
        r.pii.model = stand_in
        body = lambda text: json.dumps({"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": text}]}]}).encode()
        sent = lambda raw: json.loads(raw)["messages"][0]["content"][0]["content"]
        one = "Author: Ada Pell, fixed the build"
        allowing = Redactor(guard=lambda t, c=None: [])
        allowing.pii = pii.Policy(settings={"restore": False, "name": "off"})
        allowing.pii.model = stand_in
        self.assertEqual(sent(allowing.body(body(one))[0]), one)
        out = sent(r.body(body(ROWS))[0])
        self.assertEqual(out.splitlines()[0], "0,[NAME_1],[ADDRESS_1]")
        self.assertEqual(out.splitlines()[4], "4,[NAME_5],[ADDRESS_5]")
        self.assertEqual(r.labels.values["[NAME_3]"], "Cy Okoro")


if __name__ == "__main__":
    unittest.main()
