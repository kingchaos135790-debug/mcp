"""Exercise the real Piano roll script against an isolated FL score stub."""

import ctypes
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from extensions.fl_studio import trigger
from extensions.fl_studio.tools import piano_roll as piano


class _Score:
    PPQ = 96

    def __init__(self):
        self.notes = []
        self.getNote = self.notes.__getitem__
        self.addNote = self.notes.append
        self.deleteNote = self.notes.pop

    @property
    def noteCount(self):
        return len(self.notes)


def _note():
    return SimpleNamespace(
        pan=0.5, color=0, fcut=0.5, fres=0.5, slide=False, porta=False,
        pitchofs=0, selected=False, muted=False,
    )


@unittest.skipUnless(sys.platform == "win32", "Windows MIDI host")
class PianoRollTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scripts = home / "Documents/Image-Line/FL Studio/Settings/Piano roll scripts"
        self.scripts.mkdir(parents=True)
        self.enterContext(patch.object(piano, "SCRIPTS", self.scripts))
        self.request = self.scripts / piano.REQUEST
        self.reply = self.scripts / piano.RESPONSE
        self.score = _Score()
        api = SimpleNamespace(Note=_note, score=self.score)
        script = Path(piano.__file__).parents[1] / "scripts" / piano.SCRIPT
        with patch.dict(sys.modules, flpianoroll=api), patch.object(Path, "home", return_value=home):
            self.apply = runpy.run_path(str(script))["apply"]
        (self.scripts / piano.SCRIPT).touch()
        self.tools = SimpleNamespace(tool=lambda: lambda fn: setattr(self.tools, fn.__name__, fn))
        piano.register_piano_roll_tools(self.tools)
        self.send = self.enterContext(patch.object(piano, "send_shortcut", side_effect=lambda _: self.apply()))

    def test_round_trip_requires_matching_ack(self):
        self.apply()
        result = self.tools.fl_send_chord([60, 65], time=1.5, duration=0.25)
        self.send.assert_called_once_with(os.getpid())
        self.assertIn("confirmed 2 added", result)
        notes = self.tools.fl_get_piano_roll_state()["notes"]
        self.assertEqual([n["note_name"] for n in notes], ["C4", "F4"])
        self.assertEqual((notes[0]["time_ticks"], notes[0]["length_ticks"]), (144, 24))
        self.tools.fl_delete_notes([{"midi": 65, "time": 1.5}])
        self.assertEqual(self.score.noteCount, 1)
        self.tools.fl_send_notes([{"midi": 62, "duration": 1}], mode="replace")
        self.assertEqual([n.number for n in self.score.notes], [62])
        self.tools.fl_clear_piano_roll()
        self.assertEqual(self.score.noteCount, 0)
        self.assertEqual(self.tools.fl_get_piano_roll_info()["pending_requests"], 0)

    def test_manual_execution_cannot_replay_a_batch_or_lose_an_append(self):
        self.tools.fl_send_chord([61], auto_trigger=False)
        self.apply()
        self.apply()
        self.assertEqual(self.score.noteCount, 1)
        self.tools.fl_send_chord([62], auto_trigger=False)
        self.apply()
        self.assertEqual([note.number for note in self.score.notes], [61, 62])
        self.assertEqual(self.tools.fl_get_piano_roll_info()["pending_requests"], 0)

    def test_stale_reply_does_not_confirm_new_request(self):
        self.apply()
        self.send.side_effect = None
        self.send.return_value = None
        with patch.object(piano, "TIMEOUT", 0.01):
            self.assertIn("No matching", self.tools.fl_trigger_script())
        self.assertTrue(self.tools.fl_get_piano_roll_info()["request_file_exists"])

    def test_invalid_or_partial_writes_leave_existing_queue_intact(self):
        self.tools.fl_send_chord([62], auto_trigger=False)
        initial = self.request.read_bytes()
        for note in ({"midi": 128, "duration": 1}, {"midi": 60, "duration": float("nan")}):
            with self.assertRaises(ValueError):
                self.tools.fl_send_notes([note], mode="replace")
        self.assertEqual(self.request.read_bytes(), initial)
        with patch.object(Path, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.tools.fl_clear_piano_roll()
        self.assertEqual(self.request.read_bytes(), initial)
        self.request.write_text("[", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.tools.fl_clear_piano_roll()
        self.assertEqual(self.request.read_bytes(), b"[")
        self.tools.fl_clear_request_queue()
        self.assertFalse(self.request.exists())
        self.send.assert_not_called()

    def test_preflight_stops_bad_replace_before_clear(self):
        self.score.addNote(_note())
        self.request.write_text(json.dumps([
            {"action": "clear"},
            {"action": "add_notes", "notes": [{"midi": -1, "duration": 1}]},
        ]), encoding="utf-8")
        self.apply()
        self.assertEqual(json.loads(self.reply.read_text())["status"], "error")
        self.assertEqual(self.score.noteCount, 1)
        self.assertTrue(self.request.exists())

    def test_shortcut_requires_verified_foreground_executable(self):
        with (
            patch("win32gui.GetForegroundWindow", return_value=111),
            patch("win32process.GetWindowThreadProcessId", return_value=(7, 8)),
            patch("win32api.GetAsyncKeyState", return_value=0),
            patch.object(trigger.psutil, "Process") as process,
            patch.object(ctypes.windll.user32, "SendInput", return_value=6) as send,
        ):
            process.return_value.exe.return_value = "other.exe"
            self.assertIsNotNone(trigger.send_shortcut(8))
            process.return_value.exe.return_value = "FL64.exe"
            self.assertIsNotNone(trigger.send_shortcut(9))
            send.assert_not_called()
            self.assertIsNone(trigger.send_shortcut(8))
            count, events, size = send.call_args.args
            self.assertEqual((count, size), (6, 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28))
            self.assertEqual([x.payload.keyboard.flags for x in events], [0, 0, 0, 2, 2, 2])


if __name__ == "__main__":
    unittest.main()
