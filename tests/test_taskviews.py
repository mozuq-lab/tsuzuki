"""タスクの一覧とカードのデータ、tsuzuki task list。"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tsuzuki import taskviews
from tsuzuki.subtasks import parse_subtasks
from tsuzuki.taskcurrent import set_current_task
from tsuzuki.taskpins import add_pin
from tsuzuki.taskviews import (DirStat, TaskFileItem, is_cleanup_candidate, link_subtasks, list_tasks, open_task_choices,
                              origin_web_base, read_subtasks, session_tasks, task_counts, task_detail, task_doc_paths,
                              task_lines, task_work_paths, ticket_links)
from tests.fixtures import allow_system_tmp, make_ledger

HOME = "/Users/me"


class TaskViewsTest(unittest.TestCase):
    def setUp(self):
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        self.addCleanup(self._restore_tz)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = os.path.realpath(self._tmp.name)
        self.root = self.tmp + "/tasks"
        os.makedirs(self.root)
        self.conn = make_ledger(Path(self.tmp))
        self.addCleanup(self.conn.close)
        self.n = 0

    def _restore_tz(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def add_task(self, name, *, title=None, stage="チケット", stage_raw=None, waiting=0, sections=None, updated=None,
                 frontmatter_ok=1, repo=None, refs=()):
        self.n += 1
        d = "%s/%s" % (self.root, name)
        os.makedirs(d, exist_ok=True)
        with self.conn:
            self.conn.execute(
                "INSERT INTO tasks(name, path, title, stage, stage_raw, waiting, updated, frontmatter_ok, sections,"
                " repo, refs, md_mtime) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (name, d, title or name, stage, stage_raw, waiting, updated, frontmatter_ok,
                 json.dumps(sections or {}, ensure_ascii=False), repo, json.dumps(list(refs)), 1000000.0 + self.n))
        return d

    def add_session(self, sid, kind="interactive"):
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO sessions(id, transcript_path, kind) VALUES (?, ?, ?)",
                              (sid, "/x/%s.jsonl" % sid, kind))

    def link(self, task, sid, rule, confidence):
        self.add_session(sid)
        with self.conn:
            self.conn.execute("INSERT INTO task_sessions(task, session_id, rule, confidence) VALUES (?, ?, ?, ?)",
                              (task, sid, rule, confidence))

    def add_pr(self, sid, url):
        with self.conn:
            self.conn.execute("INSERT INTO session_prs(session_id, url) VALUES (?, ?)", (sid, url))

    def set_recap(self, sid, recap):
        with self.conn:
            self.conn.execute("UPDATE sessions SET recap = ? WHERE id = ?", (recap, sid))

    def set_end(self, sid, ended):
        with self.conn:
            self.conn.execute("UPDATE sessions SET ended_at = ? WHERE id = ?", (ended, sid))

    def add_prompt(self, sid, ts, text="依頼"):
        """本人の入力（messages の user の行）を足し、最後の依頼にする。"""
        with self.conn:
            seq = self.conn.execute("SELECT COUNT(*) FROM messages WHERE session_id = ?", (sid,)).fetchone()[0]
            self.conn.execute("INSERT INTO messages(session_id, seq, turn, ts, role, text) VALUES (?, ?, ?, ?, 'user', ?)",
                              (sid, seq, seq + 1, ts, text))
            self.conn.execute("UPDATE sessions SET last_prompt = ? WHERE id = ?", (text, sid))

    def set_recap_at(self, sid, recap, at):
        with self.conn:
            self.conn.execute("UPDATE sessions SET recap = ?, recap_at = ? WHERE id = ?", (recap, at, sid))

    def add_doc(self, path, kind="other", title=None, body=None):
        with self.conn:
            self.conn.execute("INSERT INTO documents(path, kind, ext, title, body) VALUES (?, ?, '.md', ?, ?)",
                              (path, kind, title, body))

    def add_doc_link(self, sid, path, rel, ts="2026-11-21T01:00:00Z"):
        with self.conn:
            self.conn.execute("INSERT INTO doc_links(session_id, path, rel, ts) VALUES (?, ?, ?, ?)",
                              (sid, path, rel, ts))

    def detail(self, name):
        return task_detail(self.conn, name, live={}, home=HOME, exclude_dirs=[], ticket_template=None)

    def test_status_and_order(self):
        self.add_task("a", stage="実装")
        self.add_task("b", stage="調整", waiting=1)
        self.add_task("c", stage="完了")
        self.assertEqual([(r.name, r.status) for r in list_tasks(self.conn, live={})],
                         [("b", "waiting"), ("a", "active")])
        self.assertEqual([r.name for r in list_tasks(self.conn, status="done", live={})], ["c"])
        self.assertEqual(len(list_tasks(self.conn, status="all", live={})), 3)
        self.assertEqual(task_counts(self.conn)[0], {"open": 2, "done": 1, "all": 3})

    def test_stage_from_pr_uses_strong_links_only(self):
        self.add_task("a", stage="調査")
        self.link("a", "s1", "wrote", "confirmed")
        self.add_pr("s1", "https://github.com/o/r/pull/12")
        self.add_task("b", stage="調査")
        self.link("b", "s2", "ticket", "weak")
        self.add_pr("s2", "https://github.com/o/r/pull/13")
        self.add_task("c", stage="修正")
        self.link("c", "s3", "wrote", "confirmed")
        self.add_pr("s3", "https://github.com/o/r/pull/14")
        rows = {r.name: r for r in list_tasks(self.conn, status="all", live={})}
        self.assertEqual((rows["a"].stage, rows["a"].stage_from_pr, rows["a"].pr_numbers), ("PR", True, ["12"]))
        self.assertEqual((rows["b"].stage, rows["b"].stage_from_pr), ("調査", False))
        self.assertEqual((rows["c"].stage, rows["c"].stage_label), ("修正", "修正"))

    def test_pr_from_task_md_and_from_the_owner_saying_so(self):
        # task.md の pr の行・本文から拾った PR と、本人の入力で「PR を作った」と言った会話も、PR の根拠にする
        self.add_task("a", stage="実装")
        with self.conn:
            self.conn.execute("UPDATE tasks SET prs = ? WHERE name = 'a'", (json.dumps(["#7", "https://x/o/r/pull/9"]),))
        self.add_task("b", stage="調査")
        self.link("b", "s1", "wrote", "confirmed")
        with self.conn:
            self.conn.execute("INSERT INTO session_pr_said(session_id, ts) VALUES ('s1', '2026-11-21T01:00:00Z')")
        self.add_task("c", stage="調査")
        self.link("c", "s2", "ticket", "weak")
        with self.conn:
            self.conn.execute("INSERT INTO session_pr_said(session_id, ts) VALUES ('s2', '2026-11-21T01:00:00Z')")
        rows = {r.name: r for r in list_tasks(self.conn, status="all", live={})}
        self.assertEqual((rows["a"].stage, rows["a"].stage_from_pr, rows["a"].pr_numbers), ("PR", True, ["7", "9"]))
        self.assertEqual((rows["b"].stage, rows["b"].stage_from_pr, rows["b"].pr_numbers), ("PR", True, []))
        self.assertEqual((rows["c"].stage, rows["c"].stage_from_pr), ("調査", False))  # 推定（弱）は数えない
        self.assertEqual(self.detail("a").prs, ["#7", "https://x/o/r/pull/9"])
        self.assertEqual((self.detail("b").prs, self.detail("b").pr_said), ([], True))

    def test_pr_numbers_from_task_md_become_links_from_origin(self):
        repo = self.tmp + "/repo"
        os.makedirs(repo + "/.git")
        with open(repo + "/.git/config", "w", encoding="utf-8") as f:
            f.write('[remote "origin"]\n\turl = git@github.com:o/r.git\n')
        self.add_task("a", stage="PR", repo=repo)
        self.link("a", "s1", "wrote", "confirmed")
        self.add_pr("s1", "https://github.com/o/r/pull/12")
        with self.conn:
            self.conn.execute("UPDATE tasks SET prs = ? WHERE name = 'a'", (json.dumps(["#12", "#3"]),))
        self.assertEqual(self.detail("a").prs, ["https://github.com/o/r/pull/3", "https://github.com/o/r/pull/12"])

    def test_prompts_after_the_handoff_are_counted(self):
        # updated（地方時の分）＋60秒より後の、確定・推定（強）の会話の本人の入力だけを数える
        self.add_task("a", updated="2026-11-21T10:00")  # 01:00Z（Asia/Tokyo）
        self.link("a", "s1", "wrote", "confirmed")
        self.link("a", "s2", "read_task_md", "strong")
        self.link("a", "s3", "ticket", "weak")
        self.add_prompt("s1", "2026-11-21T01:00:30.000Z")  # 書いた分の中
        self.add_prompt("s1", "2026-11-21T01:01:00.000Z")  # ちょうど＋60秒（後ではない）
        self.add_prompt("s1", "2026-11-21T01:01:01.000Z")
        self.add_prompt("s2", "2026-11-21T02:00:00.000Z")
        self.add_prompt("s3", "2026-11-21T03:00:00.000Z")
        with self.conn:
            self.conn.execute("INSERT INTO messages(session_id, seq, turn, ts, role, text) "
                              "VALUES ('s2', 9, 9, '2026-11-21T02:00:01.000Z', 'assistant', '応答')")
        self.assertEqual(list_tasks(self.conn, live={})[0].after_handoff, 2)

    def test_prompts_after_the_handoff_without_updated_use_the_file_time(self):
        self.add_task("a")
        with self.conn:
            self.conn.execute("UPDATE tasks SET md_mtime = ? WHERE name = 'a'", (1795000000.0,))  # 2026-11-18T11:06:40Z
        self.link("a", "s1", "wrote", "confirmed")
        self.add_prompt("s1", "2026-11-18T11:06:00.000Z")
        self.add_prompt("s1", "2026-11-18T11:08:00.000Z")
        self.assertEqual(list_tasks(self.conn, live={})[0].after_handoff, 1)

    def test_review_stage_is_read_as_pr_without_a_warning(self):
        self.add_task("a", stage="PR", stage_raw="レビュー待ち")
        self.add_task("b", stage="チケット", stage_raw="あとで")
        a, b = self.detail("a"), self.detail("b")
        self.assertEqual((a.row.stage, a.stage_alias), ("PR", "レビュー待ち"))
        self.assertFalse([w for w in a.warnings if "段階" in w])
        self.assertIsNone(b.stage_alias)
        self.assertIn("段階の値を読めません: あとで", b.warnings)

    def test_line2(self):
        self.add_task("a", sections={"次の一手": "\n- 結合テストを通す\n- 次"})
        self.add_task("w", waiting=1, sections={"待っていること": "経理の回答\n二行目"})
        self.add_task("r", sections={})
        self.link("r", "s1", "cwd", "confirmed")
        self.set_recap("s1", "要約の文")
        rows = {r.name: r for r in list_tasks(self.conn, status="all", live={})}
        self.assertEqual((rows["a"].line2_label, rows["a"].line2), ("次の一手", "結合テストを通す"))
        self.assertEqual((rows["w"].line2_label, rows["w"].line2), ("待っていること", "経理の回答"))
        self.assertEqual((rows["r"].line2_label, rows["r"].line2), ("要約", "要約の文"))

    def test_after_and_warnings(self):
        self.add_task("a", updated="2026-11-21T18:40", sections={"現在地": "x"})
        self.link("a", "s1", "cwd", "confirmed")
        self.add_prompt("s1", "2026-11-21T09:59:00Z")
        self.set_end("s1", "2026-11-21T10:00:00Z")
        self.set_recap_at("s1", "その後の要約", "2026-11-21T10:00:00Z")
        self.assertEqual(self.detail("a").after, ("その後の要約", "2026-11-21T10:00:00Z"))
        with self.conn:
            self.conn.execute("DELETE FROM messages")
        self.add_prompt("s1", "2026-11-21T09:00:00Z")
        self.set_end("s1", "2026-11-21T09:00:00Z")
        self.assertIsNone(self.detail("a").after)
        self.add_task("b", stage="チケット", stage_raw="実装中", frontmatter_ok=0, sections={})
        self.assertEqual(self.detail("b").warnings, ["task.md の見出し情報を読めません", "段階の値を読めません: 実装中",
                                                     "task.md に現在地がありません"])

    def test_after_without_current_section(self):
        self.add_task("a", updated="2026-11-21T18:40", sections={})
        self.link("a", "s1", "cwd", "confirmed")
        self.set_end("s1", "2026-11-21T08:00:00Z")
        self.set_recap("s1", "最新の要約")
        d = self.detail("a")
        self.assertEqual(d.after, ("最新の要約", "2026-11-21T08:00:00Z"))
        self.assertIn("task.md に現在地がありません", d.warnings)

    def test_after_ignores_the_handoff_session_itself(self):
        # 引き継ぎのスキルは updated を分までで書き、同じセッションがその後も応答するので、終わりの時刻は updated
        # より後になる。最後の依頼（引き継ぎの依頼）が updated の分のうちなら「その後」ではない
        self.add_task("a", updated="2026-11-22T18:40", sections={"現在地": "引き継いだ所"})
        self.link("a", "s1", "cwd", "confirmed")
        self.add_prompt("s1", "2026-11-22T09:20:00Z", "実装して")
        self.add_prompt("s1", "2026-11-22T09:40:10Z", "引き継ぎを書いて")
        self.set_end("s1", "2026-11-22T09:40:35Z")
        self.assertIsNone(self.detail("a").after)
        # 要約が updated の分より前なら、それも「その後」ではない
        self.set_recap_at("s1", "前の要約", "2026-11-22T09:30:00Z")
        self.assertIsNone(self.detail("a").after)
        # updated の分の後に依頼があれば、その後の会話。要約が古ければ最後の依頼を出す
        self.add_prompt("s1", "2026-11-22T09:45:00Z", "次を頼む")
        self.set_end("s1", "2026-11-22T09:46:00Z")
        self.assertEqual(self.detail("a").after, ("次を頼む", "2026-11-22T09:46:00Z"))
        # 要約が updated の分の後なら、要約を出す
        self.set_recap_at("s1", "新しい要約", "2026-11-22T09:46:00Z")
        self.assertEqual(self.detail("a").after, ("新しい要約", "2026-11-22T09:46:00Z"))

    def test_after_without_prompts_uses_the_start(self):
        # 本人の入力の記録がなければ、セッションの始まりの時刻で決める
        self.add_task("a", updated="2026-11-22T18:40", sections={"現在地": "x"})
        self.link("a", "s1", "cwd", "confirmed")
        self.set_recap("s1", "要約")
        self.set_end("s1", "2026-11-22T10:00:00Z")
        with self.conn:
            self.conn.execute("UPDATE sessions SET started_at = '2026-11-22T09:40:30Z', last_prompt = '最後' "
                              "WHERE id = 's1'")
        self.assertIsNone(self.detail("a").after)
        with self.conn:
            self.conn.execute("UPDATE sessions SET started_at = '2026-11-22T09:50:00Z' WHERE id = 's1'")
        self.assertEqual(self.detail("a").after, ("最後", "2026-11-22T10:00:00Z"))

    def test_default_branches_setting(self):
        self.add_task("a", sections={"現在地": "x"})
        self.link("a", "s1", "cwd", "confirmed")
        with self.conn:
            self.conn.execute("UPDATE sessions SET branch = 'trunk' WHERE id = 's1'")
        self.assertEqual(self.detail("a").branch, "trunk")
        kw = dict(live={}, home=HOME, exclude_dirs=[], ticket_template=None)
        self.assertIsNone(task_detail(self.conn, "a", default_branches=["trunk"], **kw).branch)
        with self.conn:
            self.conn.execute("UPDATE sessions SET branch = 'main' WHERE id = 's1'")
        self.assertEqual(task_detail(self.conn, "a", default_branches=["trunk"], **kw).branch, "main")

    def test_max_depth_setting(self):
        d = self.add_task("a")
        os.makedirs(d + "/sub")
        Path(d, "sub", "deep.md").write_text("x")
        kw = dict(live={}, home=HOME, exclude_dirs=[], ticket_template=None)
        self.assertEqual(len(task_detail(self.conn, "a", **kw).folder_files), 1)
        self.assertEqual(len(task_detail(self.conn, "a", max_depth=1, **kw).folder_files), 0)

    def test_excerpt_skips_front_matter(self):
        with allow_system_tmp():
            d = self.add_task("a")
            Path(d, "task.md").write_text("x")
            body = "---\ntitle: 表紙の題\nstage: 調査\n---\n\n# 表紙の題\n\n## 目的\n最初の段落です。\n"
            self.add_doc(d + "/task.md", "cover", "表紙の題", body)
            d_ = self.detail("a")
        cover = d_.folder_files[0]
        self.assertEqual(cover.rel_path, "task.md")
        self.assertEqual(cover.excerpt, "## 目的 最初の段落です。")

    def test_three_bundles(self):
        with allow_system_tmp():
            d = self.add_task("a", refs=["/r/missing.md"])
            for name in ("task.md", "research-a.md", "shot.png"):
                Path(d, name).write_text("x")
            os.makedirs(self.root + "/shared")
            Path(self.root, "shared", "notes-team.md").write_text("x")
            self.add_doc(d + "/task.md", "cover", "表紙の題")
            self.add_doc(d + "/research-a.md", "research", "調査の題", "# 調査の題\n\n冒頭の段落です。\n続き\n\n次")
            self.add_doc(self.root + "/shared/notes-team.md", "notes")
            self.add_doc("/r/docs/api.md", "readme")
            self.add_doc("/r/docs/other.md", "readme")
            self.link("a", "s1", "cwd", "confirmed")
            self.link("a", "s2", "ticket", "weak")
            self.add_doc_link("s1", self.root + "/shared/notes-team.md", "read")
            self.add_doc_link("s1", "/r/docs/api.md", "read")
            self.add_doc_link("s2", "/r/docs/other.md", "read")
            d_ = self.detail("a")
        self.assertEqual([f.rel_path for f in d_.folder_files], ["task.md", "research-a.md"])
        self.assertEqual([f.kind_label for f in d_.folder_files], ["表紙", "調査"])
        self.assertEqual([f.rel_path for f in d_.work_files], ["shot.png"])
        self.assertEqual(d_.folder_files[1].size, 1)
        self.assertEqual((d_.folder_files[1].title, d_.folder_files[1].excerpt), ("調査の題", "冒頭の段落です。 続き"))
        self.assertEqual([f.path for f in d_.shared_docs], [self.root + "/shared/notes-team.md"])
        self.assertEqual([(f.path, f.missing) for f in d_.other_docs], [("/r/docs/api.md", False),
                                                                        ("/r/missing.md", True)])
        self.assertEqual(d_.other_docs[0].relation, "読んだ")
        self.assertEqual((d_.other_docs[0].size, d_.other_docs[0].mtime), (None, None))  # ディスクにない
        self.assertEqual(sorted(s.confidence for s in d_.sessions), ["confirmed", "weak"])

    def test_folder_files_split_into_documents_and_work_files(self):
        with allow_system_tmp():
            d = self.add_task("a")
            os.makedirs(d + "/sql")
            docs = ["task.md", "research-a.md", "memo.md", "仕様書.pdf", "research-data.csv", "plan.md"]
            work = ["check.sql", "research-queries.sql", "Makefile", "result.csv", "run.txt", "sql/seed users.sql"]
            for name in docs + work:
                Path(d, name).write_text("x")
            self.add_doc(d + "/task.md", "cover", "表紙の題")
            d_ = self.detail("a")
        self.assertEqual(sorted(f.rel_path for f in d_.folder_files), sorted(docs))
        self.assertEqual(sorted(f.rel_path for f in d_.work_files), sorted(work))
        self.assertEqual(d_.work_total, 6)
        sql = next(f for f in d_.work_files if f.rel_path == "check.sql")
        self.assertEqual((sql.ext, sql.size), (".sql", 1))
        self.assertEqual(next(f for f in d_.work_files if f.rel_path == "Makefile").ext, "")

    def test_work_files_group_by_folder_newest_first(self):
        with allow_system_tmp():
            d = self.add_task("a")
            for rel, when in (("b.sql", 100), ("a.sql", 200), ("out/x.json", 300), ("sql/y.sql", 50),
                              ("out/z.json", 10)):
                os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
                Path(d, rel).write_text("x")
                os.utime(os.path.join(d, rel), (when, when))
            d_ = self.detail("a")
        self.assertEqual([f.rel_path for f in d_.work_files], ["a.sql", "b.sql", "out/x.json", "out/z.json", "sql/y.sql"])
        self.assertEqual(d_.work_files[0].mtime, 200.0)

    def test_many_work_files_never_hide_documents(self):
        with allow_system_tmp():
            d = self.add_task("a")
            os.makedirs(d + "/a-out")
            for i in range(320):
                path = os.path.join(d, "a-out", "r%03d.json" % i)
                Path(path).write_text("x")
                os.utime(path, (i, i))
            for name in ("task.md", "research-z.md"):
                Path(d, name).write_text("x")
            kw = dict(live={}, home=HOME, exclude_dirs=[], ticket_template=None)
            d_ = task_detail(self.conn, "a", max_files=400, **kw)
            cut = task_detail(self.conn, "a", max_files=100, **kw)
        self.assertEqual(sorted(f.rel_path for f in d_.folder_files), ["research-z.md", "task.md"])
        self.assertEqual((len(d_.work_files), d_.work_total, d_.folder_cut), (300, 320, False))
        self.assertEqual(d_.work_files[0].rel_path, "a-out/r319.json")
        self.assertTrue(cut.folder_cut)

    def test_work_files_written_by_task_conversations_say_wrote(self):
        with allow_system_tmp():
            d = self.add_task("a")
            for name in ("check.sql", "other.sql"):
                Path(d, name).write_text("x")
            self.link("a", "s1", "cwd", "confirmed")
            self.link("a", "s2", "ticket", "weak")
            self.add_doc_link("s1", d + "/check.sql", "task_file")
            self.add_doc_link("s2", d + "/other.sql", "task_file")
            found = {f.rel_path: f.relation for f in self.detail("a").work_files}
        self.assertEqual(found, {"check.sql": "書いた", "other.sql": None})

    def test_other_docs_know_when_they_were_copied(self):
        with allow_system_tmp():
            d = self.add_task("a")
            src = self.root + "/outside"
            os.makedirs(src)
            for name, body in (("same.md", "abc"), ("diff.md", "abc"), ("none.md", "abc")):
                Path(src, name).write_text(body)
                self.add_doc(src + "/" + name, "readme")
                self.add_doc_link("s1", src + "/" + name, "read")
            Path(d, "same.md").write_text("xyz")  # 中身は違っても、同じ名前で同じ大きさ
            Path(d, "diff.md").write_text("abcd")
            os.makedirs(d + "/none.md.d")
            self.link("a", "s1", "cwd", "confirmed")
            found = {i.path.rsplit("/", 1)[1]: i.copied for i in self.detail("a").other_docs}
        self.assertEqual(found, {"same.md": True, "diff.md": False, "none.md": False})

    def test_shared_and_other_bundles_are_capped(self):
        # 共通の資料とほかの場所の資料は、新しい順に50件まで。全部の数も渡す
        with allow_system_tmp():
            self.add_task("a")
            os.makedirs(self.root + "/shared")
            self.link("a", "s1", "cwd", "confirmed")
            for i in range(53):
                ts = "2026-11-21T%02d:%02d:00Z" % (i // 60, i % 60)
                self.add_doc("/r/docs/o%02d.md" % i, "readme")
                self.add_doc_link("s1", "/r/docs/o%02d.md" % i, "read", ts=ts)
                if i < 51:
                    path = "%s/shared/notes-%02d.md" % (self.root, i)
                    Path(path).write_text("x")
                    self.add_doc(path, "notes")
                    self.add_doc_link("s1", path, "read", ts=ts)
            d = self.detail("a")
        self.assertEqual((len(d.other_docs), d.other_total), (50, 53))
        self.assertEqual((len(d.shared_docs), d.shared_total), (50, 51))
        self.assertEqual(d.other_docs[0].path, "/r/docs/o52.md")
        self.assertEqual(d.other_docs[-1].path, "/r/docs/o03.md")
        self.assertEqual(d.shared_docs[0].path, "%s/shared/notes-50.md" % self.root)

    def pin(self, task, task_dir, path, at):
        add_pin(self.conn, task, task_dir, path, now_iso=at)

    def test_pinned_documents_move_to_their_own_bundle(self):
        with allow_system_tmp():
            d = self.add_task("a")
            os.makedirs(d + "/sub")
            for name in ("task.md", "research-a.md", "sub/notes-b.md", "sub/notes-c.md"):
                Path(d, name).write_text("x")
            self.link("a", "s1", "cwd", "confirmed")
            for i in range(3):
                self.add_doc("/r/docs/o%d.md" % i, "readme", "外の資料 %d" % i)
                self.add_doc_link("s1", "/r/docs/o%d.md" % i, "read", ts="2026-11-21T0%d:00:00Z" % i)
            self.pin("a", d, d + "/sub/notes-b.md", "2026-12-01T00:00:03Z")
            self.pin("a", d, "/r/docs/o1.md", "2026-12-01T00:00:01Z")
            self.pin("a", d, d + "/research-a.md", "2026-12-01T00:00:02Z")
            d_ = self.detail("a")
        # 付けた順に、印の束へ動く。元の束からは消え、数も減る
        self.assertEqual([f.path for f in d_.pinned], ["/r/docs/o1.md", d + "/research-a.md", d + "/sub/notes-b.md"])
        self.assertEqual([f.rel_path for f in d_.folder_files], ["task.md", "sub/notes-c.md"])
        self.assertEqual([f.path for f in d_.other_docs], ["/r/docs/o2.md", "/r/docs/o0.md"])
        self.assertEqual(d_.other_total, 2)
        self.assertEqual(d_.doc_dirs["sub"].count, 1)
        # 印の束でも、元の束と同じ中身（関わり、種類、フォルダーからの相対パス）
        self.assertEqual((d_.pinned[0].relation, d_.pinned[0].title), ("読んだ", "外の資料 1"))
        self.assertEqual((d_.pinned[2].rel_path, d_.pinned[2].kind_label), ("sub/notes-b.md", "メモ"))

    def test_pins_outside_the_list_stay(self):
        with allow_system_tmp():
            d = self.add_task("a")
            Path(d, "task.md").write_text("x")
            outside = self.root + "/outside"
            os.makedirs(outside)
            Path(outside, "kept.md").write_text("abc")
            Path(d, "kept.md").write_text("xyz")  # 同じ名前で同じ大きさ（コピー済み）
            self.add_doc(outside + "/kept.md", "readme", "残る資料")
            # 会話を外したので一覧にない資料と、消えた資料
            self.pin("a", d, outside + "/kept.md", "t1")
            self.pin("a", d, d + "/gone.md", "t2")
            self.pin("a", d, "/r/gone.md", "t3")
            d_ = self.detail("a")
        kept, gone_in, gone_out = d_.pinned
        self.assertEqual((kept.title, kept.missing, kept.relation, kept.copied, kept.size),
                         ("残る資料", False, None, True, 3))
        self.assertEqual((gone_in.rel_path, gone_in.missing), ("gone.md", True))
        self.assertEqual((gone_out.path, gone_out.missing, gone_out.mtime), ("/r/gone.md", True, None))

    def test_pinned_work_files_move_to_their_own_bundle(self):
        with allow_system_tmp():
            d = self.add_task("a")
            for rel, when in (("task.md", 1), ("api/login.http", 5), ("sql/check.sql", 4), ("sql/seed.sql", 3),
                              ("notes.md", 2)):
                os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
                Path(d, rel).write_text("x")
                os.utime(os.path.join(d, rel), (when, when))
            self.pin("a", d, d + "/sql/check.sql", "2026-12-01T00:00:02Z")
            self.pin("a", d, d + "/api/login.http", "2026-12-01T00:00:01Z")
            self.pin("a", d, d + "/gone.sql", "2026-12-01T00:00:03Z")  # 消えた作業用のファイル
            self.pin("a", d, d + "/notes.md", "2026-12-01T00:00:04Z")  # 資料の印のまま
            d_ = self.detail("a")
        # 付けた順に、作業用のファイルの印の束へ動く。下の並びとフォルダーの数からは除く。段の数は印の束（消えた
        # ファイルも）を含めた全部
        self.assertEqual([f.rel_path for f in d_.work_pinned], ["api/login.http", "sql/check.sql", "gone.sql"])
        self.assertEqual([f.missing for f in d_.work_pinned], [False, False, True])
        self.assertEqual(d_.work_pinned[0].ext, ".http")
        self.assertEqual([f.rel_path for f in d_.pinned], ["notes.md"])
        self.assertEqual([f.rel_path for f in d_.work_files], ["sql/seed.sql"])
        self.assertEqual(d_.work_total, 4)
        self.assertEqual(d_.work_dirs, {"sql": DirStat(1, 3.0)})

    def test_work_pins_reach_past_the_cap(self):
        with allow_system_tmp():
            d = self.add_task("a")
            os.makedirs(d + "/out")
            for i in range(320):
                path = os.path.join(d, "out", "r%03d.json" % i)
                Path(path).write_text("x")
                os.utime(path, (i, i))
            self.pin("a", d, d + "/out/r000.json", "t1")  # 一番古い（300件の外）
            d_ = self.detail("a")
            paths = task_work_paths(self.conn, "a", home=HOME, exclude_dirs=[])
        self.assertEqual([f.rel_path for f in d_.work_pinned], ["out/r000.json"])
        self.assertFalse(d_.work_pinned[0].missing)
        self.assertEqual(len(d_.work_files), 300)
        self.assertNotIn(d + "/out/r000.json", [f.path for f in d_.work_files])
        self.assertEqual(d_.work_dirs["out"], DirStat(319, 319.0))
        self.assertEqual(len(paths), 320)
        self.assertIn(d + "/out/r000.json", paths)
        self.assertEqual(task_work_paths(self.conn, "nope", home=HOME, exclude_dirs=[]), set())

    def test_dir_stats_count_nested_files(self):
        with allow_system_tmp():
            d = self.add_task("a")
            for rel, when in (("task.md", 10), ("a/x.md", 100), ("a/b/y.md", 300), ("a/b/z.sql", 200),
                              ("c/w.json", 50)):
                os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
                Path(d, rel).write_text("x")
                os.utime(os.path.join(d, rel), (when, when))
            d_ = self.detail("a")
        self.assertEqual(d_.doc_dirs, {"a": DirStat(2, 300.0), "a/b": DirStat(1, 300.0)})
        self.assertEqual(d_.work_dirs, {"a": DirStat(1, 200.0), "a/b": DirStat(1, 200.0), "c": DirStat(1, 50.0)})

    def test_work_dir_counts_are_before_the_cap(self):
        with allow_system_tmp():
            d = self.add_task("a")
            os.makedirs(d + "/out")
            for i in range(320):
                path = os.path.join(d, "out", "r%03d.json" % i)
                Path(path).write_text("x")
                os.utime(path, (i, i))
            d_ = self.detail("a")
        self.assertEqual(len(d_.work_files), 300)
        self.assertEqual(d_.work_dirs["out"], DirStat(320, 319.0))

    def test_task_doc_paths_covers_every_bundle(self):
        with allow_system_tmp():
            d = self.add_task("a")
            os.makedirs(self.root + "/shared")
            for name in ("task.md", "research-a.md", "check.sql"):
                Path(d, name).write_text("x")
            self.link("a", "s1", "cwd", "confirmed")
            for i in range(55):
                path = "%s/shared/notes-%02d.md" % (self.root, i)
                Path(path).write_text("x")
                self.add_doc(path, "notes")
                self.add_doc_link("s1", path, "read")
            self.add_doc("/r/docs/api.md", "readme")
            self.add_doc_link("s1", "/r/docs/api.md", "read")
            self.pin("a", d, d + "/research-a.md", "t1")
            found = task_doc_paths(self.conn, "a", home=HOME, exclude_dirs=[])
        self.assertIn(d + "/research-a.md", found)  # 印を付けた資料も入る
        self.assertIn(d + "/task.md", found)
        self.assertIn(self.root + "/shared/notes-54.md", found)  # 50件で切る前
        self.assertIn("/r/docs/api.md", found)
        self.assertNotIn(d + "/check.sql", found)  # 作業用のファイルは入らない
        self.assertEqual(len(found), 2 + 55 + 1)
        self.assertEqual(task_doc_paths(self.conn, "nope", home=HOME, exclude_dirs=[]), set())

    def test_sessions_fold_headless_children(self):
        self.add_task("a")
        self.link("a", "p", "cwd", "confirmed")
        self.link("a", "h", "from_child", "strong")
        self.link("a", "o", "cwd", "confirmed")
        self.add_session("p")
        with self.conn:
            self.conn.execute("UPDATE sessions SET kind='headless' WHERE id IN ('h', 'o')")
            self.conn.execute("INSERT INTO relations(src, dst, type, confidence, evidence) VALUES "
                              "('p', 'h', 'child', 'confirmed', 'x')")
        items = {i.row.id: i for i in self.detail("a").sessions}
        self.assertEqual(sorted(items), ["o", "p"])
        self.assertEqual(items["p"].n_children, 1)
        self.assertEqual(items["o"].row.kind, "headless")

    def test_ticket_links(self):
        self.assertEqual(ticket_links("#12", repo=None, template="https://x.example/issues/{n}"),
                         [("#12", "https://x.example/issues/12")])
        self.assertEqual(ticket_links("#12, 13、https://x/i/5, Redmine 7", repo=None, template="https://t/{n}"),
                         [("#12", "https://t/12"), ("#13", "https://t/13"), ("https://x/i/5", "https://x/i/5"),
                          ("Redmine 7", None)])
        self.assertEqual(ticket_links("https://github.com/o/r/issues/5", repo=None, template=None),
                         [("https://github.com/o/r/issues/5", "https://github.com/o/r/issues/5")])
        self.assertEqual(ticket_links(None, repo=None, template=None), [])
        self.assertEqual(ticket_links("#1, #2", repo=None, template=None), [("#1", None), ("#2", None)])
        for i, (origin, base) in enumerate((("git@github.com:o/r.git", "https://github.com/o/r"),
                                            ("https://github.com/o/r.git", "https://github.com/o/r"),
                                            ("ssh://git@ghe.example.com/o/r.git", "https://ghe.example.com/o/r"))):
            repo = "%s/repo%d" % (self.tmp, i)
            os.makedirs(repo + "/.git")
            Path(repo, ".git", "config").write_text('[core]\n\tbare = false\n[remote "origin"]\n\turl = %s\n' % origin)
            self.assertEqual(ticket_links("#12, #13", repo=repo, template=None),
                             [("#12", base + "/issues/12"), ("#13", base + "/issues/13")])
        bare = self.tmp + "/norepo"
        os.makedirs(bare + "/.git")
        Path(bare, ".git", "config").write_text("[core]\n")
        self.assertEqual(ticket_links("#12", repo=bare, template=None), [("#12", None)])

    def test_origin_from_worktree(self):
        main = self.tmp + "/main"
        os.makedirs(main + "/.git/worktrees/w")
        Path(main, ".git", "config").write_text('[remote "origin"]\n\turl = git@github.com:o/r.git\n')
        wt = self.tmp + "/wt"
        os.makedirs(wt)
        Path(wt, ".git").write_text("gitdir: %s/.git/worktrees/w\n" % main)
        self.assertEqual(origin_web_base(wt), "https://github.com/o/r")

    def test_session_tasks_and_choices(self):
        self.add_task("a", title="A の題")
        self.add_task("c", stage="完了")
        self.link("a", "s1", "ticket", "weak")
        self.assertEqual(session_tasks(self.conn, "s1"), [("a", "A の題", "チケット番号", "推定（弱）")])
        self.assertEqual(open_task_choices(self.conn), [("a", "A の題")])
        # セッションに足せるのは、まだ結び付いていない進行中と待ちのタスク
        self.assertEqual(open_task_choices(self.conn, "s1"), [])
        self.add_task("b", title="B の題", waiting=1)
        self.assertEqual(open_task_choices(self.conn, "s1"), [("b", "B の題")])
        self.assertEqual(open_task_choices(self.conn, "s2"), [("b", "B の題"), ("a", "A の題")])

    def test_task_lines(self):
        for name, stage in (("2026-11-20-a", "実装"), ("2026-11-21-c", "完了")):
            os.makedirs("%s/%s" % (self.root, name))
            Path(self.root, name, "task.md").write_text("---\ntitle: %s\nstage: %s\n---\n" % (name[-1].upper(), stage))
        self.assertEqual(task_lines(self.root, include_done=False),
                         ["進行中\t実装・テスト\tA\t%s/2026-11-20-a" % self.root])
        self.assertEqual(len(task_lines(self.root, include_done=True)), 2)

    # サブタスク・目的・今のタスク

    def write_md(self, task_dir, body):
        Path(task_dir, "task.md").write_text("---\ntitle: t\nstage: 実装\n---\n\n" + body, encoding="utf-8")

    def test_rows_carry_the_purpose_the_subtask_progress_and_the_stamp(self):
        d = self.add_task("a", sections={"目的": "- 期限を\n  延ばす\n- 二行目"})
        with self.conn:
            self.conn.execute("UPDATE tasks SET md_size = 321 WHERE name = 'a'")
        self.write_md(d, "## サブタスク\n\n- [x] 調べる\n- [/] 作る\n- [/] 直す\n- [ ] 試す\n- [-] やめた\n")
        self.add_task("b")  # task.md がない
        rows = {r.name: r for r in list_tasks(self.conn, live={})}
        a, b = rows["a"], rows["b"]
        self.assertEqual((a.purpose, a.sub_done, a.sub_total), ("期限を 延ばす - 二行目", 1, 4))
        self.assertEqual([s.state for s in a.subtasks], ["done", "doing", "doing", "todo", "dropped"])
        self.assertEqual((a.md_mtime, a.md_size), (1000001.0, 321))  # 台帳のもの
        st = os.stat(d + "/task.md")  # サブタスクの方は、読んだときのファイルのもの
        self.assertEqual((a.sub_mtime, a.sub_size), (st.st_mtime, st.st_size))
        self.assertEqual((b.purpose, b.sub_done, b.sub_total, b.subtasks, b.sub_mtime, b.sub_size), ("", 0, 0, [], 0.0, 0))
        self.assertEqual(self.detail("a").row.sub_total, 4)

    def test_read_subtasks_remembers_until_the_file_changes(self):
        d = self.add_task("a")
        md = d + "/task.md"
        self.write_md(d, "## サブタスク\n\n- [ ] 一つ目\n")
        first = read_subtasks(md)
        self.assertEqual([s.text for s in first], ["一つ目"])
        self.assertIs(read_subtasks(md), first)  # 同じ時刻と大きさなら読み直さない
        st = os.stat(md)
        self.write_md(d, "## サブタスク\n\n- [ ] 二つ目\n")  # 同じ大きさ。時刻だけを変える
        os.utime(md, ns=(st.st_atime_ns, st.st_mtime_ns + 1000))
        self.assertEqual([s.text for s in read_subtasks(md)], ["二つ目"])
        self.assertEqual(read_subtasks(d + "/none.md"), [])
        with mock.patch.object(taskviews, "SUBTASK_CACHE_MAX", 1), \
                mock.patch.object(taskviews, "_subtask_cache", {"/x/task.md": (0, 0, [])}):
            read_subtasks(md)
            self.assertEqual(list(taskviews._subtask_cache), [md])  # いっぱいなら忘れてから覚える

    def test_the_current_task_is_marked_on_its_row_and_card(self):
        self.add_task("a")
        self.add_task("b")
        set_current_task(self.conn, "a")
        rows = {r.name: r.current for r in list_tasks(self.conn, live={})}
        self.assertEqual(rows, {"a": True, "b": False})
        self.assertEqual((self.detail("a").current, self.detail("b").current), (True, False))
        set_current_task(self.conn, None)
        self.assertFalse(any(r.current for r in list_tasks(self.conn, live={})))

    def test_subtasks_link_to_the_files_on_the_card(self):
        with allow_system_tmp():
            d = self.add_task("a")
            os.makedirs(d + "/notes")
            for name in ("research-a.md", "design-b.md", "plan.md", "notes/plan.md", "data.csv"):
                Path(d, name).write_text("x")
            os.makedirs(self.root + "/shared")
            Path(self.root, "shared", "notes-team.md").write_text("x")
            self.add_doc(self.root + "/shared/notes-team.md", "notes")
            self.add_doc("/r/docs/api.md", "readme")
            self.link("a", "s1", "cwd", "confirmed")
            self.add_doc_link("s1", self.root + "/shared/notes-team.md", "read")
            self.add_doc_link("s1", "/r/docs/api.md", "read")
            self.write_md(d, "## サブタスク\n\n"
                             "- [x] 調べる（research-a.md）\n"
                             "- [/] [設計](design-b.md)をまとめる\n"
                             "  - 補足 @notes/plan.md を見る。data.csv も\n"
                             "- [ ] notes-team.md と /r/docs/api.md を合わせる\n"
                             "- [ ] plan.md を読む\n"
                             "- [ ] [計画](plan.md) と [外](https://example.com/research-a.md)\n")
            d_ = self.detail("a")
        self.assertEqual([[doc.label for doc in v.docs] for v in d_.subtasks],
                         [["research-a.md"], ["design-b.md", "notes/plan.md", "data.csv"],
                          ["notes-team.md", "api.md"], [], ["plan.md"]])
        # 同じ名前のファイルが2つあるので、名前だけの plan.md は結ばない。札はフォルダーからの相対パス
        self.assertEqual(d_.subtasks[1].docs[1].item.path, d + "/notes/plan.md")
        self.assertEqual(d_.subtasks[4].docs[0].item.path, d + "/plan.md")
        files = {f.rel_path: f.subtasks for f in d_.folder_files + d_.work_files}
        self.assertEqual(files["research-a.md"], ["調べる（research-a.md）"])
        self.assertEqual(files["data.csv"], ["[設計](design-b.md)をまとめる"])
        self.assertEqual(files["task.md"], [])
        self.assertEqual(d_.shared_docs[0].subtasks, ["notes-team.md と /r/docs/api.md を合わせる"])

    def test_link_subtasks_reads_home_and_escaped_paths(self):
        item = TaskFileItem(path=HOME + "/docs/仕様 書.md", rel_path="", kind=None, kind_label="", title="",
                            excerpt="", relation=None, doc_id=None, missing=False)
        subs = parse_subtasks("## サブタスク\n\n- [ ] [仕様](~/docs/%E4%BB%95%E6%A7%98%20%E6%9B%B8.md) を見る\n"
                              "- [ ] @\"~/docs/仕様 書.md\" をもう一度\n- [ ] 仕様 書.md\n")
        views = link_subtasks(subs, [item], task_dir=HOME + "/tasks/2026-11-20-a", home=HOME)
        self.assertEqual([[doc.label for doc in v.docs] for v in views], [["仕様 書.md"], ["仕様 書.md"], ["仕様 書.md"]])
        self.assertEqual(len(item.subtasks), 3)


if __name__ == "__main__":
    unittest.main()


class CleanupCandidateTest(unittest.TestCase):
    def test_names(self):
        # 名前（パスの最後）が形に合う、タスクのフォルダーの中のファイル。task.md とフォルダーの外は候補にしない
        task = "/t/2026-11-20-a"
        patterns = ["*.orig", "*.rej", "*.bak", "*.tmp", "*.old", "*~", "*before-*", "*.before.*"]
        for rel, want in (("a.md.orig", True), ("x.rej", True), ("sub/y.bak", True), ("z.tmp", True), ("o.old", True),
                          ("notes.md~", True), ("plan.before-edit.md", True), ("plan.before.md", True),
                          ("before-plan.md", True), ("plan.md", False), ("a.BAK", False), ("bak", False),
                          ("old/plan.md", False), ("task.md", False)):
            with self.subTest(rel=rel):
                self.assertEqual(is_cleanup_candidate(task + "/" + rel, task, patterns), want)
        self.assertFalse(is_cleanup_candidate("/t/2026-11-21-b/x.bak", task, patterns))
        self.assertFalse(is_cleanup_candidate(task, task, ["*"]))
        self.assertFalse(is_cleanup_candidate(task + "/a.bak", task, []))
