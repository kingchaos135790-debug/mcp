"""Exercise the real Piano roll script against an isolated FL score stub."""

from copy import copy
import ctypes
from contextlib import nullcontext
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


class _Note(SimpleNamespace):
    def clone(self):
        return copy(self)


def _note():
    return _Note(
        number=60, time=0, length=96, velocity=0.8, group=0, release=0.5, repeats=0,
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
        self.tools = SimpleNamespace(tool=lambda **options: lambda fn: setattr(self.tools, fn.__name__, fn))
        self.target = {"pid": os.getpid(), "project": "session", "pattern": 1, "channel": 2}
        self.set_target(self.target)
        bridge = SimpleNamespace(send_command=lambda action: {"target": self.target})
        piano.register_piano_roll_tools(self.tools, bridge)
        self.send = self.enterContext(patch.object(piano, "send_shortcut", side_effect=lambda _: self.apply()))

    def set_target(self, target):
        path = self.scripts.parent / "Hardware/FLStudioMCP/mcp_piano_target.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(target))

    def snapshot(self):
        return self.tools.fl_get_piano_roll_state()["snapshot_id"]

    def test_round_trip_requires_matching_ack(self):
        self.apply()
        result = self.tools.fl_send_chord([60, 65], time=1.5, duration=0.25)
        self.send.assert_called_once_with(os.getpid())
        self.assertIn("confirmed 2 added", result)
        notes = self.tools.fl_get_piano_roll_state()["notes"]
        self.assertEqual([n["note_name"] for n in notes], ["C4", "F4"])
        self.assertEqual((notes[0]["time_ticks"], notes[0]["length_ticks"]), (144, 24))
        self.tools.fl_delete_notes([{"midi": 65, "time": 1.5}], self.snapshot())
        self.assertEqual(self.score.noteCount, 1)
        self.tools.fl_send_notes([{"midi": 62, "duration": 1}], mode="replace", snapshot_id=self.snapshot())
        self.assertEqual([n.number for n in self.score.notes], [62])
        self.tools.fl_clear_piano_roll(self.snapshot())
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
                self.tools.fl_send_chord([62])
        self.assertEqual(self.request.read_bytes(), initial)
        self.request.write_text("[", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.tools.fl_send_chord([62])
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

    def test_failed_shortcut_withdraws_destructive_request(self):
        self.tools.fl_send_chord([61])
        self.send.side_effect = None
        self.send.return_value = "No foreground window."
        with self.assertRaisesRegex(RuntimeError, "withdrawn"):
            self.tools.fl_clear_piano_roll(self.snapshot())
        self.assertEqual(piano._pending(), [])
        self.score.notes[0].number = 72
        self.send.side_effect = lambda _: self.apply()
        self.tools.fl_send_chord([69])
        self.assertEqual([n.number for n in self.score.notes], [72, 69])

    def test_stale_or_unknown_target_rejected_before_enqueue(self):
        self.apply()
        saved = self.snapshot()
        self.apply()
        with self.assertRaisesRegex(ValueError, "snapshot_id"):
            self.tools.fl_clear_piano_roll(saved)
        with self.assertRaisesRegex(ValueError, "snapshot_id"):
            self.tools.fl_send_notes([{"midi": 60, "duration": 1}], mode="replace")
        self.target["pattern"] += 1
        with self.assertRaisesRegex(ValueError, "target changed"):
            self.tools.fl_clear_piano_roll(self.snapshot())
        self.assertEqual(piano._pending(), [])

    def test_manual_edit_checks_target_even_with_identical_notes(self):
        self.tools.fl_send_chord([60])
        for field in ("pid", "project", "pattern", "channel"):
            with self.subTest(field=field):
                self.tools.fl_clear_piano_roll(self.snapshot(), auto_trigger=False)
                self.set_target({**self.target, field: 999})
                self.apply()
                self.assertEqual(self.score.noteCount, 1)
                self.assertIn("changed", json.loads(self.reply.read_text())["message"])
                self.set_target(self.target)
                self.apply()

    def test_manual_destructive_cannot_piggyback_on_add(self):
        self.tools.fl_send_chord([62])
        self.tools.fl_clear_piano_roll(self.snapshot(), auto_trigger=False)
        with self.assertRaisesRegex(ValueError, "Pending destructive"):
            self.tools.fl_send_chord([64])
        self.score.notes[0].velocity = 0.1
        self.apply()
        self.assertEqual(self.score.noteCount, 1)
        self.assertIn("changed", json.loads(self.reply.read_text())["message"])
        self.apply()
        self.tools.fl_clear_piano_roll(self.snapshot(), auto_trigger=False)
        with patch("time.time", return_value=10**12):
            self.apply()
        self.assertIn("expired", json.loads(self.reply.read_text())["message"])
        self.assertEqual(self.score.noteCount, 1)

    def test_failed_replacement_preserves_score_and_next_request(self):
        self.tools.fl_send_chord([41, 43])
        self.tools.fl_send_notes([{"midi": 60, "duration": 1}], mode="replace",
                                 snapshot_id=self.snapshot(), auto_trigger=False)
        self.tools.fl_send_chord([64], auto_trigger=False)
        with patch.object(self.score, "addNote", side_effect=RuntimeError("insertion failed")):
            self.apply()
        self.assertEqual(json.loads(self.reply.read_text())["status"], "error")
        self.assertEqual([n.number for n in self.score.notes], [41, 43])
        self.assertEqual(len(piano._pending()), 1)
        backup = json.loads((self.scripts / "mcp_before.json").read_text())
        self.assertEqual(backup["noteCount"], 2)
        self.apply()
        self.apply()
        self.assertEqual([n.number for n in self.score.notes], [41, 43, 64])

    def test_partial_clear_and_partial_add_roll_back(self):
        self.tools.fl_send_chord([45, 47])
        remove = self.score.deleteNote

        def fail_second(index):
            if self.score.noteCount == 1:
                raise RuntimeError("partial deletion")
            remove(index)

        with patch.object(self.score, "deleteNote", side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError, "partial deletion"):
                self.tools.fl_clear_piano_roll(self.snapshot())
        self.assertEqual([n.number for n in self.score.notes], [45, 47])
        add = self.score.addNote

        def fail_after_add(note):
            add(note)
            raise RuntimeError("partial insertion")

        with patch.object(self.score, "addNote", side_effect=fail_after_add):
            with self.assertRaisesRegex(RuntimeError, "partial insertion"):
                self.tools.fl_send_chord([65])
        self.assertEqual([n.number for n in self.score.notes], [45, 47])

    def test_unrecoverable_rollback_retains_a_separate_backup(self):
        self.tools.fl_send_chord([45, 47])
        remove = self.score.deleteNote

        def fail_second(index):
            if self.score.noteCount == 1:
                raise RuntimeError("partial deletion")
            remove(index)

        with (patch.object(self.score, "deleteNote", side_effect=fail_second),
              patch.object(self.score, "addNote", side_effect=RuntimeError("insertion failed"))):
            with self.assertRaisesRegex(RuntimeError, "Recovery incomplete"):
                self.tools.fl_clear_piano_roll(self.snapshot())
        backup, = self.scripts.glob("mcp_recovery_*.json")
        notes = json.loads(backup.read_text())["notes"]
        self.assertEqual([note["number"] for note in notes], [45, 47])
        self.apply()
        self.assertEqual(self.score.noteCount, 1)

    def test_interrupted_operation_never_replays(self):
        self.tools.fl_send_chord([65], auto_trigger=False)
        key = piano._pending()[0]["request_id"]
        (self.scripts / "mcp_active.json").write_text(json.dumps(key))
        self.apply()
        self.assertEqual(self.score.noteCount, 0)
        self.assertIn("Interrupted", json.loads(self.reply.read_text())["message"])

    def test_stable_pages_reject_changed_snapshot(self):
        self.tools.fl_send_chord(list(range(100)))
        first = self.tools.fl_get_piano_roll_state()
        self.assertFalse(first["complete"])
        self.assertEqual((first["noteCount"], first["returned"], first["next_offset"]), (100, 20, 20))
        self.apply()
        for key in (None, first["snapshot_id"]):
            with self.assertRaisesRegex(ValueError, "Snapshot changed"):
                self.tools.fl_get_piano_roll_state(offset=20, snapshot_id=key)

    def test_shortcut_requires_verified_foreground_executable(self):
        with (
            patch("win32gui.GetForegroundWindow", return_value=111),
            patch("win32process.GetWindowThreadProcessId", return_value=(7, 8)),
            patch.object(trigger.native, "physical_pixels", return_value=nullcontext()),
            patch.object(trigger.native, "require_input"),
            patch.object(trigger.native, "_key_state", return_value=0),
            patch.object(trigger.psutil, "Process") as process,
            patch.object(trigger.native, "_send_input", return_value=6) as send,
        ):
            process.return_value.exe.return_value = "other.exe"
            self.assertIsNotNone(trigger.send_shortcut(8))
            process.return_value.exe.return_value = "FL64.exe"
            self.assertIsNotNone(trigger.send_shortcut(9))
            send.assert_not_called()
            self.assertIsNone(trigger.send_shortcut(8))
            count, events, size = send.call_args.args
            self.assertEqual((count, size), (6, 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28))
            self.assertEqual([x.ki.flags for x in events], [0, 0, 0, 2, 2, 2])


if __name__ == "__main__":
    unittest.main()
