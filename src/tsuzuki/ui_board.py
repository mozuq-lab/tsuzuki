"""タスクのボードの HTML の断片：1つのタスクを1行にし、そのサブタスクを未着手・進行中・済みの3列に並べる
（並べるタスクは一覧と同じ）。

行の左の .row[data-task] は一覧の行と同じ形で、押すとカードを出す（画面の選び方・キー操作は一覧と同じ）。
サブタスクの札・入力欄・ボタンはカードのものと同じ形で、同じ経路（/api/task-subtask）で task.md に書く。そのために
行（.brow）は、サブタスクを読んだときの task.md の更新時刻（repr）と大きさを持つ。段階の選択欄は、台帳の更新時刻と
大きさを持ち、/api/task-stage に送る。文字はすべてエスケープする（目的とサブタスクの文はインラインの書式だけ）。
"""
from typing import List, Sequence

from tsuzuki.render import fmt_local, render_inline
from tsuzuki.subtasks import Subtask
from tsuzuki.tasks import STAGES, stage_label
from tsuzuki.taskviews import TaskRow
from tsuzuki.ui_render import _attrs, _button, _e, _join, _n, live_badge
from tsuzuki.ui_tasks import (FROM_PR, STATUS_HEADS, SUB_COLUMNS, SUBTASK_PROMPT_DEFAULT, _line2, _ticket_short,
                              sub_column, subtask_box, subtask_card, subtask_form, view_switch)

BOARD_NOTE = ("サブタスクは、札をドラッグするか、札のボタンで動かします（task.md の「## サブタスク」に書きます）。"
              "「⋯」で、文を直したり、そのサブタスクから会話を始めたりできます。"
              "タスクの名前を押すと、カードが右に出ます")


def frag_task_board(rows: List[TaskRow], *, status: str, hows: Sequence[str] = (),
                    subtask_prompt: str = SUBTASK_PROMPT_DEFAULT) -> str:
    """上に件数と「一覧・ボード」の切り替えと「＋ 新しいタスク」と列の見出し、その下にタスクの行。今のタスクを先に、
    あとは rows の順（最後の動きの新しい順）。hows と subtask_prompt は、サブタスクから始める会話の開き方と依頼の雛形。"""
    head = "%s %s件 ・ 最近動いた順" % (STATUS_HEADS.get(status, STATUS_HEADS["open"]), _n(len(rows)))
    out = ['<div class="boardtop"><div class="listhead"><span>%s</span>%s%s</div>' % (
        _e(head), view_switch(board=True), _button("＋ 新しいタスク", "btn", ("data-action", "new-task")))]
    if not rows:
        out.append('</div><div class="empty">タスクがありません</div>')
        return "".join(out)
    out.append('<div class="bhead"><span>タスク</span>%s</div></div>' % "".join(
        "<span>%s</span>" % label for _, label in SUB_COLUMNS))
    out += [_board_row(r, hows, subtask_prompt) for r in sorted(rows, key=lambda r: not r.current)]  # 安定な並べ替え
    out.append('<div class="listnote">%s</div>' % _e(BOARD_NOTE))
    return "".join(out)


def _board_row(r: TaskRow, hows: Sequence[str], prompt: str) -> str:
    cls = "brow" + (" cur" if r.current else "") + (" wait" if r.status == "waiting" else "")
    purpose = '<div%s><span class="lab">目的</span>%s</div>' % (
        _attrs(("class", "bp"), ("title", r.purpose)), render_inline(r.purpose)) if r.purpose else ""
    cols = "".join(_column(r, state, label, sub_column(r.subtasks, state)) for state, label in SUB_COLUMNS)
    return "<div%s>%s%s<div class=\"bcols\">%s</div></div>" % (
        _attrs(("class", cls), ("data-task", r.name), ("data-mtime", repr(r.sub_mtime)), ("data-size", r.sub_size),
               *subtask_box(r.task_md, hows, prompt)),
        _task_cell(r), purpose, cols)


def _task_cell(r: TaskRow) -> str:
    """行の左：題（今のタスクなら ★）、2行目（次の一手、待ちなら待っていること）、チケット・最後の動き・会話中の印。
    その下に、段階の選択欄とサブタスクの進み具合。"""
    star = '<span class="star" title="今のタスク">★</span>' if r.current else ""
    meta = _join([_e(_ticket_short(r.ticket)) if r.ticket else "", _e(r.place_label), _e(fmt_local(r.last_at))])
    if r.live:
        meta += live_badge(r.live_label)
    bar = ('<progress class="subbar" value="%d" max="%d"></progress><span class="subp">%s</span>' % (
        r.sub_done, r.sub_total, _e("%s/%s" % (_n(r.sub_done), _n(r.sub_total))))) if r.sub_total else ""
    return ('<div class="btask"><div%s><div class="t">%s%s</div>%s<div class="m">%s</div></div>'
            '<div class="bst">%s%s</div></div>' % (
                _attrs(("class", "row"), ("data-task", r.name)), star, _e(r.title), _line2(r), meta, _stage_pick(r), bar))


def _stage_pick(r: TaskRow) -> str:
    """段階の選択欄。data-stage は今の段階（書けなかったとき、画面が選択を戻す）。PR の記録から段階を出しているときは、
    そう添える。"""
    pairs = [("class", "stage-pick"), ("aria-label", "段階"), ("data-stage", r.stage),
             ("data-mtime", repr(r.md_mtime)), ("data-size", r.md_size), ("title", FROM_PR if r.stage_from_pr else "段階を変える")]
    options = "".join("<option%s>%s</option>" % (
        _attrs(("value", stage)) + (" selected" if stage == r.stage else ""), _e(stage_label(stage))) for stage in STAGES)
    return "<select%s>%s</select>" % (_attrs(*pairs), options)


def _column(r: TaskRow, state: str, label: str, subs: List[Subtask]) -> str:
    """1つの列。未着手の列の下に「＋ 足す」と入力欄（完了したタスクには出さない）。済みの列は、件数だけ見せて畳む。"""
    cards = "".join(subtask_card(sub) for sub in subs)
    if state == "done" and subs:
        cards = '<details class="bdone"><summary>%s件</summary>%s</details>' % (_n(len(subs)), cards)
    if state == "todo" and r.status != "done":
        cards += subtask_form("足すサブタスク") + _button("＋ 足す", "more", ("data-action", "subtask-add"))
    return '<div class="sub-col" data-state="%s"><div class="ch">%s</div>%s</div>' % (state, label, cards)
