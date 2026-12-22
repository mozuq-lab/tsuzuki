"""タスクのボード（段階ごとの列）の HTML の断片。"""
import re
import unittest

from tsuzuki.render import fmt_local
from tsuzuki.tasks import STAGES
from tsuzuki.ui_board import BOARD_NOTE, board_stages, frag_task_board
from tests.fixtures import t
from tests.test_ui_tasks import EVIL, EVIL_NAME, Markup, SafeMarkup, make_row


class BoardTest(SafeMarkup, unittest.TestCase):
    def test_columns_follow_the_status(self):
        self.assertEqual(board_stages("open"), [s for s in STAGES if s != "完了"])
        self.assertEqual(board_stages("done"), ["完了"])
        self.assertEqual(board_stages("all"), list(STAGES))

    def test_head_and_switch(self):
        html = frag_task_board([make_row()], status="open")
        self.assertSafe(html)
        self.assertTrue(html.startswith(
            '<div class="listhead"><span>進行中と待ち 1件 ・ 段階ごと</span><span class="viewsw" role="group" '
            'aria-label="タスクの表示"><button class="vw" data-action="task-board" data-board="" aria-pressed="false">'
            '一覧</button><button class="vw on" data-action="task-board" data-board="1" aria-pressed="true">ボード'
            '</button></span><button class="btn" data-action="new-task">＋ 新しいタスク</button></div>'
            '<div class="listnote">%s</div><div class="board">' % BOARD_NOTE), html)

    def test_cards_sit_in_their_stage_column_with_the_current_task_first(self):
        rows = [make_row(name="a", stage="実装"), make_row(name="b", stage="実装", current=True),
                make_row(name="c", stage="調査"), make_row(name="d", stage="謎"),
                make_row(name="e", stage="PR", stage_from_pr=True)]
        html = frag_task_board(rows, status="open")
        cols = re.findall(r'<div class="(bcol(?: empty)?)" data-stage="([^"]*)"><div class="ch">([^<]*)<em>(\d+)</em>',
                          html)
        self.assertEqual(cols, [("bcol", "チケット", "チケット ", "1"), ("bcol", "調査", "調査 ", "1"),
                                ("bcol empty", "調整", "調整 ", "0"), ("bcol", "実装", "実装・テスト ", "2"),
                                ("bcol", "PR", "PR ", "1"), ("bcol empty", "修正", "修正 ", "0")])
        self.assertEqual(Markup(html).values("data-task"), ["d", "c", "b", "a", "e"])  # 読めない段階は最初の列
        self.assertNotIn('class="empty"', html)
        everything = frag_task_board([make_row(name="z", stage="完了", status="done")], status="all")
        self.assertEqual(re.findall(r'data-stage="([^"]*)"><div class="ch">', everything), list(STAGES))

    def test_card_carries_what_the_drag_needs(self):
        row = make_row(current=True, status="waiting", purpose="期限を **延ばす**", sub_done=2, sub_total=5,
                       sub_now="延長の設計", md_mtime=1795243515.25, md_size=321, live=True, live_label="実行中")
        html = frag_task_board([row], status="open")
        self.assertSafe(html)
        card = html[html.index('<div class="row bcard'):]
        self.assertTrue(card.startswith(
            '<div class="row bcard cur wait" data-task="2026-11-20-a" draggable="true" data-stage="実装" '
            'data-mtime="1795243515.25" data-size="321" title="目的：期限を **延ばす**"><div class="t">'
            '<span class="star" title="今のタスク">★</span>ログインのセッション切れを延ばす</div>'
            '<div class="bp">期限を <strong>延ばす</strong></div><div class="bs"><progress class="subbar" value="2" '
            'max="5"></progress><span class="subp">2/5</span></div><div class="bn">▶ 延長の設計</div>'), card)
        self.assertIn('<div class="m">#123 ・ %s<span class="badge live">実行中</span></div>' % fmt_local(t(60 * 24 * 21)),
                      card)
        plain = frag_task_board([make_row(stage="PR", stage_from_pr=True, ticket=None)], status="open")
        self.assertIn('<div class="row bcard" data-task="2026-11-20-a" draggable="true" data-stage="PR" '
                      'data-mtime="0.0" data-size="0"><div class="t">ログインのセッション切れを延ばす</div>', plain)
        self.assertNotIn('class="bs"', plain)
        self.assertNotIn('class="bn"', plain)
        self.assertIn('<div class="m">%s ・ PR の記録から</div>' % fmt_local(t(60 * 24 * 21)), plain)

    def test_an_empty_board_still_has_its_columns(self):
        html = frag_task_board([], status="done")
        self.assertIn('<div class="bcol empty" data-stage="完了"><div class="ch">完了 <em>0</em></div></div>', html)
        self.assertIn('<div class="empty">タスクがありません</div>', html)
        self.assertIn('data-action="new-task"', html)

    def test_escapes_hostile_text(self):
        row = make_row(name=EVIL_NAME, title=EVIL, ticket=EVIL, stage=EVIL, purpose=EVIL, sub_now=EVIL, sub_total=1,
                       line2=EVIL, line2_label=EVIL)
        m = self.assertSafe(frag_task_board([row], status="open"))
        self.assertEqual(m.values("data-task"), [EVIL_NAME])
        self.assertEqual(m.values("data-stage")[:2], ["チケット", EVIL])  # 読めない段階の札は最初の列に
        self.assertIn(EVIL, m.text)


if __name__ == "__main__":
    unittest.main()
