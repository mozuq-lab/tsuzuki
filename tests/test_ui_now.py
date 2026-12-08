"""「あなたの番」の束の断片（ui_now.py）と、一覧の状態の印のテスト。"""
import unittest

from tsuzuki import now as N
from tsuzuki.ui_now import frag_now, since_text
from tsuzuki.ui_render import live_badge
from tests.fixtures import sid

NOW = 1_800_000_000.0


def item(n, state, *, minutes=5.0, task=None, task_title="", ticket="", title="会話の題", place="app"):
    it = N.NowItem(sid(n), state, NOW - minutes * 60, 100 + n, "/w", "cli", "")
    it.title, it.place, it.task, it.task_title, it.ticket = title, place, task, task_title, ticket
    return it


class SinceTest(unittest.TestCase):

    def test_text(self):
        self.assertEqual(since_text(None, NOW), "")
        self.assertEqual(since_text(NOW - 30, NOW), "1分以内")
        self.assertEqual(since_text(NOW + 30, NOW), "1分以内")  # 時計のずれ
        self.assertEqual(since_text(NOW - 12 * 60 - 5, NOW), "12分前から")
        self.assertEqual(since_text(NOW - 3 * 3600, NOW), "3時間前から")
        self.assertEqual(since_text(NOW - 50 * 3600, NOW), "2日前から")


class FragNowTest(unittest.TestCase):

    def test_empty(self):
        self.assertEqual(frag_now([], now=NOW), "")

    def test_groups_and_rows(self):
        html = frag_now([item(1, N.PERMISSION, task="2026-11-01-login", task_title="ログイン<不具合>",
                              ticket="#123, #456", title="ログインを直す"),
                         item(2, N.REPLY, minutes=12), item(3, N.BUSY), item(4, N.IDLE), item(5, N.UNKNOWN)],
                        now=NOW)
        self.assertLess(html.index("あなたの番 <em>2</em>"), html.index("動いている <em>1</em>"))
        self.assertIn('<details class="now-open"><summary class="now-h">開いたまま <em>2</em></summary>', html)
        self.assertIn('data-now-task="2026-11-01-login"', html)
        self.assertIn("ログイン&lt;不具合&gt;", html)  # エスケープする
        self.assertIn('<span class="chip tk">#123 #456</span>', html)
        self.assertIn("app ・ ログインを直す ・ ", html)  # タスクの行には、セッションの題を2行目に
        self.assertIn('data-since="%d"' % N.ms(NOW - 12 * 60), html)
        self.assertIn(">12分前から<", html)
        # 「見た」は返事待ちだけ。「窓へ移る」はどの行にも
        self.assertEqual(html.count('data-action="now-seen"'), 1)
        self.assertEqual(html.count('data-action="now-focus"'), 5)
        self.assertNotIn("data-session", html)
        self.assertIn('<span class="badge live">動作中</span>', html)
        self.assertIn('<span class="badge live turn">許可待ち</span>', html)


class BadgeTest(unittest.TestCase):

    def test_live_badge(self):
        self.assertEqual(live_badge(""), '<span class="badge live">実行中</span>')
        self.assertEqual(live_badge("返事待ち"), '<span class="badge live turn">返事待ち</span>')
        self.assertEqual(live_badge("答え待ち"), '<span class="badge live turn">答え待ち</span>')
        self.assertEqual(live_badge("開いたまま"), '<span class="badge live">開いたまま</span>')


if __name__ == "__main__":
    unittest.main()
