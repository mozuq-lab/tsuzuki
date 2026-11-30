"""タスクの資料の印（台帳の task_pins）。"""
import tempfile
import unittest
from pathlib import Path

from tsuzuki.taskpins import add_pin, pin_key, remove_pin, task_pins
from tests.fixtures import make_ledger

TASK = "/t/2026-11-20-a"


class TaskPinsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = make_ledger(Path(self._tmp.name))
        self.addCleanup(self.conn.close)

    def rows(self):
        return sorted(tuple(r) for r in self.conn.execute("SELECT task, path, at FROM task_pins"))

    def test_pin_key_is_relative_inside_the_folder(self):
        self.assertEqual(pin_key(TASK, TASK + "/sub/a.md"), "sub/a.md")
        self.assertEqual(pin_key(TASK, "/r/x.md"), "/r/x.md")
        self.assertEqual(pin_key(TASK, TASK + "-2/a.md"), TASK + "-2/a.md")  # 名前の頭が同じ別のフォルダー

    def test_pins_keep_relative_keys_inside_the_folder(self):
        add_pin(self.conn, "a", TASK, "/r/x.md", now_iso="2026-12-01T00:00:02Z")
        add_pin(self.conn, "a", TASK, TASK + "/sub/a.md", now_iso="2026-12-01T00:00:01Z")
        add_pin(self.conn, "a", TASK, TASK + "/b.md", now_iso="2026-12-01T00:00:01Z")
        self.assertEqual(self.rows(), [("a", "/r/x.md", "2026-12-01T00:00:02Z"),
                                       ("a", "b.md", "2026-12-01T00:00:01Z"),
                                       ("a", "sub/a.md", "2026-12-01T00:00:01Z")])
        # 付けた順（同じ時刻ならキーの順）に、絶対パスで返す
        self.assertEqual(task_pins(self.conn, "a", TASK), [TASK + "/b.md", TASK + "/sub/a.md", "/r/x.md"])
        # 同じ資料にもう一度付けても、付けた時刻は最初のまま
        add_pin(self.conn, "a", TASK, "/r/x.md", now_iso="2026-12-02T00:00:00Z")
        self.assertIn(("a", "/r/x.md", "2026-12-01T00:00:02Z"), self.rows())
        self.assertEqual(task_pins(self.conn, "b", "/t/b"), [])

    def test_remove_pin(self):
        add_pin(self.conn, "a", TASK, TASK + "/b.md", now_iso="t1")
        add_pin(self.conn, "b", "/t/b", TASK + "/b.md", now_iso="t1")
        remove_pin(self.conn, "a", TASK, TASK + "/b.md")
        remove_pin(self.conn, "a", TASK, "/nowhere.md")  # ない印を外しても何も起きない
        self.assertEqual(self.rows(), [("b", TASK + "/b.md", "t1")])

    def test_moved_task_folder_keeps_relative_pins(self):
        # 短い名前を変えてフォルダーが動いても、中の資料の印は今のフォルダーで読める
        add_pin(self.conn, "a", TASK, TASK + "/b.md", now_iso="t1")
        self.assertEqual(task_pins(self.conn, "a", "/t/2026-11-20-z"), ["/t/2026-11-20-z/b.md"])


if __name__ == "__main__":
    unittest.main()
