"""過去の会話を探すスキル（session-recall）の SQL を、本物の sqlite3 で台帳に流すテスト。
スキルの文の中の sh のブロックを、そのまま（HOME だけを仮の場所にして）実行する。"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tsuzuki.export import template_text
from tsuzuki.store import has_trigram
from tests.fixtures import make_ledger, sid, t

S1, S2, S3 = sid(1), sid(2), sid(3)
TASK = "2026-11-20-a"


def blocks() -> list:
    """スキルの sh のブロック（出てくる順）：ビューを確かめる・immutable で開き直す・探す・会話を見る・タスクを見る。"""
    text = template_text("templates/skills/session-recall/SKILL.md", tasks_root_display="~/tasks")
    return re.findall(r"```sh\n(.*?)```", text, re.S)


@unittest.skipUnless(shutil.which("sqlite3"), "sqlite3 のコマンドがない")
class RecallSkillTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.realpath(tmp.name)
        self.ledger = Path(self.home) / ".tsuzuki"
        self.ledger.mkdir()
        conn = make_ledger(self.ledger)
        self.fts = has_trigram(conn)
        conn.execute("INSERT INTO places(id, path, display) VALUES (1, '/w/app', 'dev/app')")
        for session, title, end in ((S1, "引き継ぎの UI", 10), (S2, None, 20), (S3, "関係ない会話", 30)):
            conn.execute("INSERT INTO sessions(id, transcript_path, kind, place_id, cwd, branch, started_at, ended_at, "
                         "custom_title, first_prompt, last_prompt, n_prompts, recap) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (session, "/x/%s.jsonl" % session, "interactive", 1, "/w/app", "fix/ui", t(0), t(end), title,
                          "最初の依頼", "最後の依頼", 2, "要約" * 150))
        rows = [(S1, 1, t(1), "user", "引き継ぎの UI を直して\n2行目\r\nO'Brien の \"引用\" と 100% の話"),
                (S1, 2, t(2), "assistant", "引き継ぎの画面を直しました。" + "長い文" * 100 + " UI"),
                (S2, 1, t(3), "user", "引き継ぎだけの話"),
                (S3, 1, t(4), "user", "UI だけの話")]
        rows += [(S3, 2 + n, t(5 + n), "assistant", "引き継ぎと UI の話 %d" % n) for n in range(25)]
        conn.executemany("INSERT INTO messages(session_id, seq, turn, ts, role, text) VALUES (?, 0, ?, ?, ?, ?)", rows)
        conn.execute("INSERT INTO tasks(name, path, title, stage, ticket, sections, updated) VALUES (?,?,?,?,?,?,?)",
                     (TASK, "/t/" + TASK, "UI を直す", "実装", "#12",
                      '{"現在地": "単体テストを足した", "次の一手": "結合テストを通す"}', "2026-11-21T09:40"))
        conn.executemany("INSERT INTO task_sessions(task, session_id, rule, confidence) VALUES (?,?,?,?)",
                         [(TASK, S1, "cwd", "confirmed"), (TASK, S2, "ticket", "weak")])
        conn.commit()
        conn.close()

    def run_block(self, block: str) -> subprocess.CompletedProcess:
        env = {"HOME": self.home, "PATH": os.environ.get("PATH", "")}
        return subprocess.run(["sh", "-c", block], env=env, capture_output=True, text=True, timeout=30)

    def table(self, out: str) -> list:
        lines = out.splitlines()
        head = lines[0].split("\t")
        return [dict(zip(head, line.split("\t"))) for line in lines[1:]]

    def test_every_block_reads_only_with_a_heredoc(self):
        found = blocks()
        self.assertEqual(len(found), 5)
        for block in found:
            first = block.splitlines()[0]
            self.assertTrue(first.startswith("sqlite3 -readonly "), first)
            self.assertTrue(first.endswith("<<'SQL'"), first)
            self.assertEqual(block.splitlines()[-1], "SQL")
            self.assertIsNone(re.search(r"\b(INSERT|UPDATE|DELETE|DROP|CREATE|ATTACH|PRAGMA)\b", block, re.I), block)

    def test_views_check(self):
        check, immutable = blocks()[:2]
        out = self.run_block(check)
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        self.assertEqual(out.stdout.split(), ["3", "1" if self.fts else "0"])
        again = self.run_block(immutable)
        self.assertEqual((again.returncode, again.stdout.split()), (0, ["3"]), again.stderr)
        # ビューのない台帳（前の版のまま）では 0 と出る（スキルはここでやめる）
        conn = make_ledger(self.ledger)
        with conn:
            for name in ("recall_turns", "recall_sessions", "recall_tasks"):
                conn.execute("DROP VIEW %s" % name)
        conn.close()
        self.assertEqual(self.run_block(check).stdout.split()[0], "0")

    def test_search(self):
        search = blocks()[2]
        if not self.fts:  # 全文検索の索引がなければ、スキルの言う LIKE の形で
            search = re.sub(r"WHERE t\.id IN \(.*\)\n", "WHERE t.text LIKE '%引き継ぎ%' ESCAPE '\\\\'\n", search)
        out = self.run_block(search)
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        rows = self.table(out.stdout)
        self.assertEqual(len(rows), 20)  # 「引き継ぎ」と「UI」の両方を含むターンは27。新しい順に20件まで
        self.assertEqual([r["ts"] for r in rows], sorted((r["ts"] for r in rows), reverse=True))
        self.assertEqual({r["session_id"] for r in rows}, {S3})
        self.assertEqual(rows[0]["title"], "関係ない会話")
        self.assertEqual((rows[0]["place"], rows[0]["cwd"]), ("dev/app", "/w/app"))
        self.assertTrue(all(len(r["text"]) <= 200 for r in rows))
        # 古い方の一致も、件数を増やせば出る。本文は200字で切り、改行は空白にする
        everything = self.table(self.run_block(search.replace("LIMIT 20", "LIMIT 100")).stdout)
        self.assertEqual(len(everything), 27)
        first, long = everything[-1], everything[-2]
        self.assertEqual((first["session_id"], first["turn"], first["role"], first["tasks"]), (S1, "1", "user", TASK))
        self.assertEqual(first["text"], "引き継ぎの UI を直して 2行目  O'Brien の \"引用\" と 100% の話")
        self.assertEqual(len(long["text"]), 200)
        self.assertNotIn(S2, {r["session_id"] for r in everything})  # 「UI」のないターンは出さない

    def test_words_with_quotes_and_wildcards(self):
        # 語の中の ' は '' に、LIKE の % は \% にして、そのまま探せる（シェルはヒアドキュメントの中を解釈しない）
        search = blocks()[2]
        search = search.replace("""WHERE t.id IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH '"引き継ぎ"')""",
                                "WHERE t.text LIKE '%O''Brien%' ESCAPE '\\'")
        search = search.replace("'%UI%'", "'%100\\%%'")
        out = self.run_block(search)
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        self.assertEqual([(r["session_id"], r["turn"]) for r in self.table(out.stdout)], [(S1, "1")])
        if self.fts:
            quoted = blocks()[2].replace('\'"引き継ぎ"\'', '\'"""引用"""\'')
            out = self.run_block(quoted)
            self.assertEqual((out.returncode, out.stderr), (0, ""))
            self.assertEqual([(r["session_id"], r["turn"]) for r in self.table(out.stdout)], [(S1, "1")])

    def test_session_and_task(self):
        session, task = blocks()[3:]
        out = self.run_block(session.replace("00000000-0000-0000-0000-000000000000", S1))
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        fields = dict(line.strip().split(" = ", 1) for line in out.stdout.splitlines() if " = " in line)
        self.assertEqual((fields["id"], fields["title"], fields["place"], fields["branch"], fields["tasks"]),
                         (S1, "引き継ぎの UI", "dev/app", "fix/ui", TASK))  # 推定（弱）の結び付きは出さない
        self.assertEqual(len(fields["recap"]), 200)
        untitled = self.run_block(session.replace("00000000-0000-0000-0000-000000000000", S2)).stdout
        self.assertIn("title = 最初の依頼", untitled)  # 題がなければ最初の依頼
        out = self.run_block(task.replace("2026-01-01-example", TASK))
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        fields = dict(line.strip().split(" = ", 1) for line in out.stdout.splitlines() if " = " in line)
        self.assertEqual((fields["title"], fields["stage"], fields["task_md"], fields["now"], fields["next"]),
                         ("UI を直す", "実装", "/t/%s/task.md" % TASK, "単体テストを足した", "結合テストを通す"))

    def test_readonly_refuses_writes(self):
        block = "sqlite3 -readonly ~/.tsuzuki/ledger.db <<'SQL'\nDELETE FROM messages;\nSQL\n"
        out = self.run_block(block)
        self.assertNotEqual(out.returncode, 0)
        conn = make_ledger(self.ledger)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 29)
