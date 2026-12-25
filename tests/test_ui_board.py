"""タスクのボード（1タスク1行、サブタスクの3列）の HTML の断片。"""
import re
import unittest

from tsuzuki.render import fmt_local
from tsuzuki.subtasks import parse_subtasks
from tsuzuki.tasks import STAGES
from tsuzuki.ui_board import BOARD_NOTE, frag_task_board
from tests.fixtures import t
from tests.test_ui_tasks import EVIL, EVIL_NAME, SafeMarkup, make_row

SUBS = ("## サブタスク\n\n- [x] 調べる\n- [/] **延長**の設計\n  - [x] 案を出す\n  - [ ] 決める\n- [ ] 作る\n"
        "- [-] 写真からも引く\n- [ ] 試す\n")


def row(**kw):
    kw.setdefault("subtasks", parse_subtasks(SUBS))
    return make_row(**dict(dict(sub_done=1, sub_total=4, sub_mtime=1795243520.5, sub_size=654), **kw))


def column(html, state):
    """最初の行の、state の列。"""
    return html[html.index('<div class="sub-col" data-state="%s">' % state):].split('<div class="sub-col"')[1]


class BoardTest(SafeMarkup, unittest.TestCase):
    def test_head_and_switch(self):
        html = frag_task_board([row()], status="open")
        self.assertSafe(html)
        self.assertTrue(html.startswith(
            '<div class="boardtop"><div class="listhead"><span>進行中と待ち 1件 ・ 最近動いた順</span><span class="viewsw" '
            'role="group" aria-label="タスクの表示"><button class="vw" data-action="task-board" data-board="" '
            'aria-pressed="false">一覧</button><button class="vw on" data-action="task-board" data-board="1" '
            'aria-pressed="true">ボード</button></span><button class="btn" data-action="new-task">＋ 新しいタスク</button>'
            '</div><div class="bhead"><span>タスク</span><span>未着手</span><span>進行中</span><span>済み</span></div></div>'),
            html)
        self.assertTrue(html.endswith('<div class="listnote">%s</div>' % BOARD_NOTE), html)

    def test_one_row_per_task_with_the_current_task_first(self):
        rows = [row(name="a"), row(name="b", status="waiting"), row(name="c", current=True)]
        html = frag_task_board(rows, status="open")
        self.assertEqual(re.findall(r'<div class="(brow[^"]*)" data-task="([^"]*)"', html),
                         [("brow cur", "c"), ("brow", "a"), ("brow wait", "b")])  # あとは渡した順
        # 押すとカードを出す行（一覧と同じ .row）が、行ごとに1つある
        self.assertEqual(re.findall(r'<div class="row" data-task="([^"]*)"', html), ["c", "a", "b"])

    def test_the_task_cell(self):
        html = frag_task_board([row(current=True, live=True, live_label="返事待ち", md_mtime=1795243515.25, md_size=321)],
                               status="open")
        cell = html[html.index('<div class="btask">'):html.index('<div class="bcols">')]
        self.assertTrue(cell.startswith(
            '<div class="btask"><div class="row" data-task="2026-11-20-a"><div class="t"><span class="star" '
            'title="今のタスク">★</span>ログインのセッション切れを延ばす</div><div class="r">次の一手：結合テストを通す</div>'
            '<div class="m">#123 ・ web-app ・ %s<span class="badge live turn">返事待ち</span></div></div>'
            '<div class="bst"><select class="stage-pick"' % fmt_local(t(60 * 24 * 21))), cell)
        self.assertIn('<progress class="subbar" value="1" max="4"></progress><span class="subp">1/4</span>', cell)
        waiting = frag_task_board([row(status="waiting", line2_label="待っていること", line2="回答")], status="open")
        self.assertIn('<div class="r"><span class="chip wait">待ち</span>回答</div>', waiting)

    def test_the_stage_is_picked_on_the_row(self):
        html = frag_task_board([row(md_mtime=1795243515.25, md_size=321)], status="open")
        pick = html[html.index("<select"):html.index("</select>")]
        # 台帳の task.md の時刻と大きさ（段階も台帳の値なので）
        self.assertTrue(pick.startswith('<select class="stage-pick" aria-label="段階" data-stage="実装" '
                                        'data-mtime="1795243515.25" data-size="321" title="段階を変える">'), pick)
        self.assertEqual(re.findall(r'<option value="([^"]*)"', pick), list(STAGES))
        self.assertEqual(re.findall(r'<option value="([^"]*)" selected>', pick), ["実装"])
        from_pr = frag_task_board([row(stage="PR", stage_from_pr=True)], status="open")
        self.assertIn('data-stage="PR" data-mtime="0.0" data-size="0" title="PR の記録から">', from_pr)

    def test_subtasks_sit_in_three_columns_and_carry_what_a_write_needs(self):
        html = frag_task_board([row()], status="open")
        self.assertSafe(html)
        # サブタスクを読んだときの task.md の時刻と大きさ（台帳のものではない）
        self.assertIn('<div class="brow" data-task="2026-11-20-a" data-mtime="1795243520.5" data-size="654" ', html)
        texts = {state: re.findall(r'data-text="([^"]*)"', column(html, state)) for state in ("todo", "doing", "done")}
        self.assertEqual(texts, {"todo": ["作る", "試す"], "doing": ["**延長**の設計"],
                                 "done": ["調べる", "写真からも引く"]})  # やめたものは済みの列
        self.assertIn('<div class="sub doing" draggable="true" data-sub="1" data-text="**延長**の設計"><div class="sx">'
                      '<strong>延長</strong>の設計 <span class="steps-n">1/2</span></div><div class="sbtns">'
                      '<button class="more" data-action="subtask-state" data-state="done">✓ 済み</button>', html)
        self.assertNotIn("案を出す", html)  # 補足の行はカードで見る
        # 済みは件数だけを見せて畳む
        self.assertTrue(column(html, "done").endswith("</details></div></div></div>"
                                                      '<div class="listnote">%s</div>' % BOARD_NOTE))
        self.assertIn('<details class="bdone"><summary>2件</summary><div class="sub done"', html)

    def test_a_conversation_can_start_from_a_subtask(self):
        html = frag_task_board([row(task_md="/t/a b/task.md")], status="open", hows=["terminal", "copy"],
                               subtask_prompt="@{task_md} の「{subtask}」")
        m = self.assertSafe(html)
        self.assertEqual((m.values("data-hows"), m.values("data-sub-prompt")),
                         (["terminal,copy"], ['@"/t/a b/task.md" の「{subtask}」']))  # {subtask} は画面が札の文に替える
        self.assertEqual(html.count('<button class="more sub-more" data-action="subtask-more" '
                                    'aria-label="文を直す・会話を始める・やめにする・消す"'), 5)

    def test_subtasks_can_be_added_on_the_row(self):
        todo = column(frag_task_board([row(subtasks=[], sub_done=0, sub_total=0)], status="open"), "todo")
        self.assertIn('<form class="subtask-form" autocomplete="off" hidden><input name="text" maxlength="300" required="" '
                      'aria-label="足すサブタスク" placeholder="足すサブタスク">', todo)
        self.assertIn('<button class="more" data-action="subtask-add">＋ 足す</button>', todo)
        done = frag_task_board([row(status="done", stage="完了")], status="all")  # 完了したタスクには出さない
        self.assertNotIn("subtask-add", done)
        self.assertNotIn("subtask-form", done)
        self.assertNotIn('<progress', frag_task_board([row(subtasks=[], sub_total=0)], status="open"))

    def test_the_purpose_is_one_line_with_the_whole_text_in_the_title(self):
        html = frag_task_board([row(purpose="期限を **延ばす**。 夜間も切れない")], status="open")
        self.assertIn('<div class="bp" title="期限を **延ばす**。 夜間も切れない"><span class="lab">目的</span>期限を '
                      '<strong>延ばす</strong>。 夜間も切れない</div>', html)
        self.assertNotIn('class="bp"', frag_task_board([row()], status="open"))

    def test_an_empty_board(self):
        html = frag_task_board([], status="done")
        self.assertIn("<span>完了 0件 ・ 最近動いた順</span>", html)
        self.assertIn('<div class="empty">タスクがありません</div>', html)
        self.assertIn('data-action="new-task"', html)
        self.assertNotIn("bhead", html)

    def test_escapes_hostile_text(self):
        subs = parse_subtasks("## サブタスク\n\n- [ ] %s\n- [/] %s\n- [-] %s\n" % (EVIL, EVIL, EVIL))
        html = frag_task_board([row(name=EVIL_NAME, title=EVIL, ticket=EVIL, stage=EVIL, purpose=EVIL, place_label=EVIL,
                                    subtasks=subs, line2=EVIL, line2_label=EVIL, live=True, live_label=EVIL)], status="open")
        m = self.assertSafe(html)
        self.assertEqual(m.values("data-task"), [EVIL_NAME, EVIL_NAME])
        self.assertEqual(m.values("data-stage"), [EVIL])  # 読めない段階は、どれも選んでいない
        self.assertNotIn(" selected>", html)
        self.assertEqual(m.values("data-text"), [EVIL] * 3)
        self.assertIn(EVIL, m.text)


if __name__ == "__main__":
    unittest.main()
