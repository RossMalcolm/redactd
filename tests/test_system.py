"""What redactd does on an operating system without the screenshot reader, the menu bar app and global mode (Linux).
The flags in redactd.system are patched, so these run on any machine."""
import argparse
import os
import unittest
from pathlib import Path
from unittest import mock

from redactd import cli, system

LINUX = dict(MAC=False, LINUX=True, NAME="Linux", MACHINE="this computer", SCREENSHOT_READER=False, MENU_BAR_APP=False,
             GLOBAL_MODE=True, GPU=False, DEFAULT_IMAGES="withhold", LOGIN_ITEM="a systemd user service")


def on_linux():
    return mock.patch.multiple(system, **LINUX)


class Linux(unittest.TestCase):
    def test_files_live_under_xdg_data_home(self):
        with on_linux(), mock.patch.dict(os.environ, {"XDG_DATA_HOME": "/data"}):
            self.assertEqual(system.default_home(), Path("/data/redactd"))
        with on_linux(), mock.patch.dict(os.environ, {"XDG_DATA_HOME": ""}):
            self.assertEqual(system.default_home(), Path("~/.local/share/redactd").expanduser())

    def test_screenshots_are_withheld_by_default_and_redacting_them_is_refused(self):
        with on_linux():
            self.assertEqual(cli.images_setting(argparse.Namespace(images=None)), "withhold")
            self.assertEqual(cli.images_setting(argparse.Namespace(images="pass")), "pass")
            for mode in ("redact", "redact_thorough"):
                with self.assertRaises(SystemExit) as e:
                    cli.images_setting(argparse.Namespace(images=mode))
                self.assertIn("withhold", str(e.exception))

    def test_does_not_ask_without_the_menu_bar_app(self):
        with on_linux():
            self.assertFalse(cli.asking(argparse.Namespace(no_ask=False)))
        with mock.patch.object(system, "MENU_BAR_APP", True):
            self.assertTrue(cli.asking(argparse.Namespace(no_ask=False)))
            self.assertFalse(cli.asking(argparse.Namespace(no_ask=True)))

    def test_the_menu_bar_app_command_says_so(self):
        with on_linux(), mock.patch("subprocess.run") as run:
            with self.assertRaises(SystemExit) as e:
                cli.main(["ui"])
            self.assertIn("redactd events", str(e.exception))
            run.assert_not_called()

    def test_global_mode_refuses_to_redact_screenshots_before_changing_anything(self):
        with on_linux(), mock.patch.object(cli, "need_setup"), mock.patch("redactd.globalmode.enable") as enable:
            with self.assertRaises(SystemExit):
                cli.main(["global", "on", "--images", "redact"])
            enable.assert_not_called()

    def test_the_app_and_the_screenshot_reader_are_never_built(self):
        from redactd.proxy.imageguard import build_helper
        from redactd.ui.build import build_app
        with on_linux(), mock.patch("subprocess.run") as run:
            for build in (build_app, build_helper):
                with self.assertRaises(OSError):
                    build()
            with self.assertRaises(OSError):
                system.open_app(Path("/x"), Path("/y"))
            run.assert_not_called()

    def test_no_gpu_means_the_cpu(self):
        torch = mock.Mock()
        torch.backends.mps.is_available.return_value = True
        with on_linux():
            self.assertIsNone(system.gpu_device(torch))
        with mock.patch.object(system, "GPU", True):
            self.assertEqual(system.gpu_device(torch), "mps")


if __name__ == "__main__":
    unittest.main()
