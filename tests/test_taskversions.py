"""task.md の版と、前の版との違い。"""
import tempfile
import unittest
from pathlib import Path

from tsuzuki.taskindex import forget_task, move_task
from tsuzuki.taskversions import (FRONT, VERSION_MAX_CHARS, VERSIONS_KEPT, list_versions, long_sections, save_version, section_diff,
                                  split_sections, version_diff)
from tests.fixtures import make_ledger

MD = ("---\ntitle: 題\nstage: 実装\n---\n# 題\n\n## 現在地\n- A を終えた\n- B の途中\n\n## 決めたこと\n- 8 時間\n"
      "\n```\n## コードの中\n```\n")


class VersionsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = make_ledger(Path(self._tmp.name))
        self.addCleanup(self.conn.close)

    def save(self, text, task="a", n=0):
        return save_version(self.conn, task, text, md_mtime=1000.0 + n, now_iso="2026-12-01T00:00:%02d.000Z" % n)

    def test_only_changed_text_makes_a_version_and_20_are_kept(self):
        self.assertTrue(self.save(MD))
        self.assertFalse(self.save(MD))  # 同じ中身は重ねない
        for i in range(VERSIONS_KEPT + 5):
            self.assertTrue(self.save(MD + "x%d\n" % i, n=i))
        versions = list_versions(self.conn, "a")
        self.assertEqual(len(versions), VERSIONS_KEPT)
        self.assertEqual(versions[0].saved_at, "2026-12-01T00:00:24.000Z")  # 新しい順
        self.save(MD, task="b")
        self.assertEqual(len(list_versions(self.conn, "b")), 1)  # ほかのタスクの版は減らさない
        # 長すぎる task.md は版に残さない
        self.assertFalse(self.save("あ" * (VERSION_MAX_CHARS + 1), task="b", n=1))
        self.assertEqual(len(list_versions(self.conn, "b")), 1)

    def test_versions_move_with_a_rename_and_go_with_the_trash(self):
        self.save(MD)
        move_task(self.conn, "a", "a2", "/t/a")
        self.assertEqual((len(list_versions(self.conn, "a")), len(list_versions(self.conn, "a2"))), (0, 1))
        forget_task(self.conn, "a2", "/t/a2")
        self.assertEqual(list_versions(self.conn, "a2"), [])

    def test_sections_split_on_headings_outside_fences(self):
        names = [h for h, _ in split_sections(MD)]
        self.assertEqual(names, [FRONT, "# 題", "## 現在地", "## 決めたこと"])

    def test_diff_by_section(self):
        new = MD.replace("- B の途中\n", "- B を終えた\n- C を始めた\n").replace("stage: 実装", "stage: PR")
        diffs = {d.heading: (d.added, d.removed) for d in section_diff(MD, new)}
        self.assertEqual(diffs, {FRONT: (["stage: PR"], ["stage: 実装"]),
                                 "## 現在地": (["- B を終えた", "- C を始めた"], ["- B の途中"])})
        removed = section_diff(MD, MD.replace("- 8 時間\n", ""))
        self.assertEqual([(d.heading, d.added, d.removed) for d in removed], [("## 決めたこと", [], ["- 8 時間"])])

    def test_version_diff_compares_with_the_one_before(self):
        self.save(MD, n=1)
        self.save(MD + "- 足した\n", n=2)
        self.save(MD + "- 足した\n- また足した\n", n=3)
        ids = [v.id for v in list_versions(self.conn, "a")]
        this, prev, diffs = version_diff(self.conn, "a")
        self.assertEqual((this.id, prev.id), (ids[0], ids[1]))
        self.assertEqual([(d.heading, d.added) for d in diffs], [("## 決めたこと", ["- また足した"])])
        this, prev, diffs = version_diff(self.conn, "a", ids[2])
        self.assertEqual((this.id, prev, diffs), (ids[2], None, []))
        self.assertIsNone(version_diff(self.conn, "b", ids[0]))  # ほかのタスクの版は引かない

    def test_long_sections(self):
        self.assertEqual(long_sections({"現在地": "あ" * 1000, "決めたこと": " " + "い" * 1001 + "\n", "目的": "う" * 2000}),
                         [("決めたこと", 1001)])
