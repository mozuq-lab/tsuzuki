"""今のタスク（台帳の meta の task_current）。"""
import tempfile
import unittest
from pathlib import Path

from tsuzuki.store import get_meta
from tsuzuki.taskcurrent import CURRENT_KEY, current_task, drop_current_task, rename_current_task, set_current_task
from tests.fixtures import make_ledger


class TaskCurrentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = make_ledger(Path(tmp.name))
        self.addCleanup(self.conn.close)

    def test_set_and_clear(self):
        self.assertIsNone(current_task(self.conn))
        set_current_task(self.conn, "2026-11-20-a")
        self.assertEqual((current_task(self.conn), get_meta(self.conn, CURRENT_KEY)), ("2026-11-20-a", "2026-11-20-a"))
        set_current_task(self.conn, "2026-11-21-b")  # 選べるのは1つだけ
        self.assertEqual(current_task(self.conn), "2026-11-21-b")
        set_current_task(self.conn, None)
        self.assertIsNone(current_task(self.conn))
        self.assertIsNone(get_meta(self.conn, CURRENT_KEY))

    def test_rename_and_drop_touch_only_the_same_name(self):
        set_current_task(self.conn, "a")
        with self.conn:
            rename_current_task(self.conn, "b", "c")
            drop_current_task(self.conn, "b")
        self.assertEqual(current_task(self.conn), "a")
        with self.conn:
            rename_current_task(self.conn, "a", "a2")
        self.assertEqual(current_task(self.conn), "a2")
        with self.conn:
            drop_current_task(self.conn, "a2")
        self.assertIsNone(current_task(self.conn))


if __name__ == "__main__":
    unittest.main()
