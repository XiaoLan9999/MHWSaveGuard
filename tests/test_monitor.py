import queue
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import mhw_save_guard as guard


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a, self.b, self.backup = [self.root / name for name in ("a", "b", "backup")]
        for path in (self.a, self.b, self.backup):
            path.write_bytes(path.name.encode())
        self.app = app = Mock()
        app.t.side_effect = lambda key: key
        app.msgq = queue.Queue()
        app.account_var.get.return_value = "A"
        app.remote_var.get.return_value = str(self.a)
        app.backup_var.get.return_value = str(self.backup)
        app.poll_var.get.return_value = 1
        app.sync_while_running_var.get.return_value = False
        app.rollback_guard_var.get.return_value = True
        app.sync_on_close_var.get.return_value = True
        app.snapshot_on_close_var.get.return_value = False
        app.guard = guard.SaveGuard(app)
        app.target_revision = 0

    def run_monitor(self, states, tick=lambda index: None):
        app = self.app
        index = 0

        def advance(_):
            nonlocal index
            index += 1
            tick(index)

        app.monitor_stop.is_set.side_effect = lambda: index >= len(states)
        app.monitor_stop.wait.side_effect = advance
        with patch.object(guard, "process_running", side_effect=lambda: states[index]), \
             patch.object(guard.time, "sleep", side_effect=advance), \
             patch.object(guard, "tool_dir", return_value=self.root), \
             patch.object(guard, "wait_stable", return_value=True):
            guard.App.monitor_loop(app)
        errors = [text for _, text in app.msgq.queue if str(text).startswith("error_monitor")]
        self.assertFalse(errors)

    def test_switch_account_does_not_restore_into_different_save(self):
        def switch(index):
            if index == 1:
                self.app.account_var.get.return_value = "B"
                self.app.remote_var.get.return_value = str(self.b)

        self.run_monitor([False, False], switch)
        self.assertEqual(self.b.read_bytes(), b"b")

    def test_unknown_does_not_trigger_exit(self):
        self.run_monitor([True, None, True])
        self.assertEqual(self.a.read_bytes(), b"a")

    def test_real_exit_after_unknown_still_syncs(self):
        self.run_monitor([True, None, False])
        self.assertEqual(self.a.read_bytes(), b"backup")

    def test_same_account_rollback_still_syncs(self):
        self.run_monitor([False, False], lambda i: self.a.write_bytes(b"old") if i == 1 else None)
        self.assertEqual(self.a.read_bytes(), b"backup")

    def test_failed_process_check_is_unknown(self):
        with patch.object(guard.subprocess, "run", side_effect=subprocess.TimeoutExpired("tasklist", 5)):
            self.assertIsNone(guard.process_running())
        for status, text in [(1, "error"), (0, "")]:
            with patch.object(guard.subprocess, "run", return_value=Mock(returncode=status, stdout=text)):
                self.assertIsNone(guard.process_running())


    def test_switch_while_waiting_cancels_old_write(self):
        def changed(_):
            guard.App._target_changed(self.app)
            return True

        with patch.object(guard, "wait_stable", side_effect=changed):
            synced = self.app.guard.sync_backup_to_remote(
                self.backup, self.a, "game_closed", cancelled=lambda: self.app.target_revision != 0
            )
        self.assertFalse(synced)
        self.assertEqual(self.a.read_bytes(), b"a")
