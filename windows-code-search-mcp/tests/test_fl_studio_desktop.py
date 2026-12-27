"""Test current-session discovery and Explorer dispatch without starting applications."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from extensions.fl_studio import desktop
from extensions.fl_studio.locking import Dispatch, current_dispatch


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.apps = desktop.DesktopApps()
        self.com = self.enterContext(patch.object(desktop, "pythoncom"))
        self.create = self.enterContext(patch.object(desktop.dynamic, "Dispatch"))
        self.find = self.create.return_value.Windows.return_value.FindWindowSW
        self.execute = self.find.return_value.Document.Application.ShellExecute
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.fl = root / "FL64.exe"
        self.loop = root / "loopMIDI.exe"
        self.enterContext(patch.object(desktop, "FL_EXE", self.fl))
        self.enterContext(patch.object(desktop, "LOOPMIDI_EXE", self.loop))

    def test_session_only_and_no_dependency_on_configured_executables(self):
        with patch.object(desktop, "win32ts") as sessions:
            sessions.ProcessIdToSessionId.return_value = 2
            sessions.WTSEnumerateProcesses.return_value = [
                (2, 12, "FL64 (scaled).exe", None), (1, 13, "FL64.exe", None),
                (2, 14, "fl64.EXE", None), (2, 15, None, None),
                (2, 16, "LoopMIDI.exe", None), (2, 17, "FL.exe", None),
                (1, 18, "loopMIDI.exe", None), (2, 19, "FLStudioHelper.exe", None),
            ]
            self.assertEqual(self.apps.running("FL Studio"), {12, 14, 17})
            self.assertEqual(self.apps.running("loopMIDI"), {16})
        self.create.assert_not_called()

    def test_discovery_errors_do_not_mean_stopped(self):
        with patch.object(desktop, "win32ts") as sessions:
            sessions.WTSEnumerateProcesses.side_effect = desktop.pywintypes.error(5, "WTS", "Denied")
            with self.assertRaisesRegex(RuntimeError, "Cannot inspect"):
                self.apps.running("FL Studio")

    def test_only_expected_paths_reach_desktop_shell(self):
        for app, path in (("FL Studio", self.fl), ("loopMIDI", self.loop)):
            with self.subTest(app=app):
                path.touch()
                self.apps.launch(app)
                self.execute.assert_called_once_with(str(path), "", str(path.parent), "open", 1)
                self.execute.reset_mock()
        self.find.assert_called_with(0, 0, 8, 0, 1)
        self.create.return_value.ShellExecute.assert_not_called()
        self.assertEqual(self.com.CoInitializeEx.call_count, 2)
        self.assertEqual(self.com.CoUninitialize.call_count, 2)

    def test_reject_invalid_configuration_before_contacting_explorer(self):
        self.loop.touch()
        for path in (self.fl, self.loop, Path("FL64.exe"), Path(r"\\server\share\FL64.exe")):
            with self.subTest(path=path), patch.object(desktop, "FL_EXE", path):
                with self.assertRaisesRegex(RuntimeError, "FL_MCP_EXECUTABLE"):
                    self.apps.launch("FL Studio")
        self.create.assert_not_called()

    def test_only_close_the_new_process_welcome_wizard(self):
        with patch.object(desktop, "win32gui") as gui, patch.object(desktop, "win32process") as proc:
            gui.FindWindow.return_value = 50
            proc.GetWindowThreadProcessId.return_value = (10, 222)
            gui.GetWindow.return_value = 51
            gui.GetClassName.return_value = "TFruityLoopsMainForm"
            gui.IsWindowEnabled.side_effect = lambda w: w == 50
            self.assertFalse(self.apps.dismiss_welcome(333))
            gui.GetClassName.return_value = "UnexpectedDialog"
            self.assertFalse(self.apps.dismiss_welcome(222))
            gui.PostMessage.assert_not_called()
            gui.GetClassName.return_value = "TFruityLoopsMainForm"
            self.assertTrue(self.apps.dismiss_welcome(222))
            gui.FindWindow.assert_called_with("TWelcomeWizard", "Welcome to FL Studio")
            gui.PostMessage.assert_called_once_with(50, desktop.win32con.WM_CLOSE, 0, 0)

    def test_desktop_required_and_com_released(self):
        self.loop.touch()
        self.find.return_value = None
        with self.assertRaisesRegex(RuntimeError, "Explorer"):
            self.apps.launch("loopMIDI")
        self.com.CoUninitialize.assert_called_once()
        self.execute.assert_not_called()

    def test_cancellation_checked_again_before_shell_dispatch(self):
        self.fl.touch()
        dispatch = Dispatch()
        token = current_dispatch.set(dispatch)
        self.addCleanup(current_dispatch.reset, token)
        dispatch.cancelled.set()
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.apps.launch("FL Studio")
        self.com.CoUninitialize.assert_called_once()
        self.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
