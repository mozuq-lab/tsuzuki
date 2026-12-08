"""作業用のファイルを、カードと同じ読み方で引き、テキストとして読む（workfile）。"""
import os
import tempfile
import time
import unittest

from tsuzuki.workfile import FileText, find_task_file, is_rel_path, read_text
from tests.fixtures import write_file


class WorkFileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.task = os.path.join(self.root, "2026-12-08-a")
        os.makedirs(self.task)

    def find(self, rel, max_depth=6):
        return find_task_file(self.task, rel, exclude_dirs=["node_modules", "build"], max_depth=max_depth,
                              max_files=3000)

    def put(self, rel, text="x"):
        path = os.path.join(self.task, rel)
        write_file(path, text)
        return path

    def write(self, data: bytes, name="f.bin"):
        path = os.path.join(self.root, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    # 引く

    def test_finds_files_the_card_lists(self):
        for rel in ("check.sql", "sql/seed users.sql", "日本語/確認.http"):
            self.put(rel)
        T = self.task
        self.assertEqual(self.find("check.sql"), T + "/check.sql")
        self.assertEqual(self.find("sql/seed users.sql"), T + "/sql/seed users.sql")
        self.assertEqual(self.find("日本語/確認.http"), T + "/日本語/確認.http")

    def test_refuses_what_the_card_does_not_list(self):
        T = self.task
        self.put("check.sql")
        self.put("sql/seed users.sql")
        self.put(".env", "SECRET=1")
        self.put(".git/config")
        self.put("node_modules/x.sql")
        secret = os.path.join(self.root, "secret.txt")
        write_file(secret, "secret")
        os.symlink(secret, os.path.join(T, "link.sql"))
        outside = os.path.join(self.root, "outside")
        write_file(os.path.join(outside, "x.sql"), "x")
        os.symlink(outside, os.path.join(T, "linkdir"))
        for rel in ("", ".env", ".git/config", "node_modules/x.sql", "../secret.txt", "sql/../../secret.txt",
                    T + "/check.sql", "/check.sql", "link.sql", "linkdir/x.sql", "nope.sql", "sql",
                    "sql//seed users.sql", "check.sql\x00", "a" * 1001):
            self.assertIsNone(self.find(rel), repr(rel))

    def test_depth_limit_matches_the_card(self):
        path = self.put("a/b/c/d/e/f/g.sql")
        self.assertIsNone(self.find("a/b/c/d/e/f/g.sql", max_depth=6))
        self.assertEqual(self.find("a/b/c/d/e/f/g.sql", max_depth=7), path)

    def test_rel_path_rule(self):
        for rel in ("check.sql", "sql/a b#?%.sql", "日本語/確認.http", "a" * 1000):
            self.assertTrue(is_rel_path(rel), rel)
        for rel in ("", ".env", "../x", "sql/../x", "/x", "a//b", "a/", "a/.git/x", "x\x00", "a" * 1001):
            self.assertFalse(is_rel_path(rel), repr(rel))

    # 読む

    def test_reads_utf8_text(self):
        path = self.write("﻿SELECT '確認';\n".encode("utf-8"), "a.sql")
        before = time.time()
        os.utime(path, (before - 60, before - 60))
        r = read_text(path)
        self.assertIsInstance(r, FileText)
        self.assertEqual((r.text, r.cut), ("SELECT '確認';\n", False))
        self.assertEqual(r.size, os.path.getsize(path))
        self.assertAlmostEqual(r.mtime, before - 60, places=0)
        self.assertEqual(read_text(self.write(b"", "empty.sql")).text, "")

    def test_binary_and_other_encodings_are_not_text(self):
        for data in (b"\x89PNG\r\n\x1a\n\x00\x00", "確認".encode("shift_jis"), b"a\x00b"):
            r = read_text(self.write(data))
            self.assertIsNone(r.text, data)
            self.assertEqual(r.size, len(data))

    def test_cut_at_the_limit_keeps_whole_characters(self):
        path = self.write(("あ" * 4).encode("utf-8"), "a.txt")
        self.assertEqual(read_text(path, limit=10)[:2], ("あああ", True))
        self.assertEqual(read_text(path, limit=12)[:2], ("ああああ", False))
        # 切った後ろに壊れた所があっても、読んだ所が UTF-8 ならテキスト
        self.assertEqual(read_text(self.write("ab".encode() + b"\xff", "b.txt"), limit=2)[:2], ("ab", True))

    def test_does_not_follow_links_or_wait_on_fifos(self):
        target = self.write(b"secret", "target.txt")
        link = os.path.join(self.root, "link.txt")
        os.symlink(target, link)
        with self.assertRaises(OSError):
            read_text(link)
        fifo = os.path.join(self.root, "fifo")
        os.mkfifo(fifo)
        started = time.monotonic()
        with self.assertRaises(OSError):
            read_text(fifo)
        self.assertLess(time.monotonic() - started, 5)
        with self.assertRaises(OSError):
            read_text(self.root)
        with self.assertRaises(OSError):
            read_text(os.path.join(self.root, "nope"))


if __name__ == "__main__":
    unittest.main()
