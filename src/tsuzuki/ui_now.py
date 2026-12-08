"""「あなたの番」の束（中央の列の一番上、#now）の断片。

束は「あなたの番」「動いている」「開いたまま（畳む）」の順。行は data-now（セッション）と、タスクに結び付いて
いれば data-now-task（フォルダー名）を持つ。行や中のボタンは data-session を持たない（一覧の行を選ぶ処理に
拾われないように）。時刻の文は画面が状態を確かめるたびに data-since（UNIX ミリ秒）から書き直す（app.js の
sinceText と同じ書き方）。
"""
import math
from typing import List, Optional

from tsuzuki.now import GROUPS, OPEN, REPLY, NowItem
from tsuzuki.ui_render import _attrs, _button, _e, _join, _n, live_badge
from tsuzuki.ui_tasks import _ticket_short

FOCUS = "窓へ移る"
SEEN = "見た"
SEEN_TITLE = "見たことにして、あなたの番から外す（次に応答が終わったら、また数える）"


def since_text(since: Optional[float], now: float) -> str:
    """その状態になってからの時間（「12分前から」）。分からなければ空。"""
    if since is None:
        return ""
    minutes = max(0, math.floor((now - since) / 60))
    if minutes < 1:
        return "1分以内"
    if minutes < 60:
        return "%d分前から" % minutes
    hours = minutes // 60
    if hours < 24:
        return "%d時間前から" % hours
    return "%d日前から" % (hours // 24)


def frag_now(items: List[NowItem], *, now: float) -> str:
    """束。動いている会話がなければ空（画面は #now を隠す）。"""
    if not items:
        return ""
    out = []
    for group, head in GROUPS:
        members = [it for it in items if it.group == group]
        if not members:
            continue
        rows = "".join(_row(it, now) for it in members)
        if group == OPEN:
            out.append('<details class="now-open"><summary class="now-h">%s <em>%s</em></summary>%s</details>' % (
                _e(head), _n(len(members)), rows))
        else:
            out.append('<div class="now-h">%s <em>%s</em></div>%s' % (_e(head), _n(len(members)), rows))
    return '<div class="now">%s</div>' % "".join(out)


def _row(it: NowItem, now: float) -> str:
    pairs = [("class", "now-row " + it.group), ("data-now", it.session_id)]
    if it.task:
        pairs.append(("data-now-task", it.task))
    title = _e(it.task_title if it.task else it.title)
    if it.task and it.ticket:
        title += '<span class="chip tk">%s</span>' % _e(_ticket_short(it.ticket))
    since = '<span%s>%s</span>' % (_attrs(("class", "since"), ("data-since", it.at_ms or "")),
                                    _e(since_text(it.since, now)))
    meta = _join([_e(it.place), _e(it.title) if it.task else "", since])
    buttons = _button(FOCUS, "btn", ("data-action", "now-focus"), ("data-now", it.session_id))
    if it.state == REPLY and it.at_ms is not None:
        buttons += _button(SEEN, "btn", ("data-action", "now-seen"), ("data-now", it.session_id),
                           ("data-at", it.at_ms), ("title", SEEN_TITLE))
    return '<div%s><div class="t">%s<span class="tt">%s</span></div><div class="mb"><div class="m">%s</div>' \
           '<div class="btns">%s</div></div></div>' % (_attrs(*pairs), live_badge(it.label), title, meta, buttons)
