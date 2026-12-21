"""会話ごとのタスク（~/.tsuzuki/session-tasks.json）。"""
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from tsuzuki.sessiontasks import session_tasks_map, write_session_tasks
from tests.fixtures import make_ledger


class SessionTasksTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.conn = make_ledger(self.dir)
        self.addCleanup(self.conn.close)
        with self.conn:
            for name, ticket, stage, updated in (("a", "#1", "実装", "2026-12-01T10:00"), ("b", None, "PR", None)):
                self.conn.execute("INSERT INTO tasks(name, path, title, ticket, stage, updated) VALUES (?, ?, ?, ?, ?, ?)",
                                  (name, "/t/" + name, name, ticket, stage, updated))
            for task, sid, rule, conf in (("a", "s1", "cwd", "confirmed"), ("b", "s1", "manual", "confirmed"),
                                          ("a", "s2", "read_task_md", "strong"), ("a", "s3", "ticket", "weak")):
                self.conn.execute("INSERT INTO task_sessions(task, session_id, rule, confidence) VALUES (?, ?, ?, ?)",
                                  (task, sid, rule, conf))

    def test_map_keeps_strong_links_and_the_higher_rule(self):
        self.assertEqual(session_tasks_map(self.conn), {
            "s1": {"task": "b", "task_md": "/t/b/task.md", "ticket": None, "stage": "PR", "updated": None},
            "s2": {"task": "a", "task_md": "/t/a/task.md", "ticket": "#1", "stage": "実装",
                   "updated": "2026-12-01T10:00"},
        })  # s1 は「手で足した」が上の規則。推定（弱）の s3 は入れない

    def test_file_is_private_and_written_only_when_it_changes(self):
        path = self.dir / "session-tasks.json"
        self.assertTrue(write_session_tasks(self.conn, self.dir))
        self.assertEqual(stat.S_IMODE(os.stat(str(path)).st_mode), 0o600)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["s2"]["task"], "a")
        inode = os.stat(str(path)).st_ino
        self.assertFalse(write_session_tasks(self.conn, self.dir))
        self.assertEqual(os.stat(str(path)).st_ino, inode)
        with self.conn:
            self.conn.execute("DELETE FROM task_sessions WHERE session_id = 's2'")
        self.assertTrue(write_session_tasks(self.conn, self.dir))
        self.assertNotIn("s2", json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".session-tasks.")], [])
