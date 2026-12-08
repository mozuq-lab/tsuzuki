"""今動いている会話の状態の分け方と、「あなたの番」の束（now.py）のテスト。"""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tsuzuki import now as N
from tsuzuki.sources.live import LiveSession
from tsuzuki.store import set_meta
from tests.fixtures import make_ledger, sid

NOW = 1_800_000_000.0


def live(n, status, *, waiting="", at=NOW - 60, entrypoint="cli", name="", cwd="/w/app", pid=None):
    return LiveSession(pid or 100 + n, sid(n), cwd, status, waiting_for=waiting, status_at=at,
                       entrypoint=entrypoint, name=name)


class ClassifyTest(unittest.TestCase):

    def state(self, s, seen=None):
        return N.classify(s, now=NOW, seen=seen or {})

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
        # 許可と質問は、古くても数える（答えれば自然に消える）
        self.assertEqual(self.state(live(1, "waiting", waiting="input needed", at=NOW - 9 * 86400)), N.QUESTION)

    def test_seen_folds_only_that_reply(self):
        s = live(1, "idle", at=NOW - 60)
        self.assertEqual(self.state(s, {sid(1): N.ms(NOW - 60)}), N.IDLE)
        self.assertEqual(self.state(s, {sid(1): N.ms(NOW - 600)}), N.REPLY)  # 前の返事待ちを見ただけ
        self.assertEqual(self.state(s, {sid(2): N.ms(NOW - 60)}), N.REPLY)
        # 許可待ちは見たことにならない
        self.assertEqual(self.state(live(1, "waiting", at=NOW - 60), {sid(1): N.ms(NOW - 60)}), N.PERMISSION)

    def test_headless_runs_are_never_your_turn(self):
        # claude -p の会話は本人が答える物ではない。一覧の印でも、あなたの番にしない
        self.assertEqual(self.state(live(1, "idle", entrypoint="sdk-cli")), N.UNKNOWN)
        self.assertEqual(self.state(live(1, "waiting", entrypoint="sdk-ts")), N.UNKNOWN)
        self.assertEqual(self.state(live(1, "busy", entrypoint="sdk-cli")), N.BUSY)

    def test_talked(self):
        s = live(1, "idle")
        self.assertEqual(N.classify(s, now=NOW, seen={}, talked=set()), N.IDLE)
        self.assertEqual(N.classify(s, now=NOW, seen={}, talked={sid(1)}), N.REPLY)
        self.assertEqual(N.classify(s, now=NOW, seen={}, talked=None), N.REPLY)  # 分からなければ数える

    def test_labels_and_the_most_urgent(self):
        sessions = N.annotate({sid(1): live(1, "busy"), sid(2): live(2, "idle"),
                               sid(3): live(3, "waiting", waiting="input needed")}, now=NOW, seen={})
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


class SeenTest(LedgerCase):

    def test_mark_and_read(self):
        self.assertEqual(N.read_seen(self.conn), {})
        N.mark_seen(self.conn, sid(1), 1000, [sid(1), sid(2)])
        N.mark_seen(self.conn, sid(2), 2000, [sid(1), sid(2)])
        self.assertEqual(N.read_seen(self.conn), {sid(1): 1000, sid(2): 2000})
        N.mark_seen(self.conn, sid(2), 3000, [sid(2)])  # 動いていない sid(1) の分は消える
        self.assertEqual(N.read_seen(self.conn), {sid(2): 3000})

    def test_takes_the_write_lock_before_reading(self):
        # ほかの書き手（同じ台帳のほかの Tsuzuki など）が書いている間は、読む前に待つ（読んでから書くまでの間に
        # 重ならないので、片方の「見た」が消えない）。待ちきれなければ、何も書かずに OperationalError
        other = make_ledger(Path(self.conn.execute("PRAGMA database_list").fetchone()[2]).parent)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        self.conn.execute("PRAGMA busy_timeout=50")
        with self.assertRaises(sqlite3.OperationalError):
            N.mark_seen(self.conn, sid(1), 1000, [sid(1)])
        other.rollback()
        self.assertFalse(self.conn.in_transaction)
        N.mark_seen(self.conn, sid(1), 1000, [sid(1)])
        self.assertEqual(N.read_seen(other), {sid(1): 1000})

    def test_broken_values_are_ignored(self):
        for raw in ("{", "[1]", '{"a": "1", "b": true, "c": 5}'):
            set_meta(self.conn, N.SEEN_KEY, raw)
            self.assertEqual(N.read_seen(self.conn), {"c": 5} if raw.startswith('{"a"') else {}, raw)


class CollectTest(LedgerCase):

    def collect(self, sessions, seen=None):
        return N.collect(self.conn, {s.session_id: s for s in sessions}, now=NOW, seen=seen or {})

    def test_order_and_exclusions(self):
        for n in (1, 2, 3, 4, 7, 8):
            self.session(n)
        self.session(5, kind="headless")
        items = self.collect([
            live(1, "busy", at=NOW - 30), live(2, "idle", at=NOW - 300), live(3, "idle", at=NOW - 30),
            live(4, "waiting", at=NOW - 900), live(5, "busy"),  # 台帳でヘッドレス
            live(6, "busy", entrypoint="sdk-cli"), live(7, "", at=None), live(8, "idle", at=NOW - 3 * 86400)])
        self.assertEqual([(it.session_id, it.state) for it in items],
                         [(sid(4), N.PERMISSION), (sid(3), N.REPLY), (sid(2), N.REPLY), (sid(1), N.BUSY),
                          (sid(8), N.IDLE), (sid(7), N.UNKNOWN)])
        self.assertEqual(N.turn_count(items), 3)
        self.assertEqual([it.group for it in items], ["turn", "turn", "turn", "working", "open", "open"])
        self.assertEqual(items[0].label, "許可待ち")
        self.assertEqual(items[0].at_ms, N.ms(NOW - 900))

    def test_a_session_without_prompts_is_not_your_turn(self):
        # 起動しただけで、まだ何も送っていない会話（台帳にないか、入力が0回）の返事待ちは、開いたまま
        self.session(2, prompts=0)
        self.session(3)
        items = self.collect([live(1, "idle"), live(2, "idle"), live(3, "idle"), live(4, "waiting")])
        self.assertEqual({it.session_id: it.state for it in items},
                         {sid(1): N.IDLE, sid(2): N.IDLE, sid(3): N.REPLY, sid(4): N.PERMISSION})
        self.assertEqual(N.talked_ids(self.conn, [sid(1), sid(2), sid(3)]), {sid(3)})

    def test_signature_follows_states_only(self):
        a = self.collect([live(1, "busy"), live(2, "idle")])
        b = self.collect([live(1, "busy"), live(2, "idle")])
        b[0].title = "題が付いた"
        self.assertEqual(N.signature(a), N.signature(b))
        self.assertNotEqual(N.signature(a), N.signature(self.collect([live(1, "idle"), live(2, "idle")])))
        self.assertNotEqual(N.signature(a), N.signature(self.collect([live(1, "busy"), live(2, "idle", at=NOW)])))
        self.assertNotEqual(N.signature(a), N.signature(self.collect([live(1, "busy")])))

    def test_decorate_with_titles_and_tasks(self):
        self.task("2026-11-01-login", "ログインの不具合", ticket="#123", mtime=1.0)
        self.task("2026-11-02-other", "別のタスク", mtime=9.0)
        self.task("2026-11-03-weak", "弱いだけ", mtime=20.0)
        self.link("2026-11-01-login", 1, "confirmed")
        self.link("2026-11-02-other", 1, "strong")  # 確定の方を選ぶ
        self.link("2026-11-03-weak", 2, "weak")  # 推定（弱）は使わない
        items = self.collect([live(1, "idle"), live(2, "busy", name="tsuzuki-fd"), live(3, "busy", cwd="/w/garden/")])
        N.decorate(self.conn, items, labels={sid(1): "app"}, titles={sid(1): "ログインを直す"})
        one, two, three = sorted(items, key=lambda it: it.session_id)
        self.assertEqual((one.title, one.place, one.task, one.task_title, one.ticket),
                         ("ログインを直す", "app", "2026-11-01-login", "ログインの不具合", "#123"))
        self.assertEqual((two.title, two.task), ("tsuzuki-fd", None))
        self.assertEqual(three.title, "garden")


if __name__ == "__main__":
    unittest.main()
