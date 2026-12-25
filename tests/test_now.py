"""今動いている会話の状態の分け方と、一覧の印（now.py・ui_render.live_badge）のテスト。"""
import tempfile
import unittest
from pathlib import Path

from tsuzuki import now as N
from tsuzuki.sources.live import LiveSession
from tsuzuki.ui_render import live_badge
from tests.fixtures import make_ledger, sid

NOW = 1_800_000_000.0


def live(n, status, *, waiting="", at=NOW - 60, entrypoint="cli"):
    return LiveSession(100 + n, sid(n), "/w/app", status, waiting_for=waiting, status_at=at, entrypoint=entrypoint)


class ClassifyTest(unittest.TestCase):

    def state(self, s):
        return N.classify(s, now=NOW)

    def test_the_table_of_states(self):
        self.assertEqual(self.state(live(1, "busy")), N.BUSY)
        for reason in ("permission prompt", "sandbox request", "worker request", "goal proposal", "", "新しい理由"):
            self.assertEqual(self.state(live(1, "waiting", waiting=reason)), N.PERMISSION, reason)
        self.assertEqual(self.state(live(1, "waiting", waiting="input needed")), N.QUESTION)
        self.assertEqual(self.state(live(1, "idle")), N.REPLY)
        self.assertEqual(self.state(live(1, "waiting", waiting="dialog open")), N.REPLY)  # 本人が開いたダイアログ
        for status in ("", "running", "spare"):
            self.assertEqual(self.state(live(1, status)), N.UNKNOWN, status)

    def test_a_reply_older_than_a_day_is_folded(self):
        self.assertEqual(self.state(live(1, "idle", at=NOW - N.REPLY_HOURS * 3600 + 5)), N.REPLY)
        self.assertEqual(self.state(live(1, "idle", at=NOW - N.REPLY_HOURS * 3600 - 5)), N.IDLE)
        self.assertEqual(self.state(live(1, "idle", at=None)), N.IDLE)  # いつからか分からない
        # 許可と質問は、古くてもそのまま（答えれば自然に消える）
        self.assertEqual(self.state(live(1, "waiting", waiting="input needed", at=NOW - 9 * 86400)), N.QUESTION)

    def test_headless_runs_never_wait_for_you(self):
        # claude -p の会話は本人が答える物ではないので、本人を待っている印にしない
        self.assertEqual(self.state(live(1, "idle", entrypoint="sdk-cli")), N.UNKNOWN)
        self.assertEqual(self.state(live(1, "waiting", entrypoint="sdk-ts")), N.UNKNOWN)
        self.assertEqual(self.state(live(1, "busy", entrypoint="sdk-cli")), N.BUSY)

    def test_talked(self):
        s = live(1, "idle")
        self.assertEqual(N.classify(s, now=NOW, talked=set()), N.IDLE)
        self.assertEqual(N.classify(s, now=NOW, talked={sid(1)}), N.REPLY)
        self.assertEqual(N.classify(s, now=NOW, talked=None), N.REPLY)  # 分からなければ返事待ちとみなす

    def test_labels_and_the_most_urgent(self):
        sessions = N.annotate({sid(1): live(1, "busy"), sid(2): live(2, "idle"),
                               sid(3): live(3, "waiting", waiting="input needed")}, now=NOW)
        self.assertEqual([N.label_of(sessions[sid(n)]) for n in (1, 2, 3)], ["動作中", "返事待ち", "答え待ち"])
        self.assertEqual(N.most_urgent(sessions.values()), "答え待ち")
        self.assertEqual(N.most_urgent([sessions[sid(1)], None]), "動作中")
        self.assertEqual(N.most_urgent([None]), "")
        self.assertEqual(N.label_of(None), "")
        self.assertEqual(N.label_of(live(4, "idle")), "実行中")  # 状態を付けていない
        self.assertEqual(N.most_urgent([live(4, "idle"), sessions[sid(1)]]), "動作中")


class LedgerCase(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = make_ledger(Path(tmp.name))
        self.addCleanup(self.conn.close)

    def session(self, n, kind="interactive", prompts=1):
        self.conn.execute("INSERT INTO sessions(id, transcript_path, kind, n_prompts) VALUES (?, ?, ?, ?)",
                          (sid(n), "/x", kind, prompts))

    def task(self, name, title, ticket=None, mtime=1.0):
        self.conn.execute("INSERT INTO tasks(name, path, title, ticket, stage, md_mtime) VALUES (?, ?, ?, ?, ?, ?)",
                          (name, "/t/" + name, title, ticket, "実装", mtime))

    def link(self, task, n, confidence):
        self.conn.execute("INSERT INTO task_sessions(task, session_id, rule, confidence) VALUES (?, ?, ?, ?)",
                          (task, sid(n), "manual", confidence))


class LedgerTest(LedgerCase):

    def test_talked_ids(self):
        # 起動しただけで、まだ何も送っていない会話（台帳にないか、入力が0回）は入らない
        self.session(2, prompts=0)
        self.session(3)
        self.assertEqual(N.talked_ids(self.conn, [sid(1), sid(2), sid(3)]), {sid(3)})

    def test_linked_tasks(self):
        self.task("2026-11-01-login", "ログインの不具合", ticket="#123", mtime=1.0)
        self.task("2026-11-02-other", "別のタスク", mtime=9.0)
        self.task("2026-11-03-weak", "弱いだけ", mtime=20.0)
        self.link("2026-11-01-login", 1, "confirmed")
        self.link("2026-11-02-other", 1, "strong")  # 確定の方を選ぶ
        self.link("2026-11-03-weak", 2, "weak")  # 推定（弱）は使わない
        found = N.linked_tasks(self.conn, [sid(1), sid(2)])
        self.assertEqual({k: r["name"] for k, r in found.items()}, {sid(1): "2026-11-01-login"})


class SignatureTest(unittest.TestCase):

    def sig(self, *sessions):
        return N.signature(N.annotate({s.session_id: s for s in sessions}, now=NOW))

    def test_follows_sessions_and_states_only(self):
        base = self.sig(live(1, "busy"), live(2, "idle"))
        self.assertEqual(base, self.sig(live(2, "idle", at=NOW), live(1, "busy")))  # 順と時刻では変わらない
        self.assertNotEqual(base, self.sig(live(1, "idle"), live(2, "idle")))
        self.assertNotEqual(base, self.sig(live(1, "busy")))
        self.assertNotEqual(base, self.sig(live(1, "busy"), live(3, "idle")))
        # claude -p の始まりと終わりでは、一覧を取り直さない
        self.assertEqual(base, self.sig(live(1, "busy"), live(2, "idle"), live(4, "busy", entrypoint="sdk-cli")))


class BadgeTest(unittest.TestCase):

    def test_live_badge(self):
        self.assertEqual(live_badge(""), '<span class="badge live">実行中</span>')
        self.assertEqual(live_badge("返事待ち"), '<span class="badge live turn">返事待ち</span>')
        self.assertEqual(live_badge("答え待ち"), '<span class="badge live turn">答え待ち</span>')
        self.assertEqual(live_badge("開いたまま"), '<span class="badge live">開いたまま</span>')


if __name__ == "__main__":
    unittest.main()
