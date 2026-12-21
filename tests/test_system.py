"""What redactd does on Linux without the screenshot reader (RapidOCR) and the tray app (PySide6).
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

    def test_with_the_reader_screenshots_are_redacted_by_default(self):
        with on_linux(), mock.patch.multiple(system, SCREENSHOT_READER=True, DEFAULT_IMAGES="redact"):
            self.assertEqual(cli.images_setting(argparse.Namespace(images=None)), "redact")
            self.assertEqual(cli.images_setting(argparse.Namespace(images="redact_thorough")), "redact_thorough")

    def test_without_the_reader_the_refusal_says_how_to_install_it(self):
        with on_linux(), self.assertRaises(SystemExit) as e:
            cli.images_setting(argparse.Namespace(images="redact"))
        self.assertIn("rapidocr", str(e.exception))

    def test_does_not_ask_without_the_menu_bar_app(self):
        with on_linux():
            self.assertFalse(cli.asking(argparse.Namespace(no_ask=False)))
        with mock.patch.object(system, "MENU_BAR_APP", True):
            self.assertTrue(cli.asking(argparse.Namespace(no_ask=False)))
            self.assertFalse(cli.asking(argparse.Namespace(no_ask=True)))

    def test_without_pyside6_the_tray_command_says_how_to_fix_it(self):
        with on_linux(), mock.patch("subprocess.run") as run:
            with self.assertRaises(SystemExit) as e:
                cli.main(["ui"])
            self.assertIn("PySide6", str(e.exception))
            self.assertIn("redactd events", str(e.exception))
            run.assert_not_called()

    def test_with_pyside6_the_tray_app_is_started_in_the_background(self):
        with on_linux(), mock.patch.object(system, "MENU_BAR_APP", True), mock.patch("subprocess.Popen") as popen:
            system.open_app(Path("/unused"), Path("/run/ui.sock"))
        command = popen.call_args.args[0]
        self.assertEqual(command[1:], ["-m", "redactd.ui.tray", "/run/ui.sock"])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])

    def test_with_pyside6_it_asks_before_redacting(self):
        with on_linux(), mock.patch.object(system, "MENU_BAR_APP", True):
            self.assertTrue(cli.asking(argparse.Namespace(no_ask=False)))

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

    def test_pytorch_advice_fits_the_machine(self):
        import sys
        with on_linux(), mock.patch.object(system, "nvidia_gpu", return_value=True):
            fix = system.pytorch_fix()
            self.assertIn(f"`{sys.executable} -m pip install torch`", fix)      # this environment's pip, not PyPI's redactd
            self.assertNotIn("index-url", fix)
        with on_linux(), mock.patch.object(system, "nvidia_gpu", return_value=False):
            fix = system.pytorch_fix()
            self.assertIn("--index-url https://download.pytorch.org/whl/cpu", fix)
            self.assertIn("800 MB", fix)
        self.assertNotIn("redactd[gpu]", system.pytorch_fix())

    def test_the_gpu_is_cuda_on_linux_and_mps_on_a_mac(self):
        torch = mock.Mock()
        torch.backends.mps.is_available.return_value = True
        torch.cuda.is_available.return_value = True
        with on_linux(), mock.patch.object(system, "GPU", True):
            self.assertEqual(system.gpu_device(torch), "cuda")
            torch.cuda.is_available.return_value = False
            self.assertIsNone(system.gpu_device(torch))          # no NVIDIA GPU: the CPU
        with mock.patch.multiple(system, MAC=True, LINUX=False, GPU=True):
            self.assertEqual(system.gpu_device(torch), "mps")
        with on_linux():                                          # GPU=False: never, whatever PyTorch says
            self.assertIsNone(system.gpu_device(torch))


if __name__ == "__main__":
    unittest.main()
