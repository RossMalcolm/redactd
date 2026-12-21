import importlib
import json
import os
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ENV = {"HTTPS_PROXY": "http://127.0.0.1:8377", "NODE_EXTRA_CA_CERTS": "/x/ca.pem"}


class GlobalMode(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        self.old = {k: os.environ.get(k) for k in ("REDACTD_HOME", "REDACTD_CLAUDE_SETTINGS", "REDACTD_LAUNCH_AGENTS",
                                                  "REDACTD_SYSTEMD_UNITS", "REDACTD_AUTOSTART")}
        os.environ.update(REDACTD_HOME=str(d / "home"), REDACTD_CLAUDE_SETTINGS=str(d / "claude" / "settings.json"),
                          REDACTD_LAUNCH_AGENTS=str(d / "agents"), REDACTD_SYSTEMD_UNITS=str(d / "units"),
                          REDACTD_AUTOSTART=str(d / "autostart"))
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

    def on(self, mac: bool):
        """Act as macOS or as Linux, whichever this test runs on."""
        return mock.patch.multiple("redactd.system", MAC=mac, LINUX=not mac)

    def round_trip(self, mac: bool):
        g = self.g
        g.SETTINGS.parent.mkdir()
        original = {"theme": "dark", "env": {"HTTPS_PROXY": "http://corp:3128", "MINE": "1"}}
        g.SETTINGS.write_text(json.dumps(original))
        with self.on(mac):
            g.enable(ENV, ["python", "-m", "redactd.daemon"], service=False)
            now = json.loads(g.SETTINGS.read_text())
            self.assertEqual(now["env"], {**original["env"], **ENV})
            self.assertEqual(now["theme"], "dark")
            self.assertEqual(g.service_file(), g.PLIST if mac else g.UNIT)
            self.assertTrue(g.is_on() and g.service_file().exists() and g.BACKUP.exists())
            self.assertEqual(g.problems(), [])
            item = g.service_file().read_bytes()
            g.disable(service=False)
            self.assertEqual(json.loads(g.SETTINGS.read_text()), original)
            self.assertFalse(g.is_on() or g.PLIST.exists() or g.UNIT.exists())
        return item

    def test_on_then_off_puts_the_settings_back_exactly_on_macos(self):
        job = plistlib.loads(self.round_trip(mac=True))
        self.assertTrue(job["RunAtLoad"] and job["KeepAlive"])

    def test_on_then_off_puts_the_settings_back_exactly_on_linux(self):
        unit = self.round_trip(mac=False).decode()
        self.assertIn('ExecStart="python" "-m" "redactd.daemon"', unit)
        self.assertIn("Restart=always", unit)
        self.assertIn("WantedBy=default.target", unit)
        self.assertIn(f'Environment="REDACTD_HOME={self.dir.name}/home"', unit)   # the service finds the same files

    def test_linux_opens_the_tray_app_at_login_while_global_mode_is_on(self):
        g = self.g
        with self.on(False), mock.patch("redactd.system.MENU_BAR_APP", True):
            g.enable(ENV, ["x"], service=False)
            entry = g.AUTOSTART.read_text()
            self.assertIn("redactd.ui.tray", entry)
            self.assertIn(f'"REDACTD_HOME={self.dir.name}/home"', entry)
            g.disable(service=False)
        self.assertFalse(g.AUTOSTART.exists())

    def test_no_autostart_entry_without_the_tray_app(self):
        g = self.g
        with self.on(False), mock.patch("redactd.system.MENU_BAR_APP", False):
            g.enable(ENV, ["x"], service=False)
            self.assertFalse(g.AUTOSTART.exists())
            g.disable(service=False)

    def test_systemd_unit_escapes_what_systemd_would_expand(self):
        line = self.g.unit(["/opt/my env/python", 'say "hi"', "100%", "$HOME", "back\\slash"]).splitlines()
        execstart = next(x for x in line if x.startswith("ExecStart="))
        self.assertEqual(execstart, 'ExecStart="/opt/my env/python" "say \\"hi\\"" "100%%" "$$HOME" "back\\\\slash"')

    def test_linux_starts_and_stops_a_systemd_user_service(self):
        g, calls = self.g, []
        ok = lambda *c: calls.append(c) or subprocess.CompletedProcess(c, 0, "", "")
        with self.on(False), mock.patch.object(g, "_run", ok):
            g.enable(ENV, ["x"])
            self.assertIn(("systemctl", "--user", "enable", "--now", g.UNIT.name), calls)
            calls.clear()
            g.disable()
            self.assertEqual(calls[0], ("systemctl", "--user", "disable", "--now", g.UNIT.name))
            self.assertIn(("systemctl", "--user", "daemon-reload"), calls)
        self.assertFalse(g.UNIT.exists() or g.is_on())

    def test_a_service_that_will_not_start_changes_nothing(self):
        g = self.g
        g.SETTINGS.parent.mkdir()
        g.SETTINGS.write_text('{"theme": "dark"}')
        fail = lambda *c: subprocess.CompletedProcess(c, 1 if "enable" in c else 0, "", "Failed to connect to bus")
        with self.on(False), mock.patch.object(g, "_run", fail):
            with self.assertRaises(SystemExit) as e:
                g.enable(ENV, ["x"])
        self.assertIn("Failed to connect to bus", str(e.exception))
        self.assertEqual(json.loads(g.SETTINGS.read_text()), {"theme": "dark"})
        self.assertFalse(g.UNIT.exists() or g.is_on())

    def test_works_with_no_settings_file_and_leaves_none_of_its_keys(self):
        g = self.g
        g.enable(ENV, ["x"], service=False)
        self.assertEqual(json.loads(g.SETTINGS.read_text()), {"env": ENV})
        g.disable(service=False)
        self.assertEqual(json.loads(g.SETTINGS.read_text()), {})

    def test_off_leaves_a_value_the_user_changed_since(self):
        g = self.g
        g.enable(ENV, ["x"], service=False)
        data = json.loads(g.SETTINGS.read_text())
        data["env"]["HTTPS_PROXY"] = "http://other:1"
        g.SETTINGS.write_text(json.dumps(data))
        self.assertTrue(g.problems())
        g.disable(service=False)
        self.assertEqual(json.loads(g.SETTINGS.read_text()), {"env": {"HTTPS_PROXY": "http://other:1"}})

    def test_broken_settings_file_is_refused_untouched(self):
        g = self.g
        g.SETTINGS.parent.mkdir()
        g.SETTINGS.write_text("{not json")
        with self.assertRaises(SystemExit):
            g.enable(ENV, ["x"], service=False)
        self.assertEqual(g.SETTINGS.read_text(), "{not json")
        self.assertFalse(g.is_on())


if __name__ == "__main__":
    unittest.main()
