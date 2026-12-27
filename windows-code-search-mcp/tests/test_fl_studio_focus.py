"""Check FL window activation without touching the desktop."""

from contextlib import nullcontext
import unittest
from unittest.mock import patch

from extensions.fl_studio.locking import Dispatch, current_dispatch
from extensions.fl_studio.media import window


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.target = 120
        self.client = window.FLWindow()
        self.gui = self.enterContext(patch.object(window, "win32gui"))
        self.gui.IsIconic.return_value = False
        self.gui.GetForegroundWindow.return_value = self.target
        self.identity = self.enterContext(patch.object(window, "identity", return_value=(42, 3.5)))
        self.enterContext(patch.object(window.native, "physical_pixels", return_value=nullcontext()))
        self.enterContext(patch.object(window.native, "require_input"))
        self.clock = self.enterContext(patch.object(window, "time"))
        self.clock.monotonic.return_value = 0.0
        self.clock.sleep.side_effect = self.advance

    def advance(self, delay):
        self.assertGreater(delay, 0)
        self.clock.monotonic.return_value += delay
        self.assertLess(self.clock.sleep.call_count, 100)

    def test_immediate_focus_has_no_sleep(self):
        self.assertEqual(self.client.activate(self.target), {"hwnd": self.target, "foreground": True})
        self.clock.sleep.assert_not_called()

    def test_foreground_handoff_from_plugin_is_asynchronous(self):
        self.gui.GetForegroundWindow.side_effect = [301, 0, self.target]
        self.assertTrue(self.client.activate(self.target)["foreground"])
        self.gui.SetForegroundWindow.assert_called_once_with(self.target)
        self.assertTrue(self.clock.sleep.called)

    def test_win32_error_still_requires_observed_foreground(self):
        self.gui.SetForegroundWindow.side_effect = window.pywintypes.error(0, "SetForegroundWindow", "")
        self.gui.GetForegroundWindow.side_effect = [301, 301, self.target]
        self.assertTrue(self.client.activate(self.target)["foreground"])

    def test_wrong_window_times_out_without_repeated_focus_requests(self):
        self.gui.GetForegroundWindow.return_value = 301
        error = window.pywintypes.error(5, "SetForegroundWindow", "Access denied")
        self.gui.SetForegroundWindow.side_effect = error
        with self.assertRaisesRegex(RuntimeError, "focus FL Studio manually") as raised:
            self.client.activate(self.target)
        self.assertIs(raised.exception.__cause__, error)
        self.gui.SetForegroundWindow.assert_called_once_with(self.target)
        self.assertAlmostEqual(self.clock.monotonic.return_value, window.FOCUS_TIMEOUT)

    def test_restore_must_complete_before_success(self):
        self.gui.IsIconic.side_effect = [True, True, False]
        self.assertTrue(self.client.activate(self.target)["foreground"])
        self.gui.ShowWindow.assert_called_once_with(self.target, window.win32con.SW_RESTORE)
        self.assertTrue(self.clock.sleep.called)

    def test_closed_or_reassigned_handle_is_rejected(self):
        for changed in (ValueError("window closed"), (42, 5.0)):
            with self.subTest(changed=changed):
                self.identity.side_effect = [(42, 3.5), changed]
                with self.assertRaises(ValueError):
                    self.client.activate(self.target)

    def test_restore_cannot_redirect_the_request_to_another_process(self):
        self.gui.IsIconic.return_value = True
        self.identity.side_effect = [(42, 3.5), (43, 5.0)]
        with self.assertRaisesRegex(ValueError, "changed during restore"):
            self.client.activate(self.target)
        self.gui.SetForegroundWindow.assert_not_called()

    def test_cancel_while_waiting_stops_polling(self):
        dispatch = Dispatch()
        token = current_dispatch.set(dispatch)
        self.addCleanup(current_dispatch.reset, token)
        self.gui.GetForegroundWindow.return_value = 301

        def cancel(delay):
            self.advance(delay)
            dispatch.cancelled.set()

        self.clock.sleep.side_effect = cancel
        with self.assertRaisesRegex(RuntimeError, "Cancelled"):
            self.client.activate(self.target)
        self.clock.sleep.assert_called_once()
        self.gui.SetForegroundWindow.assert_called_once_with(self.target)


if __name__ == "__main__":
    unittest.main()
