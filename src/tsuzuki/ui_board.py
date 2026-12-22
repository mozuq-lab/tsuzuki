"""タスクのボードの HTML の断片：段階ごとの列に、タスクを札で並べる（一覧と同じタスクを、一覧と同じ順で）。

札は一覧の行と同じ .row[data-task] で、押すと右にカードを出す（画面の選び方・キー操作は一覧と同じ）。札を別の列へ
ドラッグすると、段階のボタンと同じ経路（/api/task-stage）で task.md の stage の行を書く。そのために札は、台帳の
task.md の更新時刻（repr）と大きさを持つ。文字はすべてエスケープする（目的とサブタスクの文はインラインの書式だけ）。
"""
from typing import List

from tsuzuki.render import fmt_local, render_inline
from tsuzuki.tasks import STAGES, stage_label
from tsuzuki.taskviews import TaskRow
from tsuzuki.ui_render import _attrs, _button, _e, _join, _n, live_badge
from tsuzuki.ui_tasks import FROM_PR, STATUS_HEADS, _line2, _ticket_short, view_switch

BOARD_NOTE = "札を押すと右にカードが出ます。札を別の列へドラッグすると、段階を変えます（task.md の stage の行）"


def board_stages(status: str) -> List[str]:
    """ボードの列の段階：進行中と待ちなら「完了」を除く6つ、完了なら「完了」だけ、すべてなら7つ。"""
    if status == "done":
        return ["完了"]
    return list(STAGES) if status == "all" else [s for s in STAGES if s != "完了"]


def frag_task_board(rows: List[TaskRow], *, status: str) -> str:
    """上に件数と「一覧・ボード」の切り替えと「＋ 新しいタスク」、その下に段階ごとの列。列の中は、今のタスクを先に、
    あとは rows の順（最後の動きの新しい順）。タスクのない列も、ドラッグの行き先として細く出す。"""
    head = "%s %s件 ・ 段階ごと" % (STATUS_HEADS.get(status, STATUS_HEADS["open"]), _n(len(rows)))
    out = ['<div class="listhead"><span>%s</span>%s%s</div>' % (
        _e(head), view_switch(board=True), _button("＋ 新しいタスク", "btn", ("data-action", "new-task"))),
        '<div class="listnote">%s</div>' % _e(BOARD_NOTE)]
    stages = board_stages(status)
    first = stages[0]
    cols = []
    for stage in stages:
        # 段階が読めない行（台帳ではチケットにしてある）も、どれかの列に出す
        members = [r for r in rows if r.stage == stage or (stage == first and r.stage not in stages)]
        members.sort(key=lambda r: not r.current)  # 安定な並べ替え：今のタスクを先に
        cards = "".join(_board_card(r) for r in members)
        cols.append('<div%s><div class="ch">%s <em>%s</em></div>%s</div>' % (
            _attrs(("class", "bcol" if members else "bcol empty"), ("data-stage", stage)),
            _e(stage_label(stage)), _n(len(members)), cards))
    out.append('<div class="board">%s</div>' % "".join(cols))
    if not rows:
        out.append('<div class="empty">タスクがありません</div>')
    return "".join(out)


def _board_card(r: TaskRow) -> str:
    """タスクの札：題（今のタスクなら ★）、目的の最初の行、サブタスクの進み具合と進行中のサブタスク、2行目（次の
    一手、待ちなら待っていること）、チケット・最後の動き・会話中の印。"""
    cls = "row bcard" + (" cur" if r.current else "") + (" wait" if r.status == "waiting" else "")
    pairs = [("class", cls), ("data-task", r.name), ("draggable", "true"), ("data-stage", r.stage),
             ("data-mtime", repr(r.md_mtime)), ("data-size", r.md_size)]
    if r.purpose:
        pairs.append(("title", "目的：" + r.purpose))
    star = '<span class="star" title="今のタスク">★</span>' if r.current else ""
    parts = ['<div class="t">%s%s</div>' % (star, _e(r.title))]
    if r.purpose:
        parts.append('<div class="bp">%s</div>' % render_inline(r.purpose))
    if r.sub_total:
        parts.append('<div class="bs"><progress class="subbar" value="%d" max="%d"></progress><span class="subp">%s'
                     '</span></div>' % (r.sub_done, r.sub_total, _e("%s/%s" % (_n(r.sub_done), _n(r.sub_total)))))
    if r.sub_now:
        parts.append('<div class="bn">%s</div>' % render_inline("▶ " + r.sub_now))
    parts.append(_line2(r))
    meta = _join([_e(_ticket_short(r.ticket)) if r.ticket else "", _e(fmt_local(r.last_at)),
                  _e(FROM_PR) if r.stage_from_pr else ""])
    if r.live:
        meta += live_badge(r.live_label)
    parts.append('<div class="m">%s</div>' % meta)
    return "<div%s>%s</div>" % (_attrs(*pairs), "".join(parts))
