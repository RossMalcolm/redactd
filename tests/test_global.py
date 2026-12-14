import importlib
import json
import os
import plistlib
import tempfile
import unittest
from pathlib import Path

ENV = {"HTTPS_PROXY": "http://127.0.0.1:8377", "NODE_EXTRA_CA_CERTS": "/x/ca.pem"}


class GlobalMode(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        self.old = {k: os.environ.get(k) for k in ("REDACTD_HOME", "REDACTD_CLAUDE_SETTINGS", "REDACTD_LAUNCH_AGENTS")}
        os.environ.update(REDACTD_HOME=str(d / "home"), REDACTD_CLAUDE_SETTINGS=str(d / "claude" / "settings.json"),
                          REDACTD_LAUNCH_AGENTS=str(d / "agents"))
        (d / "home").mkdir()
        from redactd import globalmode, paths
        importlib.reload(paths)
        self.g = importlib.reload(globalmode)

    def tearDown(self):
        for k, v in self.old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        from redactd import globalmode, paths
        importlib.reload(paths)
        importlib.reload(globalmode)
        self.dir.cleanup()

    def test_on_then_off_puts_the_settings_back_exactly(self):
        g = self.g
        g.SETTINGS.parent.mkdir()
        original = {"theme": "dark", "env": {"HTTPS_PROXY": "http://corp:3128", "MINE": "1"}}
        g.SETTINGS.write_text(json.dumps(original))
        g.enable(ENV, ["python", "-m", "redactd.daemon"], launchd=False)
        now = json.loads(g.SETTINGS.read_text())
        self.assertEqual(now["env"], {**original["env"], **ENV})
        self.assertEqual(now["theme"], "dark")
        self.assertTrue(g.is_on() and g.PLIST.exists() and g.BACKUP.exists())
        self.assertEqual(g.problems(), [])
        job = plistlib.loads(g.PLIST.read_bytes())
        self.assertTrue(job["RunAtLoad"] and job["KeepAlive"])
        g.disable(launchd=False)
        self.assertEqual(json.loads(g.SETTINGS.read_text()), original)
        self.assertFalse(g.is_on() or g.PLIST.exists())

    def test_works_with_no_settings_file_and_leaves_none_of_its_keys(self):
        g = self.g
        g.enable(ENV, ["x"], launchd=False)
        self.assertEqual(json.loads(g.SETTINGS.read_text()), {"env": ENV})
        g.disable(launchd=False)
        self.assertEqual(json.loads(g.SETTINGS.read_text()), {})

    def test_off_leaves_a_value_the_user_changed_since(self):
        g = self.g
        g.enable(ENV, ["x"], launchd=False)
        data = json.loads(g.SETTINGS.read_text())
        data["env"]["HTTPS_PROXY"] = "http://other:1"
        g.SETTINGS.write_text(json.dumps(data))
        self.assertTrue(g.problems())
        g.disable(launchd=False)
        self.assertEqual(json.loads(g.SETTINGS.read_text()), {"env": {"HTTPS_PROXY": "http://other:1"}})

    def test_broken_settings_file_is_refused_untouched(self):
        g = self.g
        g.SETTINGS.parent.mkdir()
        g.SETTINGS.write_text("{not json")
        with self.assertRaises(SystemExit):
            g.enable(ENV, ["x"], launchd=False)
        self.assertEqual(g.SETTINGS.read_text(), "{not json")
        self.assertFalse(g.is_on())


if __name__ == "__main__":
    unittest.main()
