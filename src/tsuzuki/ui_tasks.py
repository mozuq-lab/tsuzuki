"""タスクの HTML の断片。taskviews の形を HTML の文字列にする（台帳は読まない）。

ui_render と同じく、台帳と task.md から来た文字はすべてここでエスケープし（属性の値は引用符も）、インラインの
スクリプトと style 属性は出さない。画面のコピーの @ の形もここで作る（tasks.at_reference。画面の JavaScript は
組み立てない）。画面の JavaScript とは data-* 属性で約束する：一覧の行の data-task、カードの data-task・
data-mtime・data-size、操作のボタンの data-action（前からある resume・copy・open-doc・docs・card に、
task-stage・task-waiting・task-conversation・task-unlink・copy-picked・new-task・task-open・task-link・
task-settings・task-trash・task-copy-doc・ticket-url-edit・tasks-root-edit・tasks-readme・task-prep・form-cancel を足す）、
選ぶ欄の data-copy、「Claude で使う準備」のボタンの data-item。
"""
import os
import re
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from tsuzuki import subtasks as ST
from tsuzuki.render import fmt_local, render_inline, render_markdown, render_plain, render_pre
from tsuzuki.retention import iso_utc
from tsuzuki.resume import conversation_prompt, doc_prompt
from tsuzuki.tasks import (SHARED_DIR, STAGES, TaskFile, at_reference, no_waiting, stage_label, ticket_numbers,
                           within)
from tsuzuki.taskviews import (AFTER_HANDOFF_MANY, DOC_BUNDLE_LIMIT, STATUS_LABELS, WORK_FILES_LIMIT, DirStat, SubtaskView,
                              TaskDetail, TaskFileItem, TaskRow, TaskSessionItem)
from tsuzuki.taskversions import SectionDiff, VersionItem
from tsuzuki.taskwrite import short_name_of
from tsuzuki.ui_render import (Attr, _attrs, _badges, _button, _e, _filter_row, _join, _mtime, _n, _period, _size,
                                _tilde, live_badge)
from tsuzuki.workfile import FileText

FILE_CUT_NOTE = "先頭の 1MB だけ出しています。続きは VS Code で開いてください"  # workfile.TEXT_LIMIT で切ったとき
NO_PLACE_ID = 0  # 左の「場所なし」を選ぶときの場所の ID（台帳の場所の ID は 1 から）
# 左の状況：(サーバーの status, data-status の値, 言葉)。data-status の "" は既定（進行中と待ち）
STATUS_FILTERS = (("open", "", "進行中と待ち"), ("done", "done", "完了"), ("all", "all", "すべて"))
STATUS_HEADS = {"open": "進行中と待ち", "done": "完了", "all": "すべて"}
GROUPS = ("active", "waiting", "done")  # 一覧の見出しの順
HOW_LABELS = {"vscode": "VS Code", "vscode-terminal": "VS Code のターミナル", "terminal": "Terminal", "copy": "コピー"}
FROM_PR = "PR の記録から"
PR_SAID = "番号なし（本人の入力から）"  # 本人の入力からだけ分かった PR
STAGE_TO_PR = "段階を PR にする"
CURRENT_HEAD = "今のタスク"  # 一覧の一番上の見出し
NO_SUBTASKS = ("サブタスクはまだありません。task.md の「## サブタスク」に「- [ ] やること」の形で書くか、"
               "「＋ 足す」で足せます")
_BULLET_MARK = re.compile(r"^(?:[-*+]|[0-9]{1,9}[.)])[ \t]+")
NO_CURRENT = "task.md に現在地がありません"  # taskviews の注意と同じ文。現在地の枠の中に添える
NOT_IN_LEDGER = "台帳にない資料はコピーできません"
NOT_INDEXED = "task.md はまだ台帳に入っていません"
DOC_CONVERSATION = "この資料で新しい会話"
DOC_PROMPT_DEFAULT = "@{doc} を読んで、書かれている作業を進めてください。"  # config.Config.doc_conversation_prompt と同じ
# config.Config.subtask_conversation_prompt と同じ
SUBTASK_PROMPT_DEFAULT = "@{task_md} を読んで、サブタスク「{subtask}」を進めてください。"
CLEANUP_TIP = "名前が片付け候補の形（設定 cleanup_patterns）に合うファイルです。いらなければゴミ箱へ"
DOC_BUNDLE_SHOWN = 10  # 共通の資料とほかの場所の資料を、初めに見せる数（残りは「ほか N件を出す」で開く）
_PR_NUMBER = re.compile(r"/(\d+)/?$")
_LINK_SCHEMES = ("http://", "https://")


# ワークスペースの入力欄の注意書き（保存すると、Tsuzuki がワークスペースの folders の先頭に "." を足す）
WORKSPACE_NOTE = (
    '新しく決めたときと変えたときに保存すると、このファイルの folders の先頭に {"path": "."}（ワークスペースのある'
    'フォルダー）を足します。先頭にすでにあれば何もしません。新しい会話は、VS Code のターミナル・Terminal・コピーでは'
    'ワークスペースのあるフォルダーで、VS Code のパネルでは最初のフォルダーで始まるので、こうするとどれでも'
    'ワークスペースのあるフォルダーで始まります。ワークスペースのファイルがリポジトリの中にあると、その変更が Git に出ます。'
    'このワークスペースを VS Code で開いているときは、VS Code が窓を読み込み直し、パネルの会話が途切れることがあります。')


# 設定の短い名前の欄の注意書き（%s はタスクの日付。日付で始まらないフォルダー名では SHORT_NAME_NOTE_PLAIN）
SHORT_NAME_NOTE = "フォルダー名は「%s-短い名前」になります。変えると、フォルダーの名前が変わります"
SHORT_NAME_NOTE_PLAIN = "フォルダー名は「短い名前」になります。変えると、フォルダーの名前が変わります"


# カードの「Claude で使う準備」の項目：このタスクの会話を始めるフォルダーに置く物（この順に出す）
CARD_README, CARD_RULE, CARD_SKILLS, CARD_ALLOW = "readme", "rule", "skills", "allow"
CARD_PREP_ORDER = (CARD_README, CARD_RULE, CARD_SKILLS, CARD_ALLOW)


@dataclass(frozen=True)
class CardPrep:
    """カードの「Claude で使う準備」に出すもの。missing はまだ整っていない項目（CARD_*）、stale はあるが古い項目
    （CARD_README・CARD_RULE）、あとは表示用のパス（ホームの下は ~）：start は会話を始めるフォルダー、readme は
    置き場所の README.md、rule_file・skills_dir・allow_file は置く先。rule_line は古い決まりの文に足す1行
    （最後の改行なし。「1行をコピー」でコピーする）。"""
    missing: Tuple[str, ...]
    start: str = ""
    readme: str = ""
    rule_file: str = ""
    skills_dir: str = ""
    allow_file: str = ""
    note: str = ""
    stale: Tuple[str, ...] = ()
    rule_line: str = ""
    readme_missing: Tuple[str, ...] = ()  # 古い README にない節の名前（「## 」を除く）
    stale_skills: Tuple[str, ...] = ()  # 古いスキルの SKILL.md（表示用のパス）


def _card_prep(prep: Optional[CardPrep]) -> str:
    """カードの畳んだ一覧（初めは閉じている）。足りない項目がなければ何も出さない。"""
    if prep is None:
        return ""
    if prep.note:  # 置けない理由を1行だけ出す（項目は出さない）
        return '<div class="prep"><p class="prep-intro">%s</p></div>' % _e(prep.note)
    items = {
        CARD_README: ("決まりのファイル", "%s がありません" % prep.readme,
                      _button("置く", "btn", ("data-action", "tasks-readme"))),
        CARD_RULE: ("CLAUDE.local.md の決まり", "%s に、タスクの決まりを読む文を足します" % prep.rule_file,
                    _button("足す", "btn", ("data-action", "task-prep"), ("data-item", "rule"))),
        CARD_SKILLS: ("スキル", "task-start・task-handoff・session-recall を %s に置きます" % prep.skills_dir,
                      _button("置く", "btn", ("data-action", "task-prep"), ("data-item", "skills"))),
        CARD_ALLOW: ("書き込みの許可",
                     "%s の additionalDirectories に、タスクの置き場所を足します" % prep.allow_file,
                     _button("足す", "btn", ("data-action", "task-prep"), ("data-item", "allow"))),
    }
    stale = {
        CARD_README: ("決まりのファイル", "%s に%sの節がありません。末尾に足します" % (
                          prep.readme, "・".join("「%s」" % h for h in prep.readme_missing or ("作業用のファイル",))),
                      _button("足す", "btn", ("data-action", "tasks-readme"), ("data-mode", "section"))),
        CARD_RULE: ("CLAUDE.local.md の決まり", "%s に、作業用のファイルの1行を足します" % prep.rule_file,
                    _button("足す", "btn", ("data-action", "task-prep"), ("data-item", "rule"))
                    + _button("1行をコピー", "btn", ("data-action", "copy"), ("data-copy", prep.rule_line))),
        CARD_SKILLS: ("スキル", "%s に、今の手順がありません。上書きはしないので、消してから「置く」を"
                                "押すと、%s に今のスキルを置きます" % ("・".join(prep.stale_skills), prep.skills_dir),
                      _button("置く", "btn", ("data-action", "task-prep"), ("data-item", "skills"))),
    }
    shown = [key for key in CARD_PREP_ORDER if key in prep.missing or key in prep.stale]
    if not shown:
        return ""
    out = ['<details class="prep"><summary>Claude で使う準備：あと %sつ</summary>' % len(shown),
           '<p class="prep-intro">%s</p>' % _e(
               "このタスクの会話を始めるフォルダー（%s）に置きます。そこで始めた会話にだけ効き、"
               "ほかのプロジェクトの会話には効きません。" % prep.start)]
    for key in shown:
        if key in prep.missing:
            name, what, button = items[key]
            mark = "✗ " + name
        else:
            name, what, button = stale[key]
            mark = "△ %s（古い）" % name
        out.append('<div class="prep-item"><div class="prep-name">%s</div><div class="prep-what">%s</div>'
                   '<div class="prep-btns">%s</div></div>' % (_e(mark), _e(what), button))
    out.append("</details>")
    return "".join(out)


# 左：状況・場所・共通の資料

def frag_task_filters(counts: Dict[str, int], places: List[Tuple[Optional[int], str, int]], *, status: str,
                      place: Optional[int], shared_place: Optional[int], ticket_url: Optional[str] = None,
                      tasks_root: Optional[str] = None, home: str = "", tasks_root_value: str = "") -> str:
    """状況（進行中と待ち・完了・すべて）、場所（「すべて」が最初。場所のないタスクは「場所なし」で、ID は
    NO_PLACE_ID）、共通の資料（押すと資料の画面を共通の資料の場所で絞って開く）。places の場所の ID が None なら
    場所なし。place は選んでいる場所（None はすべて）。最後に、チケットのリンク先（設定 ticket_url。None は
    リポジトリの Issue）と、それを変える入力欄（初めは hidden）。その下に、タスクの置き場所（表示用の
    絶対パスの tasks_root（ホームの下は ~ で出す。None なら出さない）と、入力欄に入れる設定の値 tasks_root_value。"""
    out = ['<div class="ph">状況</div>']
    out += [_filter_row("data-status", value, label, _n(counts.get(key, 0)), key == status)
            for key, value, label in STATUS_FILTERS]
    out += ['<div class="ph">場所</div>',
            _filter_row("data-place", "", "すべて", _n(sum(n for _, _, n in places)), place is None)]
    for pid, label, n in places:
        value = NO_PLACE_ID if pid is None else pid
        out.append(_filter_row("data-place", value, label, _n(n), value == place))
    out.append('<div class="ph">共通の資料</div>')
    if shared_place is None:
        out.append('<div class="empty">%s/ はまだありません</div>' % SHARED_DIR)
    else:
        out.append('<div%s><span title="資料の画面で開く">%s</span></div>' % (
            _attrs(("class", "place"), ("data-action", "docs"), ("data-place", shared_place)), SHARED_DIR))
    out.append('<div class="ph">チケットのリンク先</div>')
    out.append('<div class="turl"><span>%s</span>%s</div>' % (
        _e(ticket_url) if ticket_url else "リポジトリの Issue（GitHub）",
        _button("変える", "btn", ("data-action", "ticket-url-edit"))))
    out.append(
        '<form id="ticket-url" class="ticket-url" autocomplete="off" hidden>'
        '<input name="url"%s placeholder="https://redmine.example.com/issues" spellcheck="false" maxlength="500">'
        '<div class="btns"><button type="submit" class="btn pri">保存</button>%s</div></form>' % (
            _attrs(("value", ticket_url or "")), _button("やめる", "btn", ("data-action", "form-cancel"))))
    if tasks_root is not None:
        out.append('<div class="ph">タスクの置き場所</div>')
        out.append('<div class="turl"><span>%s</span>%s</div>' % (
            _e(_tilde(tasks_root, home)), _button("変える", "btn", ("data-action", "tasks-root-edit"))))
        out.append(
            '<form id="tasks-root" class="ticket-url" autocomplete="off" hidden>'
            '<input name="path"%s placeholder="~/tasks" spellcheck="false" maxlength="1000">'
            '<div class="btns"><button type="submit" class="btn pri">保存</button>%s</div></form>' % (
                _attrs(("value", tasks_root_value)), _button("やめる", "btn", ("data-action", "form-cancel"))))
    return "".join(out)


# 中央：一覧

def frag_task_list(rows: List[TaskRow], *, selected: Optional[str], status: str) -> str:
    """上に件数と「一覧・ボード」の切り替えと「＋ 新しいタスク」、今のタスク（あれば一番上に1つ）、状況ごとの見出し
    （進行中・待ち・完了）の下に、rows の順（最後の動きの新しい順）で並べる。タスクがなくても「＋ 新しいタスク」は出す。"""
    head = "%s %s件 ・ 最近動いた順" % (STATUS_HEADS.get(status, STATUS_HEADS["open"]), _n(len(rows)))
    out = ['<div class="listhead"><span>%s</span>%s%s</div>' % (
        _e(head), view_switch(board=False), _button("＋ 新しいタスク", "btn", ("data-action", "new-task")))]
    if not rows:
        out.append('<div class="empty">タスクがありません</div>')
    current = [r for r in rows if r.current]
    if current:
        out.append('<div class="grp cur">%s</div>' % CURRENT_HEAD)
        out += [_task_row(r, r.name == selected) for r in current]
    for group in GROUPS:
        members = [r for r in rows if r.status == group and not r.current]
        if members:
            out.append('<div class="grp">%s %s</div>' % (STATUS_LABELS[group], _n(len(members))))
            out += [_task_row(r, r.name == selected) for r in members]
    return "".join(out)


def view_switch(*, board: bool) -> str:
    """タスクの一覧とボードの切り替え（今の表示のボタンは押した形で、押しても何もしない）。"""
    return '<span class="viewsw" role="group" aria-label="タスクの表示">%s%s</span>' % (
        _button("一覧", "vw" if board else "vw on", ("data-action", "task-board"), ("data-board", ""),
                ("aria-pressed", "false" if board else "true")),
        _button("ボード", "vw on" if board else "vw", ("data-action", "task-board"), ("data-board", "1"),
                ("aria-pressed", "true" if board else "false")))


def sub_progress(r: TaskRow) -> str:
    """サブタスクの進み具合（済み/全部）。サブタスクがなければ空。"""
    if not r.sub_total:
        return ""
    return '<span class="subp">%s</span>' % _e("サブタスク %s/%s" % (_n(r.sub_done), _n(r.sub_total)))


def _task_row(r: TaskRow, on: bool) -> str:
    """題・チケット・段階、場所・最後の動き・会話の数・PR・実行中、2行目（次の一手、待ちなら待っていること、
    どちらもなければ最新の要約）。"""
    if r.ticket:
        ticket = '<span class="chip tk">%s</span>' % _e(_ticket_short(r.ticket))
    else:
        ticket = '<span class="chip tk none">チケットなし</span>'
    meta = _join([_e(r.place_label), _e(fmt_local(r.last_at)), "会話 %s" % _n(r.n_sessions) if r.n_sessions else "",
                  _e("PR " + " ".join("#%s" % n for n in r.pr_numbers)) if r.pr_numbers else "",
                  sub_progress(r), _after_handoff(r.after_handoff)])
    if r.live:
        meta += live_badge(r.live_label)
    tip = [("title", "目的：" + r.purpose)] if r.purpose else []  # 似た題のタスクを、目的で見分ける
    return '<div%s><div class="t">%s%s%s</div><div class="m">%s</div>%s</div>' % (
        _attrs(("class", "row on" if on else "row"), ("data-task", r.name), *tip), _e(r.title), ticket,
        _stage_chip(r), meta, _line2(r))


def _after_handoff(n: int) -> str:
    """引き継ぎ（task.md の updated）の後の本人の入力の数。多ければ（AFTER_HANDOFF_MANY 回から）目立たせる。"""
    if not n:
        return ""
    cls = "after-handoff many" if n >= AFTER_HANDOFF_MANY else "after-handoff"
    return '<span class="%s">引き継ぎ後 %s回</span>' % (cls, _n(n))


def _ticket_short(ticket: str) -> str:
    """一覧のチケット：番号が取れれば「#番号」を並べ、取れなければ書かれたまま。"""
    numbers = ticket_numbers(ticket)
    return " ".join("#" + n for n in numbers) if numbers else ticket


def _stage_chip(r: TaskRow) -> str:
    pairs = [("class", "chip stage")]
    if r.stage_from_pr:  # task.md の段階より先の「PR」を、PR の記録から出している
        pairs.append(("title", FROM_PR))
    return "<span%s>%s</span>" % (_attrs(*pairs), _e(r.stage_label))


def _line2(r: TaskRow) -> str:
    wait = '<span class="chip wait">待ち</span>' if r.status == "waiting" else ""
    if not r.line2:
        return '<div class="r">%s</div>' % wait if wait else ""
    # 待ちの行の「待っていること」は印で分かるので、言葉を付けない
    label = "" if not r.line2_label or r.line2_label == "待っていること" else r.line2_label + "："
    return '<div class="r">%s%s</div>' % (wait, _e(label + r.line2))


# 右：タスクのカード

def frag_task_card(d: TaskDetail, *, resume_default: str, home: Optional[str] = None,
                   vscode_terminal: bool = False, prep: Optional[CardPrep] = None,
                   doc_prompt: str = DOC_PROMPT_DEFAULT, subtask_prompt: str = SUBTASK_PROMPT_DEFAULT) -> str:
    """タスクのカード：題と3つのボタン、目的、段階と待ち、サブタスク、現在地と次の一手、待っていること・
    決めたこと・チケット・ブランチと PR、会話、資料（3つの束）、一番下の「設定を変える」と「ゴミ箱に入れる」、
    注意の順。data-mtime は task.md の更新時刻を
    そのままの精度で（repr）持ち、段階と待ちの操作がそれを送り返す。home の下のパスは ~ で出す。
    vscode_terminal は拡張 Tsuzuki Terminal を入れてあるか（入れてあれば、新しい会話のボタンが1つ増える）。
    prep は「Claude で使う準備」（まだ整っていない項目があるときだけ、フィールドの下に畳んで出す）。
    doc_prompt は資料の行の「この資料で新しい会話」の依頼の雛形（設定 doc_conversation_prompt。{doc} に資料が入る）。
    依頼は行のボタン（data-prompt）に、開き方（data-hows）はカードに持たせ、入力欄は画面が行の下に作る。
    subtask_prompt はサブタスクから始める会話の依頼の雛形（subtask_box）。"""
    row = d.row
    boxed = [w for w in d.warnings if w == NO_CURRENT]
    notes = [w for w in d.warnings if w != NO_CURRENT]
    meta = _join([_e(row.ticket or "チケットなし"), _e(_tilde(d.path, home) if home else d.path) + _button(
                      "パスをコピー", "more", ("data-action", "copy"), ("data-copy", d.path))
                  + _button("Finder で開く", "more", ("data-action", "open-task")),
                  _e(_period(_date_iso(d.created), row.last_at, days=True)),
                  "会話 %s" % _n(row.n_sessions) if row.n_sessions else ""]) + _current_button(d.current)
    out = ["<div%s>" % _attrs(("class", "task-card"), ("data-task", row.name), ("data-mtime", repr(d.md_mtime)),
                              ("data-size", d.md_size),
                              *subtask_box(d.task_md, conversation_hows(resume_default, vscode_terminal), subtask_prompt)),
           '<div class="dh"><div class="head"><h4>%s</h4><div class="meta">%s</div></div><div class="btns">%s</div>'
           '</div>' % (_e(row.title), meta, _card_buttons(d, resume_default, vscode_terminal)),
           _purpose(d.sections.get("目的")),
           _steps(row, d.sections.get("待っていること"), d.stage_alias), _subtasks(d, home), _status_box(d, boxed), _fields(d),
           _versions(d), _card_prep(prep), _sessions(d.sessions), _documents(d, home, doc_prompt),
           _work_files(d, home, doc_prompt)]
    out.append(_foot(d, home))
    out += ['<div class="notice">%s</div>' % _e(note) for note in notes]
    out.append("</div>")
    return "".join(out)


def conversation_hows(default: str, vscode_terminal: bool) -> List[str]:
    """依頼を書き換えて始める会話（資料・サブタスク）の開き方：既定、拡張を入れてあれば VS Code のターミナル、コピー。"""
    return [default] + [how for how, on in (("vscode-terminal", vscode_terminal), ("copy", True)) if on and how != default]


def subtask_box(task_md: str, hows: Sequence[str], template: str) -> List[Attr]:
    """カードの外枠とボードの行が持つ、サブタスクから会話を始めるための値：開き方と、依頼の雛形。雛形の task.md は
    ここでパスに替え、{subtask} は画面が、押した札の文に替える。"""
    return [("data-hows", ",".join(hows)), ("data-sub-prompt", conversation_prompt(template, task_md))]


def _current_button(on: bool) -> str:
    """「今のタスク」の付け外し（台帳だけに書く）。"""
    if on:
        return _button("★ 今のタスク", "more cur on", ("data-action", "task-current"), ("data-on", "false"),
                       ("aria-pressed", "true"), ("title", "今のタスクから外す"))
    return _button("☆ 今のタスクにする", "more cur", ("data-action", "task-current"), ("data-on", "true"),
                   ("aria-pressed", "false"))


def _purpose(text: Optional[str]) -> str:
    """見出しとボタンの下の目的：カードの幅いっぱいに、全文を出す。文の途中の改行はつなぎ、文の終わりの改行・箇条書き・
    空行は残す。目的がなければ空。"""
    body = (text or "").strip()
    if not body:
        return ""
    if "\n" not in body:
        body = _BULLET_MARK.sub("", body)  # 1行だけなら、箇条書きの印は要らない
    return '<div class="purpose"><span class="lab">目的</span><div class="md">%s</div></div>' % render_markdown(
        body, breaks=True, reflow=True)


def _subtasks(d: TaskDetail, home: Optional[str]) -> str:
    """サブタスクの段：進み具合と「＋ 足す」（押すと入力欄を開く）、未着手・進行中・済みの3列のボード（やめたものは
    済みの列に、取り消し線で）。札は列へドラッグするか、札のボタンで動かす（task.md のその行の箱だけを書く）。
    完了したタスクで、サブタスクがなければ出さない。"""
    subs = d.subtasks
    if not subs and d.row.status == "done":
        return ""
    done, total = ST.progress([v.sub for v in subs])
    bar = ('<span class="subp">%s</span><progress class="subbar" value="%d" max="%d"></progress>'
           % (_e("%s/%s 済み" % (_n(done), _n(total))), done, total)) if total else ""
    head = '<div class="sec subhead">サブタスク %s%s</div>' % (bar, _button(
        "＋ 足す", "more", ("data-action", "subtask-add")))
    form = subtask_form("task.md の「## サブタスク」の最後に「- [ ] …」で足します")
    if not subs:
        return '<div class="subtasks">%s%s<div class="none">%s</div></div>' % (head, form, _e(NO_SUBTASKS))
    cols = []
    views = {v.sub.index: v for v in subs}
    for state, label in SUB_COLUMNS:
        members = sub_column([v.sub for v in subs], state)
        cards = "".join(subtask_card(sub, _subtask_extra(views[sub.index], d.path, home)) for sub in members) \
            or '<div class="none">なし</div>'
        cols.append('<div class="sub-col" data-state="%s"><div class="ch">%s <em>%s</em></div>%s</div>' % (
            state, label, _n(len(members)), cards))
    return '<div class="subtasks">%s%s<div class="sub-board">%s</div></div>' % (head, form, "".join(cols))


_STEP_MARKS = {"todo": "□", "doing": "▶", "done": "✓", "dropped": "－", None: "・"}
_SUB_MOVES = {"todo": (("doing", "▶ 始める"), ("done", "✓ 済み")), "doing": (("done", "✓ 済み"), ("todo", "↩ 未着手へ")),
              "done": (("todo", "↩ 戻す"),), "dropped": (("todo", "↩ 戻す"),)}


SUB_MORE = "文を直す・会話を始める・やめにする・消す"  # 札の「⋯」（押すと、札の下に欄を出す。欄は画面が作る）
SUB_COLUMNS = (("todo", "未着手"), ("doing", "進行中"), ("done", "済み"))  # サブタスクの列：(状態, 見出し)


def sub_column(subs: Sequence[ST.Subtask], state: str) -> List[ST.Subtask]:
    """state の列に並べるサブタスク（書いた順）。やめたものは、済みの列に入れる。"""
    return [s for s in subs if s.state == state or (state == "done" and s.state == "dropped")]


def subtask_form(hint: str) -> str:
    """サブタスクを足す入力欄（初めは hidden。「＋ 足す」で開く）。hint は、空の欄に薄く出す案内。"""
    return ('<form class="subtask-form" autocomplete="off" hidden><input%s>'
            '<button type="submit" class="btn pri">足す</button>'
            '<button type="button" class="btn" data-action="form-cancel">やめる</button></form>' % _attrs(
                ("name", "text"), ("maxlength", ST.MAX_TEXT), ("required", ""), ("aria-label", "足すサブタスク"),
                ("placeholder", hint)))


def subtask_card(sub: ST.Subtask, extra: str = "") -> str:
    """サブタスクの札：文、extra（カードでは、書かれた資料の札と補足の行）、状態を変えるボタンと「⋯」。data-text は書く前に
    サーバーが行の文と比べる（変わっていれば書かない）。カードとボードで使う。"""
    steps_done, steps_total = sub.steps
    steps = ' <span class="steps-n">%s</span>' % _e("%d/%d" % (steps_done, steps_total)) if steps_total else ""
    moves = "".join(_button(label, "more", ("data-action", "subtask-state"), ("data-state", state))
                    for state, label in _SUB_MOVES[sub.state]) + _button(
        "⋯", "more sub-more", ("data-action", "subtask-more"), ("aria-label", SUB_MORE), ("title", SUB_MORE))
    dropped = '<span class="tag dropped">やめた</span>' if sub.state == "dropped" else ""
    return '<div%s><div class="sx">%s%s%s</div>%s<div class="sbtns">%s</div></div>' % (
        _attrs(("class", "sub " + sub.state), ("draggable", "true"), ("data-sub", sub.index), ("data-text", sub.text)),
        dropped, render_inline(sub.text), steps, extra, moves)


def _subtask_extra(v: SubtaskView, task_dir: str, home: Optional[str]) -> str:
    """カードの札に足す物：書かれた資料の札（押すとタブで開く）と、補足の行。"""
    docs = "".join(_subtask_doc(doc.label, doc.item, task_dir, home) for doc in v.docs)
    notes = "".join('<div class="sn"><span class="mk">%s</span>%s</div>' % (_STEP_MARKS.get(step, "・"),
                                                                             render_inline(text))
                    for step, text in v.sub.notes)
    return ('<div class="sdocs">%s</div>' % docs if docs else "") + (
        '<div class="snotes">%s</div>' % notes if notes else "")


def _subtask_doc(label: str, item: TaskFileItem, task_dir: str, home: Optional[str]) -> str:
    """サブタスクに書かれた資料の札。行と同じく、台帳の資料は data-doc、タスクのフォルダーの作業用のファイルは
    data-file で開く。見つからないファイルは開けない。札に添えるパスは、home の下なら ~ で出す。"""
    pairs = [("class", "sdoc gone" if item.missing else "sdoc"),
             ("title", _tilde(item.path, home) if home else item.path)]
    if not item.missing:
        if item.doc_id is not None:
            pairs.append(("data-doc", item.doc_id))
        elif item.path != task_dir and within(item.path, task_dir):
            pairs.append(("data-file", os.path.relpath(item.path, task_dir)))
    return "<span%s>%s</span>" % (_attrs(*pairs), _e(label))


def _sub_line(item: TaskFileItem) -> str:
    """資料と作業用のファイルの行の2行目：そのファイルを書いたサブタスク（節の順。入りきらなければ「…」で切り、
    すべての文は title に出す）。サブタスクに書かれていなければ空（行は1行のまま）。"""
    if not item.subtasks:
        return ""
    tip = "\n".join("サブタスク：" + text for text in item.subtasks)
    return '<span class="subs" title="%s">▸ %s</span>' % (_e(tip), " ・ ".join(render_inline(t) for t in item.subtasks))


def _foot(d: TaskDetail, home: Optional[str]) -> str:
    """カードの一番下：「設定を変える」（題などの入力欄を開く）と「ゴミ箱に入れる」（押すと確かめてから、
    フォルダーごとゴミ箱へ動かす）。"""
    place = _tilde(d.path, home) if home else d.path
    confirm = "「%s」のフォルダー（%s）を、中のファイルごとゴミ箱に入れます。" % (d.row.title, place)
    if d.row.live:
        confirm += "このタスクの会話が実行中です。"
    return '<div class="foot">%s%s</div>' % (
        _button("設定を変える", "btn", ("data-action", "task-settings")),
        _button("ゴミ箱に入れる", "btn", ("data-action", "task-trash"), ("data-confirm", confirm)))


def _card_buttons(d: TaskDetail, default: str, vscode_terminal: bool = False) -> str:
    """新しい会話（拡張を入れてあり、既定がそれでなければ、VS Code のターミナルの分も）・@task.md をコピー・
    task.md を開く。会話は「会話」の行から開いて再開する。"""
    how = HOW_LABELS.get(default, default)
    buttons = [
        _button("新しい会話（%s）" % how, "btn", ("data-action", "task-conversation"), ("data-how", default)),
        *([_button("新しい会話（%s）" % HOW_LABELS["vscode-terminal"], "btn", ("data-action", "task-conversation"),
                   ("data-how", "vscode-terminal"))] if vscode_terminal and default != "vscode-terminal" else []),
        _button("@task.md をコピー", "btn pri", ("data-action", "copy"), ("data-copy", at_reference(d.task_md))),
        _button("task.md を開く", "btn", *([("title", NOT_INDEXED)] if d.task_md_doc_id is None else []),
                ("data-action", "open-doc"), ("data-doc", "" if d.task_md_doc_id is None else d.task_md_doc_id),
                ("data-how", "vscode"), disabled=d.task_md_doc_id is None),
    ]
    return "".join(buttons)


def _steps(row: TaskRow, waiting_text: Optional[str], alias: Optional[str] = None) -> str:
    """7つの段階（今の段階に cur、前の段階に done）と、待ちの付け外し（完了したタスクには出さない）。待ちの
    ボタンは、待っていることの入力欄（初めは hidden）を開く。PR の記録から段階を出しているときは、そう添える
    （押せば task.md に書く）。"""
    current = STAGES.index(row.stage) if row.stage in STAGES else -1
    steps = []
    for i, stage in enumerate(STAGES):
        cls = "stp cur" if i == current else "stp done" if i < current else "stp"
        steps.append(_button(stage_label(stage), cls, ("data-action", "task-stage"), ("data-stage", stage)))
    toggle = ""
    if row.status != "done":
        waiting = row.status == "waiting"
        toggle = _button("待ちを解く" if waiting else "待ちにする", "btn", ("data-action", "task-waiting"),
                         ("data-waiting", "false" if waiting else "true"))
    out = '<div class="steps">%s%s</div>' % ('<span class="arrow">›</span>'.join(steps), toggle)
    if row.stage_from_pr:
        out += '<div class="note">%s「PR」と出しています。%s</div>' % (FROM_PR, _button(
            STAGE_TO_PR, "more", ("data-action", "task-stage"), ("data-stage", "PR")))
    if alias is not None:
        out += '<div class="note">%s</div>' % _e("task.md の段階「%s」を PR と読んでいます" % alias)
    if row.status != "done":
        out += _waiting_form(row.status == "waiting", "" if no_waiting(waiting_text) else (waiting_text or "").strip())
    return out


def _waiting_form(waiting: bool, reason: str) -> str:
    """待ちにする・待ちを解くときに、task.md の「待っていること」へ書く文を入れる欄（待ちを解くときは、今の文を直す）。"""
    if waiting:
        lab, submit = "待っていることを直してから解きます（task.md の『待っていること』に書きます）", "待ちを解く"
    else:
        lab, submit = "何を待っていますか（task.md の『待っていること』に書きます）", "待ちにする"
    return ('<form%s autocomplete="off"><div class="lab">%s</div>'
            '<textarea name="reason" rows="4" maxlength="4000">%s</textarea>'
            '<div class="btns"><button type="submit" class="btn pri">%s</button>'
            '<button type="button" class="btn" data-action="form-cancel">やめる</button></div></form>' % (
                _attrs(("class", "waiting-form"), ("data-waiting", "false" if waiting else "true")) + " hidden",
                _e(lab), _e(reason), submit))


def _status_box(d: TaskDetail, notes: Sequence[str]) -> str:
    """現在地と次の一手（task.md の欄と、書いた日時）。task.md の後にセッションが動いていれば、その要約を下に
    足す。現在地がなければ、最新の要約を出してそのことを添える。"""
    current = (d.sections.get("現在地") or "").strip()
    following = (d.sections.get("次の一手") or "").strip()
    out = []
    if current:
        when = fmt_local(d.updated_at)
        label = "現在地（task.md ・ %s に更新）" % when if when else "現在地（task.md）"
        out.append('<div class="lab">%s%s</div>%s' % (_e(label), _long_mark(d, "現在地"), _markdown(current)))
    if current or following:
        out.append('<div class="lab">次の一手</div>%s' % (_markdown(following) if following
                                                          else '<div class="none">なし</div>'))
    if d.after:
        text, at = d.after
        when = fmt_local(at)
        word = "その後の会話の要約" if current else "最新の会話の要約"
        out.append('<div class="after"><div class="lab">%s</div><div class="body">%s</div></div>' % (
            _e("%s（%s）" % (word, when) if when else word), render_plain(text)))
    out += ['<div class="note">%s</div>' % _e(note) for note in notes]
    return '<div class="box">%s</div>' % "".join(out)


def _fields(d: TaskDetail) -> str:
    """待っていること・決めたこと・チケット（http・https のときだけ開くリンク）・ブランチと PR。"""
    waiting = d.sections.get("待っていること")
    decided = (d.sections.get("決めたこと") or "").strip()
    tickets = " ・ ".join((_link(label, url) if url else "") or _e(label) for label, url in d.ticket_links)
    prs = " ".join(_link(_pr_label(url), url) or _e(_pr_label(url)) for url in d.prs)
    if not prs and d.pr_said:
        prs = _e("PR " + PR_SAID)
    branch_pr = _join([_e(d.branch or "ブランチなし"), prs or "PR なし"])
    return "".join((
        _field("待っていること", "" if no_waiting(waiting) else _markdown(waiting.strip())),
        _field("決めたこと", _markdown(decided) if decided else "", mark=_long_mark(d, "決めたこと")),
        _field("チケット", tickets, empty="チケットなし"),
        _field("ブランチ・PR", branch_pr if d.branch or d.prs or d.pr_said else "", empty="ブランチなし ・ PR なし")))


def _field(label: str, value_html: str, *, empty: str = "なし", mark: str = "") -> str:
    if not value_html:
        return '<div class="kv"><div class="k">%s%s</div><div class="v none">%s</div></div>' % (label, mark, _e(empty))
    return '<div class="kv"><div class="k">%s%s</div><div class="v">%s</div></div>' % (label, mark, value_html)


def _long_mark(d: TaskDetail, name: str) -> str:
    """欄が長すぎる（taskversions.LONG_SECTION_CHARS 字を超える）ときの印。"""
    n = dict(d.long_sections).get(name)
    return '<span class="long">%s</span>' % _e("長い（%s字）" % _n(n)) if n else ""


def _versions(d: TaskDetail) -> str:
    """畳んだ「前の版との違い」：版を選ぶ欄と、選んだ版（初めは最新）とその前の版との、見出しごとの違い。
    版が2つ以上あるときだけ出す。"""
    if len(d.versions) < 2 or d.version_diff is None:
        return ""
    options = "".join("<option%s>%s</option>" % (
        _attrs(("value", v.id), *([("selected", "")] if i == 0 else [])),
        _e("%s の版%s" % (fmt_local(v.saved_at) or v.saved_at, "（最新）" if i == 0 else "")))
        for i, v in enumerate(d.versions[:-1]))  # 一番古い版は、前の版がないので選べない
    return ('<details class="md-diff"><summary>前の版との違い</summary>'
            '<label class="md-version-pick">版 <select%s>%s</select></label><div class="md-diff-body">%s</div>'
            '</details>' % (_attrs(("class", "md-version"), ("data-task", d.row.name)), options,
                            frag_task_diff(*d.version_diff)))


def frag_task_diff(this: VersionItem, prev: Optional[VersionItem], diffs: Sequence[SectionDiff]) -> str:
    """版（this）と前の版（prev）との、見出しごとの足した行（＋）と消した行（−）。"""
    if prev is None:
        return '<div class="none">前の版がありません</div>'
    head = '<div class="diff-when">%s</div>' % _e("%s の版と、その前（%s）の版との違い" % (
        fmt_local(this.saved_at) or this.saved_at, fmt_local(prev.saved_at) or prev.saved_at))
    if not diffs:
        return head + '<div class="none">空の行のほかに違いはありません</div>'
    parts = [head]
    for sec in diffs:
        lines = ['<div class="diff-del">%s</div>' % _e("− " + line) for line in sec.removed]
        lines += ['<div class="diff-add">%s</div>' % _e("＋ " + line) for line in sec.added]
        parts.append('<div class="diff-sec"><div class="diff-h">%s</div>%s</div>' % (_e(sec.heading), "".join(lines)))
    return "".join(parts)


def _documents(d: TaskDetail, home: Optional[str], doc_prompt: str = DOC_PROMPT_DEFAULT) -> str:
    """資料の束：印を付けた資料・このタスクのフォルダー（サブフォルダーは畳む）・共通の資料・ほかの場所の資料
    （どちらも初めは DOC_BUNDLE_SHOWN 件）。見出しに、選んだ資料の @ をまとめてコピーするボタン。"""
    root = os.path.dirname(d.path)
    # 共通の資料とほかの場所の資料は50件までしか並べないので、見出しの数は全体の数で出す
    total = len(d.pinned) + len(d.folder_files) + d.shared_total + d.other_total
    out = ['<div class="sec">資料 %s%s</div>' % (
        _n(total), _button("選んだファイルの @ をまとめてコピー", "more", ("data-action", "copy-picked")))]
    if d.pinned:
        copy_col = any(_is_other(item, d.path, root) for item in d.pinned)
        out.append(_fold("印を付けた資料", len(d.pinned)))
        out += [_doc_row(item, _place_name(item, d.path, root, home), home, pinned=True, copy_col=copy_col,
                         copy_to_task=_is_other(item, d.path, root), prompt=doc_prompt) for item in d.pinned]
    if d.folder_files:
        out.append(_fold("このタスクのフォルダー", len(d.folder_files)))
        out += _tree(d, d.folder_files, d.doc_dirs, "doc", lambda item: _doc_row(
            item, os.path.basename(item.rel_path), home, label=item.rel_path, prompt=doc_prompt))
    bundles = (("共通の資料", "shared", d.shared_docs, lambda item: os.path.relpath(item.path, root), d.shared_total,
                False),
               ("ほかの場所の資料", "other", d.other_docs, lambda item: _tilde(item.path, home) if home else item.path,
                d.other_total, True))
    for heading, key, items, shown, bundle_total, copy_to_task in bundles:
        if not items:
            continue
        out.append(_fold(heading, bundle_total))
        rows = [_doc_row(item, shown(item), home, copy_col=copy_to_task, copy_to_task=copy_to_task, prompt=doc_prompt)
                for item in items]
        note = ""
        if bundle_total > len(items):  # 共通の資料とほかの場所の資料は、新しい順に上限まで
            note = ('<div class="listnote">新しい順に%s件まで並べています（ほか %s件）</div>'
                    % (_n(DOC_BUNDLE_LIMIT), _n(bundle_total - len(items))))
        out += _more(rows, note, "more:" + key)
    if not total:
        out.append('<div class="empty">資料はありません</div>')
    return "".join(out)


def _fold(heading: str, count: int) -> str:
    return '<div class="fold">%s<span class="n">%s</span></div>' % (_e(heading), _n(count))


def _more(rows: List[str], note: str, key: str) -> List[str]:
    """初めの DOC_BUNDLE_SHOWN 行の後ろを、閉じた箱と「ほか N件を出す」（開くと「畳む」）にする。上限の添え書きは箱の中。"""
    if len(rows) <= DOC_BUNDLE_SHOWN:
        return rows + ([note] if note else [])
    rest = len(rows) - DOC_BUNDLE_SHOWN
    return rows[:DOC_BUNDLE_SHOWN] + [
        "<div%s hidden>" % _attrs(("class", "more-body"), ("data-key", key))] + rows[DOC_BUNDLE_SHOWN:] + [
        note + "</div>",
        '<button type="button" class="more" data-action="bundle-more" aria-expanded="false"><span class="lo">ほか %s件を出す'
        '</span><span class="lc">畳む</span></button>' % _n(rest)]


def _is_other(item: TaskFileItem, task_dir: str, root: str) -> bool:
    """ほかの場所の資料か（タスクのフォルダーの中でも、共通の資料でもない）。"""
    return not within(item.path, task_dir) and not within(item.path, os.path.join(root, SHARED_DIR))


def _place_name(item: TaskFileItem, task_dir: str, root: str, home: Optional[str]) -> str:
    """印の束のファイル名の列：フォルダーの中ならフォルダーからの相対パス、共通の資料は shared/…、ほかは ~ のパス。"""
    if within(item.path, task_dir):
        return os.path.relpath(item.path, task_dir)
    if within(item.path, os.path.join(root, SHARED_DIR)):
        return os.path.relpath(item.path, root)
    return _tilde(item.path, home) if home else item.path


def _tree(d: TaskDetail, items: Sequence[TaskFileItem], stats: Dict[str, DirStat], section: str,
          row: Callable[[TaskFileItem], str], base: str = "") -> List[str]:
    """base（タスクのフォルダーからの相対のフォルダー）の下の items を、直下のファイル（渡された順）、フォルダーの行
    （名前順。中は閉じた箱）の順に並べる。section は "doc" か "work"（開閉を覚える鍵の頭）。"""
    direct: List[TaskFileItem] = []
    groups: Dict[str, List[TaskFileItem]] = {}
    for item in items:
        rest = item.rel_path[len(base) + 1:] if base else item.rel_path
        head, sep, _ = rest.partition("/")
        if sep and head:  # 空の名前のフォルダー（/ で始まるパス）は作らず、直下に並べる
            groups.setdefault(head, []).append(item)
        else:
            direct.append(item)
    out = [row(item) for item in direct]
    for name in sorted(groups):
        rel = base + "/" + name if base else name
        stat = stats.get(rel) or DirStat(len(groups[name]), None)
        out.append(_dir_row(os.path.join(d.path, rel), rel, name, stat, section))
        out.append("<div%s hidden>" % _attrs(("class", "dir-body"), ("data-key", section + ":" + rel)))
        out += _tree(d, groups[name], stats, section, row, rel)
        out.append("</div>")
    return out


def _dir_row(path: str, rel: str, name: str, stat: DirStat, section: str) -> str:
    """フォルダーの行：開閉（行を押す。キーボードは中のボタン）、フォルダーの @、名前と中の数、一番新しい更新日時。
    列は、その段のファイルの行と同じ数だけ置く（選ぶ欄・印・関わり・大きさは空ける。狭いカードで関わりと大きさの
    列を省くので、空けた欄にも rl・sz の class を付ける）。"""
    ref = at_reference(path)
    label = "@ をコピー：%s/" % rel
    at = _button("@", "at", ("data-action", "copy"), ("data-copy", ref), ("aria-label", label), ("title", label))
    cls = "doc dc dir" if section == "doc" else "doc wk dir"
    return ('<div class="%s" data-action="dir-toggle"><span></span>%s<span></span><button type="button" class="dn" '
            'aria-expanded="false">%s/<span class="n">%s件</span></button><span class="rl"></span>'
            '<span class="tm">%s</span><span class="sz"></span></div>' % (
                cls, at, _e(name), _n(stat.count), _e(_mtime(stat.newest))))


def _file_name(text: str, tags: str = "") -> str:
    """ファイル名の列：フォルダーの部分（狭いときに先に切る）と名前に分ける。tags は後ろに付ける印（エスケープ済み）。"""
    folder, slash, base = text.rpartition("/")
    head = '<span class="fd">%s</span>' % _e(folder + slash) if slash else ""
    body = '<span class="fb">%s</span>' % _e(base) if base else ""
    return '<span class="fn">%s%s%s</span>' % (head, body, tags)


def _doc_row(item: TaskFileItem, name: str, home: Optional[str], *, label: Optional[str] = None, pinned: bool = False,
             copy_col: bool = False, copy_to_task: bool = False, prompt: str = DOC_PROMPT_DEFAULT) -> str:
    """資料の行：選ぶ欄・@・印（☆ / ★）・種類・題・ファイル名・関わり・更新日時・大きさ（copy_col なら最後に
    「タスクへコピー」の列。copy_to_task でない行は空ける）。name はファイル名の列の文字、label は読み上げの名前
    （省けば name）。冒頭は題の title に入れる。見つからない資料は、選ぶ欄と @ を止め、開けなくする。"""
    label = label or name
    ref = at_reference(item.path)
    off = " disabled" if item.missing else ""
    pick = "<input%s%s>" % (_attrs(("type", "checkbox"), ("class", "pick"), ("data-copy", ref),
                                   ("aria-label", "選ぶ：" + label)), off)
    at = _button("@", "at", ("data-action", "copy"), ("data-copy", ref), ("aria-label", "@ をコピー：" + label),
                 ("title", "@ をコピー：" + label), disabled=item.missing)
    pin = _pin_button(item.path, label, pinned)
    states = (["見つかりません"] if item.missing else []) + (["コピー済み"] if copy_to_task and item.copied else [])
    tags = "".join('<span class="tag %s">%s</span>' % ("missing" if state == "見つかりません" else "copied", state)
                   for state in states) + _cleanup(item, label) + _doc_conv(item, label, prompt)
    tip = "\n".join(t for t in [item.title, _tilde(item.path, home) if home else item.path, item.excerpt] + states if t)
    pairs = [("class", "p")] + ([("data-doc", item.doc_id)] if item.doc_id is not None and not item.missing else [])
    title = '<span%s><span class="tt">%s</span>%s</span>' % (
        _attrs(*pairs, ("title", tip)), _e(item.title), _file_name("" if name == item.title else name, tags))
    tail = ""
    if copy_col:
        tail = "<span></span>"
        if copy_to_task:
            attrs = [("data-action", "task-copy-doc")]
            attrs += [("data-doc", item.doc_id)] if item.doc_id is not None else [("title", NOT_IN_LEDGER)]
            tail = _button("タスクへコピー", "cp", *attrs, disabled=item.missing or item.doc_id is None)
    # サブタスクの行（2行目に置く）は「タスクへコピー」の列より前に入れる（狭いカードで、最後の子をその列として置くため）
    return '<div class="doc dc%s">%s%s%s<span class="ty">%s</span>%s%s%s%s</div>' % (
        " cpy" if copy_col else "", pick, at, pin, _e(item.kind_label), title, _file_meta(item), _sub_line(item), tail)


def _cleanup(item: TaskFileItem, label: str) -> str:
    """片付け候補の印と「ゴミ箱へ」（押すと確かめてから、そのファイルだけをゴミ箱へ動かす）。候補でなければ空。"""
    if not item.cleanup or item.missing:
        return ""
    confirm = "「%s」をゴミ箱に入れます。" % label
    return '<span class="tag cleanup" title="%s">片付け候補</span>%s' % (
        _e(CLEANUP_TIP), _button("ゴミ箱へ", "trash-file", ("data-action", "task-file-trash"), ("data-path", item.path),
                                 ("data-confirm", confirm), ("aria-label", "ゴミ箱へ：" + label)))


def _doc_conv(item: TaskFileItem, label: str, template: str) -> str:
    """「この資料で新しい会話」（押すと行の下に、依頼とモデルの入力欄を出す）。依頼の初めの文は、雛形の {doc} に
    この資料を入れたもの（resume.doc_prompt。@ の形もここで作る）。見つからないファイルには出さない。"""
    if item.missing:
        return ""
    return _button(DOC_CONVERSATION, "doc-conv", ("data-action", "doc-conversation"), ("data-path", item.path),
                   ("data-prompt", doc_prompt(template, item.path)),
                   ("aria-label", "%s：%s" % (DOC_CONVERSATION, label)))


def _pin_button(path: str, label: str, pinned: bool) -> str:
    """行の印のボタン（☆ / ★）。押すと印を付ける・外す（見つからないファイルでも外せる）。"""
    verb = "印を外す" if pinned else "印を付ける"
    return _button("★" if pinned else "☆", "pin", ("data-action", "task-pin"), ("data-path", path),
                   ("data-pin", "false" if pinned else "true"), ("aria-pressed", "true" if pinned else "false"),
                   ("aria-label", "%s：%s" % (verb, label)), ("title", verb))


def _file_meta(item: TaskFileItem) -> str:
    """行の右の3つの列：関わり・更新日時・大きさ（ないものは空の列）。"""
    return '<span class="rl">%s</span><span class="tm">%s</span><span class="sz">%s</span>' % (
        _e(item.relation or ""), _e(_mtime(item.mtime)), _e(_size(item.size)))


def _work_files(d: TaskDetail, home: Optional[str], doc_prompt: str = DOC_PROMPT_DEFAULT) -> str:
    """作業用のファイルの段：印を付けたファイル（付けた順）、このタスクのフォルダー（直下のファイル（新しい順）、
    フォルダーの行（名前順、中は閉じた箱））。資料の段と同じく、見出しの数を足すと段の数になる。ないとき、
    フォルダーを読む上限で切ってもいないときは出さない。"""
    if not d.work_files and not d.work_pinned and not d.folder_cut:
        return ""
    out = ['<div class="sec">作業用のファイル %s</div>' % _n(d.work_total)]
    if d.work_pinned:
        out.append(_fold("印を付けたファイル", len(d.work_pinned)))
        out += [_work_row(item, home, pinned=True, label=item.rel_path, prompt=doc_prompt) for item in d.work_pinned]
    rest = d.work_total - len(d.work_pinned)  # 印の束を除いた、並びの全部の数（300件で切る前）
    if d.work_files:
        out.append(_fold("このタスクのフォルダー", rest))
    out += _tree(d, d.work_files, d.work_dirs, "work", lambda item: _work_row(item, home, prompt=doc_prompt))
    if rest > len(d.work_files):
        out.append('<div class="listnote">新しい順に%s件まで並べています（ほか %s件）</div>'
                   % (_n(WORK_FILES_LIMIT), _n(rest - len(d.work_files))))
    if d.folder_cut:
        out.append('<div class="listnote">フォルダーのファイルが多いため、すべては並べていません</div>')
    return "".join(out)


def _work_row(item: TaskFileItem, home: Optional[str], *, pinned: bool = False, label: Optional[str] = None,
              prompt: str = DOC_PROMPT_DEFAULT) -> str:
    """作業用のファイルの行：選ぶ欄・@・印（☆ / ★）・拡張子・名前（押すと開く）・関わり・更新日時・大きさ。
    label があれば名前の列にそれ（フォルダーの部分つき。印の束はフォルダーの木の外に並ぶため）を出す。
    見つからないファイルは、選ぶ欄と @ を止め、開けなくする（印は外せる）。"""
    ref = at_reference(item.path)
    name = label or os.path.basename(item.path)
    off = " disabled" if item.missing else ""
    pick = "<input%s%s>" % (_attrs(("type", "checkbox"), ("class", "pick"), ("data-copy", ref),
                                   ("aria-label", "選ぶ：" + name)), off)
    at = _button("@", "at", ("data-action", "copy"), ("data-copy", ref), ("aria-label", "@ をコピー：" + name),
                 ("title", "@ をコピー：" + name), disabled=item.missing)
    # 台帳の資料は資料として開き、ほかはタスクのフォルダーからの相対パスで、タスクのタブに開く
    pairs = [("class", "p")]  # type: List[Attr]
    if not item.missing:
        pairs += [("data-doc", item.doc_id)] if item.doc_id is not None else [("data-file", item.rel_path)]
    pairs.append(("title", _tilde(item.path, home) if home else item.path))
    tags = ('<span class="tag missing">見つかりません</span>' if item.missing else "") + _cleanup(item, name) \
        + _doc_conv(item, name, prompt)
    return '<div class="doc wk">%s%s%s<span class="ty">%s</span><span%s>%s</span>%s%s</div>' % (
        pick, at, _pin_button(item.path, name, pinned), _e(item.ext.lstrip(".").upper()), _attrs(*pairs),
        _file_name(name, tags), _file_meta(item), _sub_line(item))


def frag_task_file(task: str, rel: str, path: str, content: FileText, *, home: Optional[str] = None) -> str:
    """作業用のファイルのタブ：資料の表示と同じ枠に、VS Code・Finder で開くボタンと @ のコピー。中身はテキストなら
    エスケープして <pre> に入れるだけ（HTML として描かない）。テキストでなければ中身は出さない。
    開くボタンはタスクの名前と相対パスだけを持つ（サーバーがフォルダーを読み直して引く）。"""
    name = os.path.basename(path)
    buttons = "".join(_button(label, cls, ("data-action", "open-task-file"), ("data-task", task), ("data-file", rel),
                              ("data-how", how))
                      for how, label, cls in (("vscode", "VS Code で開く", "btn pri"), ("finder", "Finder", "btn")))
    buttons += _button("@ をコピー", "btn", ("data-action", "copy"), ("data-copy", at_reference(path)))
    buttons += _button("探す", "btn", ("data-action", "find"))  # 右のカラムの中を探す欄（⌘F と同じ）
    when = _mtime(content.mtime)
    meta = _join([_e(os.path.splitext(name)[1].lstrip(".").upper()), _e(_size(content.size)),
                  _e(when + " 更新") if when else ""])
    if content.text is None:
        body = '<div class="empty">テキストでないため、中身は出しません。VS Code か Finder で開いてください</div>'
    else:
        body = '<div class="md">%s</div>' % render_pre(content.text)
        if content.cut:
            body = '<div class="docnote">%s</div>' % FILE_CUT_NOTE + body
    return ('<div class="doc-view"><div class="dh"><div class="head"><h4>%s</h4><div class="path">%s</div></div>'
            '<div class="btns">%s</div></div><div class="meta">%s</div>%s</div>' % (
                _e(name), _e(_tilde(path, home) if home else path), buttons, meta, body))


def _sessions(items: List[TaskSessionItem]) -> str:
    """結び付いたセッション（新しい順）。押すとセッションのカードを開く。根拠と確かさ（推定（弱）を含む）と、
    畳んだヘッドレスの子の数、「外す」。"""
    out = ['<div class="sec">会話 %s</div>' % _n(len(items))]
    for item in items:
        r = item.row
        when = fmt_local(r.ended_at)
        kids = '<span class="tiny">＋ヘッドレス %s</span>' % _n(item.n_children) if item.n_children else ""
        out.append('<div%s>%s<span class="pt">%s</span>%s<span class="ev">%s</span>%s%s</div>' % (
            _attrs(("class", "link"), ("data-action", "card"), ("data-session", r.id)), _badges(r), _e(r.title),
            '<span class="tiny">%s</span>' % _e(when) if when else "",
            _e(_join([item.rule_label, item.confidence_label])), kids,
            _button("外す", "more", ("data-action", "task-unlink"), ("data-session", r.id))))
    if not items:
        out.append('<div class="empty">まだ会話はありません</div>')
    return "".join(out)


# 右：新しいタスク

def frag_new_task(repos: List[Tuple[str, str]]) -> str:
    """新しいタスクの入力欄：題（必須）・短い名前（必須）・チケット番号・リポジトリ（場所の一覧から。
    repos は（パス、表示名））・ワークスペース（任意。設定の欄と同じ形）。送るのは画面の JavaScript（/api/task-new）で、フォームそのものは送らない。"""
    options = ['<option value="">なし</option>']
    options += ["<option%s>%s</option>" % (_attrs(("value", path), ("title", path)), _e(display))
                for path, display in repos]
    return (
        '<form id="new-task" class="new-task" autocomplete="off">'
        '<div class="dh"><div class="head"><h4>新しいタスク</h4></div></div>'
        '<label class="kv"><span class="k">題</span><input name="title" maxlength="200" required></label>'
        '<label class="kv"><span class="k">短い名前</span><input name="short_name" maxlength="80" '
        'placeholder="login-timeout" spellcheck="false" required></label>'
        '<div class="note">フォルダー名は「今日の日付-短い名前」になります。英小文字・数字・ハイフンがおすすめです'
        '（空白はハイフンにします）</div>'
        '<label class="kv"><span class="k">チケット</span><input name="ticket" maxlength="500" '
        'placeholder="#123, #456（任意）"></label>'
        '<div class="note">複数あるときは , で区切ります</div>'
        '<label class="kv"><span class="k">リポジトリ</span><select name="repo">%s</select></label>'
        '<label class="kv"><span class="k">ワークスペース</span><input%s></label>'
        '<div class="note">%s</div>'
        '<div class="btns"><button type="submit" class="btn pri">作る</button></div>'
        '</form>' % ("".join(options), _attrs(("name", "workspace"), ("maxlength", 1000), ("spellcheck", "false"),
                                              ("placeholder", "~/dev/app.code-workspace（任意）")),
                     _e(WORKSPACE_NOTE)))


# 右：タスクの設定

def frag_task_settings(name: str, tf: TaskFile, title: str, *, repos: List[Tuple[str, str]], mtime: float,
                       size: int) -> str:
    """タスクの設定の入力欄：題・短い名前（フォルダー名が YYYY-MM-DD- で始まればその後ろ、そうでなければ名前の
    まま）・チケット・リポジトリ（場所の一覧から。今の値が一覧になければ、先頭の近くに選んだ状態で足す）・
    ワークスペース。tf は task.md の今の値、title は今の題。data-mtime・data-size は読んだときの task.md の
    更新時刻（repr）と大きさで、送り返して、その後に書き換わっていないか確かめる。"""
    short = short_name_of(name)
    date = name[:-len(short) - 1] if short != name else ""  # short_name_of と同じく、YYYY-MM-DD- で始まるときだけ
    repo = tf.repo or ""
    paths = [path for path, _ in repos]
    options = ['<option value=""%s>なし</option>' % ("" if repo else " selected")]
    if repo and repo not in paths:
        options.append("<option%s>%s</option>" % (_attrs(("value", repo), ("title", repo)) + " selected", _e(repo)))
    for path, display in repos:
        options.append("<option%s>%s</option>" % (
            _attrs(("value", path), ("title", path)) + (" selected" if path == repo else ""), _e(display)))
    return (
        '<form%s autocomplete="off">'
        '<div class="dh"><div class="head"><h4>設定を変える</h4></div></div>'
        '<label class="kv"><span class="k">題</span><input%s></label>'
        '<label class="kv"><span class="k">短い名前</span><input%s></label>'
        '<div class="note">%s</div>'
        '<label class="kv"><span class="k">チケット</span><input%s></label>'
        '<div class="note">複数あるときは , で区切ります</div>'
        '<label class="kv"><span class="k">リポジトリ</span><select name="repo">%s</select></label>'
        '<label class="kv"><span class="k">ワークスペース</span><input%s></label>'
        '<div class="note">%s</div>'
        '<div class="btns"><button type="submit" class="btn pri">保存</button>'
        '<button type="button" class="btn" data-action="form-cancel">やめる</button></div>'
        "</form>" % (
            _attrs(("id", "task-settings"), ("class", "new-task task-settings"), ("data-task", name),
                   ("data-mtime", repr(mtime)), ("data-size", size)),
            _attrs(("name", "title"), ("value", title), ("maxlength", 200), ("required", "")),
            _attrs(("name", "short_name"), ("value", short), ("maxlength", 80), ("spellcheck", "false"),
                   ("required", "")),
            _e(SHORT_NAME_NOTE % date if date else SHORT_NAME_NOTE_PLAIN),
            _attrs(("name", "ticket"), ("value", tf.ticket or ""), ("maxlength", 500),
                   ("placeholder", "#123, #456（任意）")),
            "".join(options),
            _attrs(("name", "workspace"), ("value", tf.workspace or ""), ("maxlength", 1000), ("spellcheck", "false"),
                   ("placeholder", "~/dev/app.code-workspace（任意）")),
            _e(WORKSPACE_NOTE)))


# 部品

def _markdown(text: str) -> str:
    """task.md の欄（Markdown。render_markdown は入力をすべてエスケープしてから決まった書式だけをタグにする）。"""
    return '<div class="md">%s</div>' % render_markdown(text)


def _link(label: str, url: Optional[str]) -> str:
    """http・https の URL だけを、新しいタブで開くリンクにする（ほかは空。呼び出し側が文字で出す）。"""
    if not url or not url.lower().startswith(_LINK_SCHEMES):
        return ""
    return "<a%s>%s</a>" % (_attrs(("href", url), ("rel", "noopener noreferrer"), ("target", "_blank")), _e(label))


def _pr_label(url: str) -> str:
    m = _PR_NUMBER.search(url) or re.fullmatch(r"#([0-9]+)", url)
    return "PR #%s" % m.group(1) if m else url


def _date_iso(day: Optional[str]) -> Optional[str]:
    """task.md の日付（地方時の YYYY-MM-DD）を、その日の0時の UTC の ISO にする（_period が同じ日付で出す）。"""
    try:
        return iso_utc(time.mktime(time.strptime(day or "", "%Y-%m-%d")))
    except (ValueError, OverflowError, OSError):
        return None
