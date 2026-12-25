import errno
import json
import os
import stat
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from tsuzuki.privacy import PRIVACY_HINT, WRITE_HINT
from tsuzuki.tasks import parse_task_md
from tsuzuki import taskwrite
from tsuzuki.taskwrite import (ALREADY_IN_TASK, BAD_SECTION_LINE, CANNOT_COPY, NOT_A_COPY_TARGET, NOT_A_FILE, CANNOT_TRASH, CHANGED, NO_TRASH, NOT_A_TASK_FILE, NOT_A_TASK_FOLDER, TaskWriteError, create_task,
                              find_trash, normalize_short_name, normalize_ticket, render_task_md, section_text,
                              set_fields, set_waiting, trash_task, trash_task_file, BAD_WORKSPACE, normalize_workspace,
                              replace_heading, update_settings, copy_into_task, place_tasks_readme,
                              rename_task, renamed_folder_name, short_name_of, NOT_A_RENAME_TARGET)
from tests.fixtures import allow_system_tmp, run_cli

TEMPLATE = (
    "---\ntitle: ログインの期限\nticket: \"#123\"\nstage: チケット\nwaiting: false\nrepo: /Users/me/dev/web-app\n"
    "created: 2026-11-22\nupdated: 2026-11-22T10:05\n---\n# ログインの期限\n\n## 目的\n\n## サブタスク\n\n## 現在地\n\n"
    "## 次の一手\n\n## 待っていること\nなし\n\n## 決めたこと\n\n## 資料\n")


class RenderTest(unittest.TestCase):
    def test_template_exact(self):
        self.assertEqual(render_task_md(title="ログインの期限", ticket="#123", repo="/Users/me/dev/web-app",
                                        created="2026-11-22", updated="2026-11-22T10:05"), TEMPLATE)

    def test_without_ticket_and_repo(self):
        text = render_task_md(title="x", ticket=None, repo=None, created="2026-11-22", updated="2026-11-22T10:05")
        self.assertIn("\nticket:\n", text)
        self.assertIn("\nrepo:\n", text)
        self.assertIsNone(parse_task_md(text).ticket)

    def test_names_and_tickets(self):
        self.assertEqual(normalize_short_name(" login  timeout "), "login-timeout")
        self.assertEqual(normalize_short_name("ログイン"), "ログイン")
        for bad in ("", "a/b", ".hidden", "a\x00b", "a\nb"):
            with self.assertRaises(TaskWriteError, msg=repr(bad)):
                normalize_short_name(bad)
        self.assertEqual(normalize_ticket("123"), "#123")
        self.assertEqual(normalize_ticket("#123"), "#123")
        self.assertEqual(normalize_ticket("https://github.com/o/r/issues/5"), "https://github.com/o/r/issues/5")
        self.assertIsNone(normalize_ticket(" "))
        # 全角の数字と ＃ も半角にそろえる
        self.assertEqual(normalize_ticket("１２３"), "#123")
        self.assertEqual(normalize_ticket("＃１２３"), "#123")
        self.assertEqual(normalize_ticket("　１２３　"), "#123")
        self.assertEqual(normalize_ticket("Redmine 123"), "Redmine 123")

    def test_normalize_ticket_with_several(self):
        for raw, want in (("123, 456", "#123, #456"), ("#123、#456", "#123, #456"), ("123 456", "#123, #456"),
                          ("#123 https://x/issues/9", "#123, https://x/issues/9"), ("１２３，＃４５６", "#123, #456"),
                          ("#1, #1, 2, 1", "#1, #2"), ("123,, ,456", "#123, #456"),
                          ("Redmine 123, 456", "Redmine 123, #456"), (",、", None), ("#1,#2", "#1, #2"),
                          ("https://x/a?b=1,2", "https://x/a?b=1,2"), ("https://x/a?b=1,2, #5", "https://x/a?b=1,2, #5"),
                          ("https://x/a?b=1,2、5", "https://x/a?b=1,2, #5"), ("٣", "٣")):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_ticket(raw), want)


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(os.path.realpath(self._tmp.name))
        self.root = self.base / "tasks"


class CreateTest(_TmpCase):
    def test_create_task(self):
        md = create_task(self.root, "login timeout", title="ログインの期限", ticket="123",
                         now=datetime(2026, 11, 22, 10, 5))
        self.assertEqual(md, self.root / "2026-11-22-login-timeout" / "task.md")
        tf = parse_task_md(md.read_text(encoding="utf-8"))
        self.assertEqual((tf.title, tf.ticket, tf.stage, tf.created, tf.updated),
                         ("ログインの期限", "#123", "チケット", "2026-11-22", "2026-11-22T10:05"))

    def test_create_task_with_a_workspace(self):
        folder = self.base / "ws"
        (folder / "app").mkdir(parents=True)
        ws = folder / "x.code-workspace"
        ws.write_text('{"folders": [{"path": "app"}]}', encoding="utf-8")
        md = create_task(self.root, "login", title="ログイン", repo="/r/app", workspace=str(ws),
                         now=datetime(2026, 11, 27, 10, 0), home=str(self.base))
        text = md.read_text(encoding="utf-8")
        self.assertIn("repo: /r/app\nworkspace: %s\ncreated:" % ws, text)
        self.assertEqual(parse_task_md(text).workspace, str(ws))
        tilde = create_task(self.root, "tilde", workspace="~/ws/x.code-workspace", now=datetime(2026, 11, 27, 10, 0),
                            home=str(self.base))
        self.assertEqual(parse_task_md(tilde.read_text(encoding="utf-8")).workspace, str(ws))
        plain = create_task(self.root, "plain", now=datetime(2026, 11, 27, 10, 0))
        self.assertNotIn("workspace:", plain.read_text(encoding="utf-8"))

    def test_bad_workspace_creates_nothing(self):
        (self.base / "w").mkdir()
        (self.base / "w" / "x.json").write_text("{}", encoding="utf-8")
        (self.base / "w" / "nofolder.code-workspace").write_text('{"folders": []}', encoding="utf-8")
        for bad in ("relative.code-workspace", str(self.base / "w" / "none.code-workspace"),
                    str(self.base / "w" / "x.json"), str(self.base / "w" / "nofolder.code-workspace")):
            with self.subTest(bad=bad):
                with self.assertRaises(TaskWriteError):
                    create_task(self.root, "login", workspace=bad, now=datetime(2026, 11, 27, 10, 0),
                                home=str(self.base))
                self.assertFalse((self.root / "2026-11-27-login").exists())

    def test_title_defaults_to_short_name(self):
        md = create_task(self.root, "login", now=datetime(2026, 11, 22, 10, 5))
        self.assertEqual(parse_task_md(md.read_text(encoding="utf-8")).title, "login")

    def test_refuses_existing(self):
        md = create_task(self.root, "login", now=datetime(2026, 11, 22, 10, 5))
        before = md.read_bytes()
        with self.assertRaises(TaskWriteError):
            create_task(self.root, "login", title="別", now=datetime(2026, 11, 22, 11, 0))
        self.assertEqual(md.read_bytes(), before)


class ClaudeDirGuardTest(_TmpCase):
    """置き場所の実体が（仮の）Claude Code の設定ディレクトリの中なら、書く直前に断る。"""

    def setUp(self):
        super().setUp()
        self.claude = self.base / "cfg" / ".claude"
        (self.claude / "inside").mkdir(parents=True)
        self.link = self.base / "tasks"
        self.link.symlink_to(self.claude / "inside")

    def test_create_task_refuses_symlinked_root(self):
        with self.assertRaises(TaskWriteError):
            create_task(self.link, "login", title="x", now=datetime(2026, 11, 22, 10, 0), claude_dir=self.claude)
        self.assertEqual(list((self.claude / "inside").iterdir()), [])

    def test_create_task_refuses_a_case_variant_spelling_of_the_claude_dir(self):
        variant = self.base / "CFG" / ".Claude" / "inside"
        if not variant.exists():
            self.skipTest("case-sensitive file system")
        with self.assertRaises(TaskWriteError):
            create_task(variant, "login", title="x", now=datetime(2026, 11, 22, 10, 0), claude_dir=self.claude)
        self.assertEqual(list((self.claude / "inside").iterdir()), [])

    def test_set_fields_refuses_symlinked_root(self):
        folder = self.claude / "inside" / "2026-11-22-x"
        folder.mkdir()
        md = folder / "task.md"
        md.write_text("---\nstage: 調査\n---\n", encoding="utf-8")
        with self.assertRaises(TaskWriteError):
            set_fields(self.link / "2026-11-22-x" / "task.md", self.link, {"stage": "実装"}, claude_dir=self.claude)
        self.assertEqual(md.read_text(encoding="utf-8"), "---\nstage: 調査\n---\n")


class SetFieldsTest(_TmpCase):
    def setUp(self):
        super().setUp()
        self.root.mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        self.outside_md = outside / "task.md"
        self.outside_md.write_text("---\nstage: 調査\n---\n", encoding="utf-8")
        (self.root / "2026-11-22-link").symlink_to(outside)

    def task_md(self, text):
        d = self.root / "2026-11-22-x"
        d.mkdir(exist_ok=True)
        md = d / "task.md"
        md.write_bytes(text.encode("utf-8"))
        return md

    def test_changes_only_those_lines(self):
        md = self.task_md("﻿---\r\ntitle: 修正: ログイン\r\nstage: 調査\r\nextra: keep\r\n---\r\n本文 stage: 調査\r\n")
        set_fields(md, self.root, {"stage": "実装", "waiting": "true"})
        self.assertEqual(md.read_bytes().decode("utf-8"),
                         "﻿---\r\ntitle: 修正: ログイン\r\nstage: 実装\r\nextra: keep\r\nwaiting: true\r\n---\r\n本文 stage: 調査\r\n")

    def test_adds_frontmatter_when_missing(self):
        md = self.task_md("# 題\n本文\n")
        set_fields(md, self.root, {"stage": "PR"})
        self.assertEqual(md.read_text(encoding="utf-8"), "---\nstage: PR\n---\n# 題\n本文\n")

    def test_refuses_unclosed_frontmatter(self):
        md = self.task_md("---\ntitle: x\n本文\n")
        with self.assertRaises(TaskWriteError):
            set_fields(md, self.root, {"stage": "PR"})
        self.assertEqual(md.read_text(encoding="utf-8"), "---\ntitle: x\n本文\n")

    def test_checks_expected_stat(self):
        md = self.task_md("---\nstage: 調査\n---\n")
        st = md.stat()
        with self.assertRaises(TaskWriteError) as cm:
            set_fields(md, self.root, {"stage": "PR"}, expect_mtime=st.st_mtime - 10, expect_size=st.st_size)
        self.assertEqual(str(cm.exception), CHANGED)
        self.assertEqual(md.read_text(encoding="utf-8"), "---\nstage: 調査\n---\n")

    def test_rejects_bad_values_and_keys(self):
        md = self.task_md("---\nstage: 調査\n---\n")
        for changes in ({"stage": "実装中"}, {"waiting": "yes"}, {"branch": "x"}, {"title": "a\nb"}):
            with self.assertRaises(TaskWriteError, msg=str(changes)):
                set_fields(md, self.root, changes)

    def test_refuses_outside_root(self):
        for md in (self.outside_md, self.root / "2026-11-22-link" / "task.md"):
            with self.assertRaises(TaskWriteError):
                set_fields(md, self.root, {"stage": "PR"})
        self.assertEqual(self.outside_md.read_text(encoding="utf-8"), "---\nstage: 調査\n---\n")

    def test_keeps_mode(self):
        md = self.task_md("---\nstage: 調査\n---\n")
        os.chmod(str(md), 0o640)
        set_fields(md, self.root, {"waiting": "true"})
        self.assertEqual(stat.S_IMODE(md.stat().st_mode), 0o640)


class SubtaskWriteTest(_TmpCase):
    """「## サブタスク」の1行の書き換えと、1行の足し（taskwrite.set_subtask_state・add_subtask）。"""

    TEXT = "---\nstage: 実装\n---\n# x\n\n## 目的\nやる\n\n## サブタスク\n- [ ] 調べる\n- [/] 作る\n\n## 現在地\nここ\n"

    def setUp(self):
        super().setUp()
        d = self.root / "2026-11-22-x"
        d.mkdir(parents=True)
        self.md = d / "task.md"
        self.md.write_bytes(self.TEXT.encode("utf-8"))

    def test_sets_the_box_of_one_line(self):
        st = self.md.stat()
        taskwrite.set_subtask_state(self.md, self.root, index=0, state="done", expect_text="調べる",
                                    expect_mtime=st.st_mtime, expect_size=st.st_size)
        self.assertEqual(self.md.read_text(encoding="utf-8"), self.TEXT.replace("- [ ] 調べる", "- [x] 調べる"))

    def test_refuses_a_changed_file_or_line(self):
        st = self.md.stat()
        with self.assertRaises(TaskWriteError) as cm:
            taskwrite.set_subtask_state(self.md, self.root, index=0, state="done", expect_text="調べる",
                                        expect_mtime=st.st_mtime - 10, expect_size=st.st_size)
        self.assertEqual(str(cm.exception), CHANGED)
        for index, text in ((0, "作る"), (5, "調べる")):
            with self.subTest(index=index), self.assertRaises(TaskWriteError) as cm:
                taskwrite.set_subtask_state(self.md, self.root, index=index, state="done", expect_text=text)
            self.assertEqual(str(cm.exception), CHANGED)
        with self.assertRaises(TaskWriteError):
            taskwrite.set_subtask_state(self.md, self.root, index=0, state="finished", expect_text="調べる")
        self.assertEqual(self.md.read_text(encoding="utf-8"), self.TEXT)

    def test_adds_one_line_at_the_end_of_the_section(self):
        st = self.md.stat()
        taskwrite.add_subtask(self.md, self.root, text="  確かめる  ", expect_mtime=st.st_mtime,
                              expect_size=st.st_size)
        self.assertEqual(self.md.read_text(encoding="utf-8"),
                         self.TEXT.replace("- [/] 作る\n", "- [/] 作る\n- [ ] 確かめる\n"))

    def test_adds_the_section_when_missing(self):
        self.md.write_text("# x\n\n## 目的\nやる\n\n## 現在地\nここ\n", encoding="utf-8")
        taskwrite.add_subtask(self.md, self.root, text="調べる")
        self.assertEqual(self.md.read_text(encoding="utf-8"),
                         "# x\n\n## 目的\nやる\n\n## サブタスク\n- [ ] 調べる\n\n## 現在地\nここ\n")

    def test_edits_and_removes_one_line(self):
        st = self.md.stat()
        taskwrite.set_subtask_text(self.md, self.root, index=0, text=" 調べ直す ", expect_text="調べる",
                                   expect_mtime=st.st_mtime, expect_size=st.st_size)
        edited = self.TEXT.replace("- [ ] 調べる", "- [ ] 調べ直す")
        self.assertEqual(self.md.read_text(encoding="utf-8"), edited)
        with self.assertRaises(TaskWriteError) as cm:  # 古い時刻と大きさ
            taskwrite.remove_subtask(self.md, self.root, index=0, expect_text="調べ直す", expect_mtime=st.st_mtime,
                                     expect_size=st.st_size)
        self.assertEqual(str(cm.exception), CHANGED)
        taskwrite.remove_subtask(self.md, self.root, index=1, expect_text="作る")
        self.assertEqual(self.md.read_text(encoding="utf-8"), edited.replace("- [/] 作る\n", ""))

    def test_edit_and_remove_say_why_they_refuse(self):
        long = "あ" * 400
        self.md.write_text("## サブタスク\n- 箱なし\n  補足\n- [ ] %s\n" % long, encoding="utf-8")
        before = self.md.read_bytes()
        for call, message in (
                (lambda: taskwrite.remove_subtask(self.md, self.root, index=0, expect_text="箱なし"),
                 taskwrite.SUBTASK_HAS_NOTES),
                (lambda: taskwrite.set_subtask_text(self.md, self.root, index=0, text="[x] 済み", expect_text="箱なし"),
                 taskwrite.BAD_SUBTASK_TEXT),
                (lambda: taskwrite.set_subtask_text(self.md, self.root, index=0, text="a\nb", expect_text="箱なし"),
                 "サブタスクに改行や制御文字は使えません"),
                (lambda: taskwrite.set_subtask_text(self.md, self.root, index=0, text="い" * 301, expect_text="箱なし"),
                 "サブタスクは 300 字までにしてください"),
                (lambda: taskwrite.set_subtask_text(self.md, self.root, index=1, text=long + "い", expect_text=long),
                 "サブタスクは 400 字までにしてください")):
            with self.subTest(message=message), self.assertRaises(TaskWriteError) as cm:
                call()
            self.assertEqual(str(cm.exception), message)
        self.assertEqual(self.md.read_bytes(), before)
        # もう上限より長い文は、今の長さまでなら直せる
        taskwrite.set_subtask_text(self.md, self.root, index=1, text="い" * 400, expect_text=long)
        self.assertIn("い" * 400, self.md.read_text(encoding="utf-8"))

    def test_undo_brings_back_every_byte(self):
        raw = "\ufeff---\r\nstage: 実装\r\n---\r\n## サブタスク\r\n-  [ ] 調べる  \r\n".encode("utf-8")
        for write in (lambda: set_fields(self.md, self.root, {"stage": "完了"}),
                      lambda: set_waiting(self.md, self.root, waiting=True, reason="返事"),
                      lambda: taskwrite.add_subtask(self.md, self.root, text="作る"),
                      lambda: taskwrite.set_subtask_state(self.md, self.root, index=0, state="done", expect_text="調べる"),
                      lambda: taskwrite.remove_subtask(self.md, self.root, index=0, expect_text="調べる")):
            self.md.write_bytes(raw)
            os.chmod(self.md, 0o640)
            edit = write()
            self.assertEqual((edit.before, edit.after, edit.mtime),
                             (raw, self.md.read_bytes(), self.md.stat().st_mtime))
            self.assertNotEqual(edit.before, edit.after)
            taskwrite.undo_edit(self.md, self.root, edit)
            self.assertEqual(self.md.read_bytes(), raw)
            self.assertEqual(stat.S_IMODE(self.md.stat().st_mode), 0o640)

    def test_undo_never_drops_what_was_written_later(self):
        edit = taskwrite.add_subtask(self.md, self.root, text="確かめる")
        with open(self.md, "a", encoding="utf-8") as f:
            f.write("Claude が書き足した\n")
        later = self.md.read_bytes()
        with self.assertRaises(TaskWriteError) as cm:
            taskwrite.undo_edit(self.md, self.root, edit)
        self.assertEqual(str(cm.exception), taskwrite.UNDO_STALE)
        self.assertEqual(self.md.read_bytes(), later)
        # 時刻が同じでも中身が違えば戻さない。中身が同じでも、時刻が違えば（書き直されていれば）戻さない
        os.utime(self.md, (edit.mtime, edit.mtime))
        with self.assertRaises(TaskWriteError):
            taskwrite.undo_edit(self.md, self.root, edit)
        self.md.write_bytes(edit.after)
        os.utime(self.md, (edit.mtime + 5, edit.mtime + 5))
        with self.assertRaises(TaskWriteError):
            taskwrite.undo_edit(self.md, self.root, edit)
        with self.assertRaises(TaskWriteError):  # 置き場所の外
            taskwrite.undo_edit(self.base / "task.md", self.root, edit)

    def test_rejects_empty_long_and_multiline_text(self):
        for text, message in (("  ", "サブタスクの文を入れてください"), ("a\nb", "サブタスクに改行や制御文字は使えません"),
                              ("a\tb", "サブタスクに改行や制御文字は使えません"),
                              ("あ" * 301, "サブタスクは 300 字までにしてください")):
            with self.subTest(text=text[:5]), self.assertRaises(TaskWriteError) as cm:
                taskwrite.add_subtask(self.md, self.root, text=text)
            self.assertEqual(str(cm.exception), message)
        taskwrite.add_subtask(self.md, self.root, text="あ" * 300)  # 300字までは書ける
        self.assertIn("- [ ] " + "あ" * 300 + "\n", self.md.read_text(encoding="utf-8"))

    def test_only_inside_the_tasks_root(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "task.md").write_text(self.TEXT, encoding="utf-8")
        (self.root / "2026-11-22-link").symlink_to(outside)
        with self.assertRaises(TaskWriteError):
            taskwrite.add_subtask(self.root / "2026-11-22-link" / "task.md", self.root, text="a")
        self.assertEqual((outside / "task.md").read_text(encoding="utf-8"), self.TEXT)


class SettingsTest(_TmpCase):
    def setUp(self):
        super().setUp()
        self.root.mkdir()
        (self.base / "app").mkdir()
        (self.base / "w").mkdir()
        self.ws = self.base / "w" / "a.code-workspace"
        self.ws.write_text('{"folders": [{"path": "../app"}]}', encoding="utf-8")

    def task_md(self, text=TEMPLATE):
        d = self.root / "2026-11-22-x"
        d.mkdir(exist_ok=True)
        md = d / "task.md"
        md.write_bytes(text.encode("utf-8"))
        return md

    def update(self, md, **kw):
        values = dict(title="ログインの期限", ticket="#123", repo="/Users/me/dev/web-app", workspace="",
                      home=str(self.base))
        values.update(kw)
        return update_settings(md, self.root, **values)

    def test_only_changed_lines_are_written(self):
        md = self.task_md()
        self.assertTrue(self.update(md, title="新しい題"))
        self.assertEqual(md.read_text(encoding="utf-8"),
                         TEMPLATE.replace("title: ログインの期限", "title: 新しい題").replace("# ログインの期限", "# 新しい題"))

    def test_nothing_changed_writes_nothing(self):
        md = self.task_md()
        before = md.stat().st_mtime_ns
        self.assertFalse(self.update(md))
        self.assertEqual(md.stat().st_mtime_ns, before)
        self.assertEqual(md.read_text(encoding="utf-8"), TEMPLATE)

    def test_heading_is_kept_when_it_differs(self):
        text = TEMPLATE.replace("# ログインの期限\n", "# 別の見出し\n")
        md = self.task_md(text)
        self.assertTrue(self.update(md, title="新しい題"))
        self.assertEqual(md.read_text(encoding="utf-8"), text.replace("title: ログインの期限", "title: 新しい題"))

    def test_heading_follows_the_card_title_without_a_frontmatter_title(self):
        text = "---\nstage: 調査\n---\n```\n# 囲みの中\n```\n# 見出し\n本文\n"
        md = self.task_md(text)
        self.update(md, title="見出し", ticket="", repo="")  # 題は変わらないので見出しも同じ
        self.assertIn("# 見出し\n", md.read_text(encoding="utf-8"))
        self.update(md, title="変えた", ticket="", repo="")
        out = md.read_text(encoding="utf-8")
        self.assertIn("```\n# 囲みの中\n```\n# 変えた\n本文\n", out)

    def test_unclosed_fence_before_heading_leaves_it(self):
        text = TEMPLATE.replace("# ログインの期限\n", "```\n# ログインの期限\n")
        md = self.task_md(text)
        self.assertTrue(self.update(md, title="新しい題"))
        self.assertEqual(md.read_text(encoding="utf-8"), text.replace("title: ログインの期限", "title: 新しい題"))

    def test_replace_heading_keeps_bom_and_line_endings(self):
        text = "﻿---\r\ntitle: a\r\n---\r\n# a\r\n本文\r\n"
        self.assertEqual(replace_heading(text, "a", "b"), text.replace("# a", "# b"))
        self.assertEqual(replace_heading("# a\n# a\n", "a", "b"), "# b\n# a\n")
        self.assertEqual(replace_heading("# x\n", "a", "b"), "# x\n")

    def test_several_tickets(self):
        md = self.task_md()
        self.assertTrue(self.update(md, ticket="123, 456"))
        text = md.read_text(encoding="utf-8")
        self.assertIn('ticket: "#123, #456"\n', text)
        self.assertEqual(parse_task_md(text).ticket, "#123, #456")
        self.assertFalse(self.update(md, ticket="#123、#456"))  # 同じ並びなら書かない
        hand = self.task_md(TEMPLATE.replace('ticket: "#123"', 'ticket: "#123、#456"'))
        before = hand.read_bytes()
        self.assertFalse(self.update(hand, ticket="#123、#456"))  # 触っていないフォームは書かない
        self.assertEqual(hand.read_bytes(), before)

    def test_ticket_and_repo_and_workspace(self):
        md = self.task_md()
        self.update(md, ticket="１２３４", repo="/r/other")
        text = md.read_text(encoding="utf-8")
        self.assertIn('ticket: "#1234"\n', text)
        self.assertIn("repo: /r/other\n", text)
        self.assertNotIn("workspace:", text)
        self.update(md, ticket="#123", repo="/r/other", workspace="~/w/a.code-workspace")
        text = md.read_text(encoding="utf-8")
        self.assertIn("workspace: %s\n" % self.ws, text)
        self.assertEqual(parse_task_md(text).workspace, str(self.ws))
        self.update(md, ticket="", repo="/r/other", workspace="")
        text = md.read_text(encoding="utf-8")
        self.assertIn("\nworkspace:\n", text)
        self.assertIn("ticket:\n", text)
        self.assertIsNone(parse_task_md(text).ticket)

    def test_bad_workspace_is_refused(self):
        md = self.task_md()
        before = md.read_bytes()
        (self.base / "w" / "plain.txt").write_text("{}", encoding="utf-8")
        (self.base / "w" / "none.code-workspace").write_text('{"folders": [{"path": "../nope"}]}', encoding="utf-8")
        for bad in ("~/w/plain.txt", "~/w/missing.code-workspace", "~/w/none.code-workspace", "w/a.code-workspace",
                    str(self.base / "w")):
            with self.assertRaises(TaskWriteError, msg=bad) as cm:
                self.update(md, title="新しい題", workspace=bad)
            self.assertTrue(str(cm.exception).startswith(BAD_WORKSPACE % ""), str(cm.exception))
            self.assertEqual(md.read_bytes(), before)
        self.assertIsNone(normalize_workspace("  ", home=str(self.base)))

    def test_untouched_save_with_unnormalized_values_writes_nothing(self):
        text = (TEMPLATE.replace("title: ログインの期限", "title: ログインの  期限").replace("repo:", "workspace: ~/w/a.code-workspace\nrepo:"))
        md = self.task_md(text)
        before = md.stat().st_mtime_ns
        self.assertFalse(self.update(md, title="ログインの 期限", workspace="~/w/a.code-workspace"))
        self.assertFalse(self.update(md, title="ログインの 期限", workspace=str(self.ws)))
        self.assertEqual(md.stat().st_mtime_ns, before)
        self.assertEqual(md.read_text(encoding="utf-8"), text)

    def test_untouched_save_without_a_title_line_writes_nothing(self):
        text = TEMPLATE.replace("title: ログインの期限\n", "")
        md = self.task_md(text)
        self.assertFalse(self.update(md))
        self.assertEqual(md.read_text(encoding="utf-8"), text)

    def test_deleted_workspace_does_not_block_other_fields(self):
        text = TEMPLATE.replace("repo:", "workspace: %s\nrepo:" % self.ws)
        md = self.task_md(text)
        self.ws.unlink()
        self.assertTrue(self.update(md, ticket="#999", workspace=str(self.ws)))
        out = md.read_text(encoding="utf-8")
        self.assertIn('ticket: "#999"\n', out)
        self.assertIn("workspace: %s\n" % self.ws, out)
        self.assertEqual(out, text.replace('ticket: "#123"', 'ticket: "#999"'))

    def test_settings_refuse_a_stale_form(self):
        md = self.task_md()
        st = md.stat()
        before = md.read_bytes()
        with self.assertRaises(TaskWriteError) as cm:
            self.update(md, title="新しい題", expect_mtime=st.st_mtime + 1, expect_size=st.st_size)
        self.assertEqual(str(cm.exception), CHANGED)
        with self.assertRaises(TaskWriteError) as cm:
            self.update(md, title="新しい題", expect_mtime=st.st_mtime, expect_size=st.st_size + 1)
        self.assertEqual(str(cm.exception), CHANGED)
        self.assertEqual(md.read_bytes(), before)
        self.assertTrue(self.update(md, title="新しい題", expect_mtime=st.st_mtime, expect_size=st.st_size))

    def test_control_characters_are_refused(self):
        md = self.task_md()
        before = md.read_bytes()
        for field, value in (("title", "題\x07"), ("repo", "/r\n/x"), ("ticket", "#1\x00"), ("title", "a\nb")):
            with self.assertRaises(TaskWriteError, msg=field):
                self.update(md, **{field: value})
        with self.assertRaises(TaskWriteError) as cm:
            self.update(md, title="  ")
        self.assertEqual(str(cm.exception), "題を入れてください")
        self.assertEqual(md.read_bytes(), before)

    def test_line_separators_are_refused(self):
        md = self.task_md()
        before = md.read_bytes()
        for sep in ("\u2028", "\u2029", "\x85"):
            d = self.base / ("w stage: 完了 ---%s z" % sep)
            d.mkdir()
            ws = d / "a.code-workspace"
            ws.write_text('{"folders": [{"path": "%s"}]}' % self.base, encoding="utf-8")
            with self.assertRaises(TaskWriteError, msg=repr(sep)):
                self.update(md, workspace=str(ws))
            for field in ("title", "ticket", "repo"):
                with self.assertRaises(TaskWriteError, msg=field):
                    self.update(md, **{field: "a%sb" % sep})
            with self.assertRaises(TaskWriteError):
                set_fields(md, self.root, {"repo": "a%sb" % sep})
        self.assertEqual(md.read_bytes(), before)

    def test_only_allowed_keys_are_settable(self):
        md = self.task_md()
        set_fields(md, self.root, {"title": "x", "workspace": "/a.code-workspace"})
        with self.assertRaises(TaskWriteError):
            set_fields(md, self.root, {"branch": "x"})


class WaitingTest(_TmpCase):
    def setUp(self):
        super().setUp()
        self.root.mkdir()

    def task_md(self, text=TEMPLATE):
        d = self.root / "2026-11-22-x"
        d.mkdir(exist_ok=True)
        md = d / "task.md"
        md.write_bytes(text.encode("utf-8"))
        return md

    def test_waiting_with_a_reason(self):
        md = self.task_md()
        set_waiting(md, self.root, waiting=True, reason="山田さんの返事\n- API の仕様")
        text = md.read_text(encoding="utf-8")
        parsed = parse_task_md(text)
        self.assertTrue(parsed.waiting)
        self.assertEqual(parsed.sections["待っていること"], "山田さんの返事\n- API の仕様")
        self.assertEqual(text[text.index("## 決めたこと"):], TEMPLATE[TEMPLATE.index("## 決めたこと"):])
        self.assertEqual(text[:text.index("waiting:")], TEMPLATE[:TEMPLATE.index("waiting:")])
        self.assertIn("## 次の一手\n\n## 待っていること\n山田さんの返事\n- API の仕様\n\n## 決めたこと", text)

    def test_unwaiting_writes_the_edited_text(self):
        md = self.task_md()
        set_waiting(md, self.root, waiting=True, reason="返事")
        set_waiting(md, self.root, waiting=False, reason="")
        parsed = parse_task_md(md.read_text(encoding="utf-8"))
        self.assertFalse(parsed.waiting)
        self.assertEqual(parsed.sections["待っていること"], "なし")
        set_waiting(md, self.root, waiting=False, reason="CI の結果")
        self.assertEqual(parse_task_md(md.read_text(encoding="utf-8")).sections["待っていること"], "CI の結果")

    def test_reason_none_leaves_the_section_alone(self):
        md = self.task_md()
        set_waiting(md, self.root, waiting=True, reason=None)
        self.assertEqual(md.read_text(encoding="utf-8"), TEMPLATE.replace("waiting: false", "waiting: true"))

    def test_reason_lines_starting_with_a_ticket_are_kept(self):
        md = self.task_md()
        set_waiting(md, self.root, waiting=True, reason="#123 の返事待ち")
        self.assertEqual(parse_task_md(md.read_text(encoding="utf-8")).sections["待っていること"], "#123 の返事待ち")
        before = md.read_bytes()
        for bad in ("## 次", "# 題", "   ### x", "```", "~~~", "返事\n## 次\nあと"):
            with self.assertRaises(TaskWriteError, msg=bad) as cm:
                set_waiting(md, self.root, waiting=True, reason=bad)
            self.assertTrue(str(cm.exception).startswith(BAD_SECTION_LINE % ""), str(cm.exception))
            self.assertEqual(md.read_bytes(), before)

    def test_section_text(self):
        self.assertEqual(section_text(" \r\n\n  "), "なし")
        self.assertEqual(section_text("\n a  \r\nb\t\n\n"), " a\nb")

    def test_section_inside_a_fence_is_not_touched(self):
        text = TEMPLATE.replace("## 決めたこと\n", "## 決めたこと\n```\n## 待っていること\n偽物\n```\n")
        md = self.task_md(text)
        set_waiting(md, self.root, waiting=True, reason="本物")
        new = md.read_text(encoding="utf-8")
        self.assertIn("```\n## 待っていること\n偽物\n```\n", new)
        self.assertIn("## 待っていること\n本物\n\n## 決めたこと", new)
        self.assertEqual(parse_task_md(new).sections["待っていること"], "本物")

    def test_missing_section_is_added_before_decisions(self):
        text = TEMPLATE.replace("## 待っていること\nなし\n\n", "")
        md = self.task_md(text)
        set_waiting(md, self.root, waiting=True, reason="返事")
        self.assertIn("## 次の一手\n\n## 待っていること\n返事\n\n## 決めたこと\n", md.read_text(encoding="utf-8"))
        bare = self.task_md("---\nwaiting: false\n---\n# 題\n\n## 目的\nx")
        set_waiting(bare, self.root, waiting=True, reason="返事")
        self.assertEqual(bare.read_text(encoding="utf-8"),
                         "---\nwaiting: true\n---\n# 題\n\n## 目的\nx\n\n## 待っていること\n返事\n")

    def test_last_section_has_no_trailing_blank_line(self):
        md = self.task_md("---\nwaiting: false\n---\n## 待っていること\nなし\n")
        set_waiting(md, self.root, waiting=True, reason="返事")
        self.assertEqual(md.read_text(encoding="utf-8"), "---\nwaiting: true\n---\n## 待っていること\n返事\n")

    def test_crlf_and_bom_are_kept(self):
        md = self.task_md("\ufeff" + TEMPLATE.replace("\n", "\r\n"))
        set_waiting(md, self.root, waiting=True, reason="返事\n二行目")
        raw = md.read_bytes().decode("utf-8")
        self.assertTrue(raw.startswith("\ufeff---\r\n"))
        self.assertNotRegex(raw, r"(?<!\r)\n")
        self.assertIn("## 待っていること\r\n返事\r\n二行目\r\n\r\n## 決めたこと", raw)
        self.assertEqual(parse_task_md(raw).sections["待っていること"], "返事\n二行目")

    def test_lines_that_parse_as_headings_are_refused(self):
        md = self.task_md()
        before = md.read_bytes()
        for bad in ("返事\n##\u3000決めたこと\n偽の決定", "A\n#\u3000B\nC", "返事\u2028## 決めたこと\n偽", "x\x0c# 題"):
            with self.assertRaises(TaskWriteError, msg=repr(bad)) as cm:
                set_waiting(md, self.root, waiting=True, reason=bad)
            self.assertTrue(str(cm.exception).startswith(BAD_SECTION_LINE % ""), str(cm.exception))
            self.assertEqual(md.read_bytes(), before)

    def test_unclosed_fence_refuses_and_writes_nothing(self):
        for text in (TEMPLATE.replace("## 待っていること\nなし\n", "## 待っていること\n```\n"),
                     TEMPLATE.replace("## 現在地\n", "## 現在地\n```\n")):
            md = self.task_md(text)
            before = md.read_bytes()
            with self.assertRaises(TaskWriteError) as cm:
                set_waiting(md, self.root, waiting=True, reason="なし")
            self.assertIn("コードの囲みが閉じていません", str(cm.exception))
            self.assertEqual(md.read_bytes(), before)

    def test_section_span_follows_splitlines(self):
        md = self.task_md(TEMPLATE.replace("## 決めたこと\n", "古い\u2028## 決めたこと\n中身\n"))
        set_waiting(md, self.root, waiting=True, reason="返事")
        parsed = parse_task_md(md.read_text(encoding="utf-8"))
        self.assertEqual(parsed.sections["待っていること"], "返事")
        self.assertEqual(parsed.sections["決めたこと"], "中身")

    def test_waiting_reason_refuses_a_stale_card(self):
        md = self.task_md()
        st = md.stat()
        before = md.read_bytes()
        for kw in ({"expect_mtime": st.st_mtime - 10, "expect_size": st.st_size},
                   {"expect_mtime": st.st_mtime, "expect_size": st.st_size + 1}):
            with self.assertRaises(TaskWriteError) as cm:
                set_waiting(md, self.root, waiting=True, reason="返事", **kw)
            self.assertEqual(str(cm.exception), CHANGED)
            self.assertEqual(md.read_bytes(), before)


class CopyTest(_TmpCase):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "2026-11-20-a"
        self.folder.mkdir(parents=True)
        (self.folder / "task.md").write_text("# a\n", encoding="utf-8")
        self.outside = self.base / "repo" / "docs"
        self.outside.mkdir(parents=True)
        self.src = self.outside / "README.md"
        self.src.write_text("元の中身\n", encoding="utf-8")
        os.utime(str(self.src), (1_000_000, 1_000_000))

    def copy(self, source=None, task_dir=None, **kw):
        return copy_into_task(str(task_dir or self.folder), self.root, str(source or self.src), **kw)

    def test_copy_into_the_task_folder(self):
        dest = self.copy()
        self.assertEqual(dest, str(self.folder / "README.md"))
        self.assertEqual((self.folder / "README.md").read_text(encoding="utf-8"), "元の中身\n")
        self.assertEqual(self.src.read_text(encoding="utf-8"), "元の中身\n")
        self.assertEqual(self.src.stat().st_mtime, 1_000_000)

    def test_copy_never_overwrites(self):
        (self.folder / "README.md").write_text("もとからある\n", encoding="utf-8")
        self.assertEqual(self.copy(), str(self.folder / "README-2.md"))
        self.assertEqual(self.copy(), str(self.folder / "README-3.md"))
        self.assertEqual((self.folder / "README.md").read_text(encoding="utf-8"), "もとからある\n")
        self.assertEqual((self.folder / "README-3.md").read_text(encoding="utf-8"), "元の中身\n")

    def test_copy_never_follows_a_symlink_at_the_destination(self):
        target = self.base / "victim.md"
        target.write_text("守る\n", encoding="utf-8")
        os.symlink(str(target), str(self.folder / "README.md"))
        self.assertEqual(self.copy(), str(self.folder / "README-2.md"))
        self.assertEqual(target.read_text(encoding="utf-8"), "守る\n")

    def test_copy_is_named_after_the_path_as_given(self):
        link = self.outside / "alias.md"
        os.symlink(str(self.src), str(link))
        dest = self.copy(link)
        self.assertEqual(dest, str(self.folder / "alias.md"))
        self.assertEqual((self.folder / "alias.md").read_text(encoding="utf-8"), "元の中身\n")

    def test_copy_refuses_an_underscore_folder(self):
        (self.root / "_x").mkdir()
        with self.assertRaises(TaskWriteError) as cm:
            self.copy(task_dir=self.root / "_x")
        self.assertEqual(str(cm.exception), NOT_A_COPY_TARGET % (self.root / "_x"))

    def test_copy_without_extension(self):
        src = self.outside / "Makefile"
        src.write_text("all:\n", encoding="utf-8")
        self.copy(src)
        self.assertEqual(self.copy(src), str(self.folder / "Makefile-2"))

    def test_copy_refusals(self):
        (self.root / "shared").mkdir()
        inside = self.folder / "notes.md"
        inside.write_text("x\n", encoding="utf-8")
        link = self.base / "dirlink"
        os.symlink(str(self.outside), str(link))
        for source, task_dir, message in (
                (self.outside, None, NOT_A_FILE % self.outside),
                (self.base / "nothing.md", None, NOT_A_FILE % (self.base / "nothing.md")),
                (link, None, NOT_A_FILE % link),
                (inside, None, ALREADY_IN_TASK),
                (self.src, self.root / "shared", NOT_A_COPY_TARGET % (self.root / "shared")),
                (self.src, self.base / "repo", NOT_A_COPY_TARGET % (self.base / "repo"))):
            with self.assertRaises(TaskWriteError, msg=str(source)) as cm:
                self.copy(source, task_dir)
            self.assertEqual(str(cm.exception), message)
        self.assertEqual(sorted(os.listdir(str(self.folder))), ["notes.md", "task.md"])
        self.assertEqual(sorted(os.listdir(str(self.root / "shared"))), [])

    def test_a_link_into_the_task_folder_is_already_there(self):
        link = self.base / "link.md"
        os.symlink(str(self.folder / "task.md"), str(link))
        with self.assertRaises(TaskWriteError) as cm:
            self.copy(link)
        self.assertEqual(str(cm.exception), ALREADY_IN_TASK)

    def test_blocked_source_read_points_to_the_privacy_setting(self):
        real_open = open

        def blocked(path, *a, **kw):
            if str(path) == os.path.realpath(str(self.src)):
                raise PermissionError(errno.EPERM, "Operation not permitted", str(path))
            return real_open(path, *a, **kw)

        with mock.patch("builtins.open", side_effect=blocked):
            with self.assertRaises(TaskWriteError) as cm:
                self.copy()
        self.assertTrue(str(cm.exception).startswith(CANNOT_COPY % ""), str(cm.exception))
        self.assertIn(PRIVACY_HINT, str(cm.exception))
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["task.md"])

    def test_copy_failure_removes_the_partial_file(self):
        with mock.patch("tsuzuki.taskwrite.shutil.copyfileobj", side_effect=OSError(28, "No space left")):
            with self.assertRaises(TaskWriteError) as cm:
                self.copy()
        self.assertIn(CANNOT_COPY % "", str(cm.exception))
        self.assertFalse((self.folder / "README.md").exists())

    def test_copy_gives_up_after_999(self):
        real_open = os.open

        def busy(path, flags, mode=0o777):
            if os.path.dirname(path) == str(self.folder):
                raise FileExistsError(17, "exists", path)
            return real_open(path, flags, mode)
        with mock.patch("tsuzuki.taskwrite.os.open", side_effect=busy):
            with self.assertRaises(TaskWriteError) as cm:
                self.copy()
        self.assertEqual(str(cm.exception), CANNOT_COPY % "同じ名前のファイルが多すぎます")

    def test_copy_refuses_the_claude_dir(self):
        with self.assertRaises(TaskWriteError):
            self.copy(claude_dir=self.base)  # 置き場所が Claude Code の設定ディレクトリの中


class RenameTest(_TmpCase):
    def setUp(self):
        super().setUp()
        self.root.mkdir()

    def make_task(self, name):
        d = self.root / name
        d.mkdir()
        (d / "task.md").write_bytes(TEMPLATE.encode("utf-8"))
        return str(d)

    def settings(self, md, **kw):
        values = dict(title="ログインの期限", ticket="#123", repo="/Users/me/dev/web-app", workspace="",
                      home=str(self.base))
        values.update(kw)
        return update_settings(md, self.root, **values)

    def test_renamed_folder_name_keeps_the_date(self):
        self.assertEqual(short_name_of("2026-11-19-serch-page"), "serch-page")
        self.assertEqual(short_name_of("notes"), "notes")
        self.assertEqual(renamed_folder_name("2026-11-19-serch-page", "search page"), "2026-11-19-search-page")
        self.assertEqual(renamed_folder_name("notes", "memo"), "memo")
        with self.assertRaises(TaskWriteError):
            renamed_folder_name("2026-11-19-a", "../x")

    def test_rename_task_moves_only_inside_the_root(self):
        old = self.make_task("2026-11-19-serch")
        new = rename_task(old, self.root, "2026-11-19-search")
        self.assertEqual(new, os.path.join(os.path.realpath(str(self.root)), "2026-11-19-search"))
        self.assertTrue(os.path.isfile(os.path.join(new, "task.md")))
        self.assertFalse(os.path.exists(old))
        self.make_task("2026-11-20-b")
        with self.assertRaises(TaskWriteError) as caught:
            rename_task(new, self.root, "2026-11-20-b")
        self.assertIn("もうあります", str(caught.exception))
        for bad in ("shared", ".x", "a/b"):
            with self.assertRaises(TaskWriteError):
                rename_task(new, self.root, bad)

    def test_rename_task_refuses_a_folder_outside_the_root(self):
        outside = self.base / "2026-11-19-x"
        outside.mkdir()
        with self.assertRaises(TaskWriteError):
            rename_task(str(outside), self.root, "2026-11-19-y")
        self.assertTrue(outside.is_dir())

    def test_helpers_round_trip(self):
        for name in ("2026-11-19-serch-page", "notes", "2026-11-19"):
            with self.subTest(name=name):
                self.assertEqual(renamed_folder_name(name, short_name_of(name)), name)

    def test_rename_refuses_a_dangling_symlink_at_the_target(self):
        old = self.make_task("2026-11-19-serch")
        os.symlink(str(self.base / "nowhere"), str(self.root / "2026-11-19-search"))
        with self.assertRaises(TaskWriteError) as caught:
            rename_task(old, self.root, "2026-11-19-search")
        self.assertIn("もうあります", str(caught.exception))
        self.assertTrue(os.path.isdir(old))

    def test_rename_refuses_commas(self):
        with self.assertRaises(TaskWriteError):
            renamed_folder_name("2026-11-19-a", "a,b")
        old = self.make_task("2026-11-19-a,b")
        with self.assertRaises(TaskWriteError) as caught:
            rename_task(old, self.root, "2026-11-19-c")
        self.assertIn("Finder", str(caught.exception))
        self.assertTrue(os.path.isdir(old))

    def test_rename_refusal_for_a_non_task_folder_says_rename(self):
        outside = self.base / "2026-11-19-x"
        outside.mkdir()
        with self.assertRaises(TaskWriteError) as caught:
            rename_task(str(outside), self.root, "2026-11-19-y")
        self.assertEqual(str(caught.exception), NOT_A_RENAME_TARGET % str(outside))

    def test_rename_task_reports_an_os_error(self):
        old = self.make_task("2026-11-19-serch")
        with mock.patch("os.rename", side_effect=OSError(errno.EACCES, "Permission denied")):
            with self.assertRaises(TaskWriteError) as caught:
                rename_task(old, self.root, "2026-11-19-search")
        self.assertIn("名前を変えられませんでした", str(caught.exception))

    def test_case_only_rename(self):
        old = self.make_task("2026-11-19-Search")
        rename_task(old, self.root, "2026-11-19-search")
        self.assertIn("2026-11-19-search", os.listdir(str(self.root)))
        self.assertNotIn("2026-11-19-Search", os.listdir(str(self.root)))

    def test_update_settings_records_the_former_name(self):
        md = Path(self.make_task("2026-11-19-search")) / "task.md"
        self.assertTrue(self.settings(md, former="2026-11-19-serch"))  # ほかに変わる所はなくても書く
        before = md.stat().st_mtime_ns
        self.assertFalse(self.settings(md, former="2026-11-19-serch"))  # もうあれば書かない
        self.assertEqual(md.stat().st_mtime_ns, before)
        self.assertEqual(parse_task_md(md.read_text(encoding="utf-8")).former_names, ["2026-11-19-serch"])
        self.assertTrue(self.settings(md, former="2026-11-19-sarch"))  # 新しい名前は後ろに足す
        self.assertEqual(parse_task_md(md.read_text(encoding="utf-8")).former_names,
                         ["2026-11-19-serch", "2026-11-19-sarch"])


class TrashTest(_TmpCase):
    def setUp(self):
        super().setUp()
        self.home = str(self.base / "home")
        self.folder = self.root / "2026-11-20-a"
        self.folder.mkdir(parents=True)
        (self.folder / "task.md").write_text("# a\n", encoding="utf-8")
        (self.folder / "a.md").write_text("メモ\n", encoding="utf-8")
        self.trash = self.base / "trash"
        self.trash.mkdir()

    def trash_it(self, name="2026-11-20-a", **kw):
        return trash_task(str(self.root / name), self.root, home=self.home, trash_dir=str(self.trash), **kw)

    def test_trash_moves_the_folder(self):
        moved = self.trash_it()
        self.assertEqual(moved, str(self.trash / "2026-11-20-a"))
        self.assertTrue((self.trash / "2026-11-20-a" / "task.md").is_file())
        self.assertTrue((self.trash / "2026-11-20-a" / "a.md").is_file())
        self.assertFalse(self.folder.exists())

    def test_trash_renames_on_collision(self):
        old = self.trash / "2026-11-20-a"
        old.mkdir()
        (old / "keep.md").write_text("先にあった物\n", encoding="utf-8")
        now = datetime(2026, 11, 24, 9, 5, 7)
        moved = self.trash_it(now=now)
        self.assertEqual(moved, str(self.trash / "2026-11-20-a 09.05.07"))
        self.assertTrue((self.trash / "2026-11-20-a 09.05.07" / "a.md").is_file())
        # 時刻つきの名前もあれば、番号を足す
        self.folder.mkdir()
        (self.folder / "task.md").write_text("# a\n", encoding="utf-8")
        moved = self.trash_it(now=now)
        self.assertEqual(moved, str(self.trash / "2026-11-20-a 09.05.07 2"))
        self.assertEqual(os.listdir(str(old)), ["keep.md"])
        self.assertEqual((old / "keep.md").read_text(encoding="utf-8"), "先にあった物\n")

    def test_trash_refuses_other_folders(self):
        (self.root / "shared").mkdir()
        (self.root / ".hidden").mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        (self.root / "2026-11-22-link").symlink_to(outside)
        nested = self.folder / "inner"
        nested.mkdir()
        for target in (self.root, self.root / "shared", self.root / ".hidden", outside, self.root / "2026-11-22-link",
                       nested):
            with self.subTest(target=str(target)):
                with self.assertRaises(TaskWriteError) as caught:
                    trash_task(str(target), self.root, home=self.home, trash_dir=str(self.trash))
                self.assertTrue(str(caught.exception).startswith(NOT_A_TASK_FOLDER.split("%")[0]))
        self.assertEqual(os.listdir(str(self.trash)), [])
        self.assertTrue(outside.is_dir())
        self.assertTrue(self.folder.is_dir())

    def test_trash_refuses_the_claude_dir(self):
        with self.assertRaises(TaskWriteError):
            self.trash_it(claude_dir=self.base)
        self.assertTrue(self.folder.is_dir())

    def test_trash_without_a_trash_dir(self):
        with mock.patch.object(taskwrite, "find_trash", return_value=None):
            with self.assertRaises(TaskWriteError) as caught:
                trash_task(str(self.folder), self.root, home=self.home)
        self.assertEqual(str(caught.exception), NO_TRASH)
        self.assertTrue(self.folder.is_dir())

    def test_trash_reports_permission_errors(self):
        with mock.patch("os.rename", side_effect=PermissionError(1, "Operation not permitted")):
            with self.assertRaises(TaskWriteError) as caught:
                self.trash_it()
        self.assertEqual(str(caught.exception), CANNOT_TRASH % "Operation not permitted")
        self.assertTrue(self.folder.is_dir())

    def test_trash_one_file(self):
        # タスクのフォルダーの中の1つのファイルだけをゴミ箱へ。名前が重なれば、フォルダーと同じく時刻を足す
        inner = self.folder / "sub"
        inner.mkdir()
        (inner / "a.md").write_text("下のメモ\n", encoding="utf-8")
        moved = trash_task_file(str(self.folder / "a.md"), str(self.folder), self.root, home=self.home,
                                trash_dir=str(self.trash))
        self.assertEqual(moved, str(self.trash / "a.md"))
        now = datetime(2026, 11, 24, 9, 5, 7)
        moved = trash_task_file(str(inner / "a.md"), str(self.folder), self.root, home=self.home,
                                trash_dir=str(self.trash), now=now)
        self.assertEqual(moved, str(self.trash / "a.md 09.05.07"))
        self.assertEqual((self.trash / "a.md").read_text(encoding="utf-8"), "メモ\n")
        self.assertTrue((self.folder / "task.md").is_file())
        self.assertTrue(inner.is_dir())

    def test_trash_one_file_refusals(self):
        # task.md・リンク・フォルダー・フォルダーの外（リンクの先も）・ないファイルは動かさない
        outside = self.base / "outside.txt"
        outside.write_text("外\n", encoding="utf-8")
        (self.folder / "link.txt").symlink_to(outside)
        (self.folder / "sub").mkdir()
        (self.folder / "sub-link").symlink_to(self.base)
        if not (self.folder / "Task.MD").exists():  # 大文字と小文字を区別しないディスクでは task.md と同じ
            (self.folder / "Task.MD").write_text("x\n", encoding="utf-8")
        for target in (self.folder / "task.md", self.folder / "Task.MD", self.folder / "link.txt",
                       self.folder / "sub", outside, self.folder / "sub-link" / "outside.txt",
                       self.folder / "none.bak"):
            with self.subTest(target=str(target)):
                with self.assertRaises(TaskWriteError) as caught:
                    trash_task_file(str(target), str(self.folder), self.root, home=self.home,
                                    trash_dir=str(self.trash))
                self.assertTrue(str(caught.exception).startswith(NOT_A_TASK_FILE.split("%")[0]))
        with self.assertRaises(TaskWriteError):
            trash_task_file(str(self.folder / "a.md"), str(self.root / "shared"), self.root, home=self.home,
                            trash_dir=str(self.trash))
        with self.assertRaises(TaskWriteError):
            trash_task_file(str(self.folder / "a.md"), str(self.folder), self.root, home=self.home,
                            trash_dir=str(self.trash), claude_dir=self.base)
        self.assertEqual(os.listdir(str(self.trash)), [])
        self.assertTrue(outside.is_file())

    def test_find_trash_on_the_home_disk(self):
        home = self.base / "home"
        (home / ".Trash").mkdir(parents=True)
        self.assertEqual(find_trash(str(self.folder), str(home)), str(home / ".Trash"))

    def test_find_trash_on_another_disk(self):
        """path が別のディスクなら、そのディスクの根の .Trashes/<uid>。"""
        home = self.base / "home"
        (home / ".Trash").mkdir(parents=True)
        volume = self.base / "volume"
        (volume / ".Trashes" / str(os.getuid())).mkdir(parents=True)
        (volume / "tasks" / "x").mkdir(parents=True)
        bare = self.base / "bare"
        (bare / "tasks").mkdir(parents=True)
        real_dev = os.stat

        def fake_stat(path, *args, **kw):
            result = real_dev(path, *args, **kw)
            if str(path).startswith((str(volume), str(bare))):
                values = list(result)
                values[2] = 999
                return os.stat_result(values)
            return result

        with mock.patch("os.stat", side_effect=fake_stat):
            self.assertEqual(find_trash(str(volume / "tasks" / "x"), str(home)),
                             str(volume / ".Trashes" / str(os.getuid())))
            self.assertIsNone(find_trash(str(bare / "tasks"), str(home)))


class PlaceReadmeTest(_TmpCase):
    def setUp(self):
        super().setUp()
        self.root.mkdir()

    def test_places_the_text(self):
        path = place_tasks_readme(self.root, "# 決まり\n")
        self.assertEqual(path, self.root / "README.md")
        self.assertEqual(path.read_text(encoding="utf-8"), "# 決まり\n")

    def test_refuses_an_existing_file(self):
        (self.root / "README.md").write_text("自分の決まり\n", encoding="utf-8")
        with self.assertRaises(TaskWriteError) as cm:
            place_tasks_readme(self.root, "new")
        self.assertIn("README.md はもうあります。上書きはしません", str(cm.exception))
        self.assertEqual((self.root / "README.md").read_text(encoding="utf-8"), "自分の決まり\n")

    def test_refuses_a_symlink_and_leaves_its_target(self):
        target = self.base / "elsewhere.md"
        target.write_text("元\n", encoding="utf-8")
        (self.root / "README.md").symlink_to(target)
        with self.assertRaises(TaskWriteError):
            place_tasks_readme(self.root, "new")
        self.assertEqual(target.read_text(encoding="utf-8"), "元\n")

    def test_refuses_a_missing_root(self):
        with self.assertRaises(TaskWriteError) as cm:
            place_tasks_readme(self.base / "none", "x")
        self.assertIn("タスクの置き場所がありません", str(cm.exception))

    def test_refuses_the_claude_dir(self):
        with self.assertRaises(TaskWriteError):
            place_tasks_readme(self.root, "x", claude_dir=self.base)
        self.assertFalse((self.root / "README.md").exists())

    def test_unencodable_text_leaves_no_file(self):
        with self.assertRaises(UnicodeEncodeError):
            place_tasks_readme(self.root, "\ud800")
        self.assertFalse((self.root / "README.md").exists())

    def test_write_failure_leaves_no_file_and_gives_the_hint(self):
        with mock.patch("tsuzuki.taskwrite.os.write", side_effect=PermissionError(errno.EPERM, "Operation not permitted")):
            with self.assertRaises(TaskWriteError) as cm:
                place_tasks_readme(self.root, "x")
        self.assertIn("README.md を置けませんでした", str(cm.exception))
        self.assertIn(WRITE_HINT, str(cm.exception))
        self.assertFalse((self.root / "README.md").exists())


class CliTest(_TmpCase):
    def test_task_new(self):
        ledger = self.base / "ledger"
        claude = self.base / "claude"
        ledger.mkdir()
        claude.mkdir()
        tasks = self.base / "tasks"
        (ledger / "config.json").write_text(json.dumps({"tasks_root": str(tasks)}), encoding="utf-8")
        with allow_system_tmp():
            out = run_cli(["--ledger-dir", str(ledger), "--claude-dir", str(claude), "task", "new", "login",
                           "--title", "ログイン", "--ticket", "123"])
        path = tasks / ("%s-login" % date.today().isoformat()) / "task.md"
        self.assertEqual(out.splitlines(), ["作りました: %s" % path, "@%s" % path])

    def cli_new(self, tasks, *args):
        """設定の tasks_root を tasks にして tsuzuki task new を走らせ、出力を返す。"""
        ledger, claude = self.base / "ledger", self.base / "claude"
        ledger.mkdir(exist_ok=True)
        claude.mkdir(exist_ok=True)
        (ledger / "config.json").write_text(json.dumps({"tasks_root": str(tasks)}), encoding="utf-8")
        with allow_system_tmp():
            return run_cli(["--ledger-dir", str(ledger), "--claude-dir", str(claude), "task", "new"] + list(args))

    def test_task_new_makes_a_relative_repo_absolute(self):
        # --repo の相対パスは今のフォルダーから絶対パスにする（task.md の repo は ~ か絶対パスで読む）
        repo = self.base / "dev" / "app"
        (repo / "sub").mkdir(parents=True)
        tasks = self.base / "tasks"
        old = os.getcwd()
        os.chdir(str(repo))
        self.addCleanup(os.chdir, old)
        today = date.today().isoformat()
        for name, given, written in (("a", ".", str(repo)), ("b", "sub/../sub", str(repo / "sub")),
                                     ("c", "~/dev/app", "~/dev/app"), ("d", str(repo), str(repo))):
            with self.subTest(given=given):
                self.cli_new(tasks, name, "--repo", given)
                text = (tasks / ("%s-%s" % (today, name)) / "task.md").read_text(encoding="utf-8")
                self.assertEqual(parse_task_md(text).repo, written)

    def test_task_new_quotes_a_path_with_a_space(self):
        # @ の行は画面のコピーと同じ形（空白を含むパスは @"…"）
        tasks = self.base / "My Tasks"
        out = self.cli_new(tasks, "login")
        path = tasks / ("%s-login" % date.today().isoformat()) / "task.md"
        self.assertEqual(out.splitlines(), ["作りました: %s" % path, '@"%s"' % path])
