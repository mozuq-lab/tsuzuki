"""タスクの HTML の断片のテスト。断片は innerHTML でページに入るので、台帳と task.md から
来た文字のエスケープを特に確かめる。"""
import html as htmllib
import re
import time
import unittest
from html.parser import HTMLParser

from tsuzuki.render import fmt_local
from tsuzuki.retention import iso_utc
from tsuzuki.tasks import STAGES, TaskFile, stage_label
from tsuzuki.subtasks import parse_subtasks
from tsuzuki.taskviews import DirStat, SubtaskDoc, SubtaskView, TaskDetail, TaskFileItem, TaskRow, TaskSessionItem
from tsuzuki.config import Config
from tsuzuki.ui_tasks import (DOC_PROMPT_DEFAULT, NO_SUBTASKS, SUBTASK_PROMPT_DEFAULT, WORKSPACE_NOTE, CardPrep, at_reference, frag_new_task, frag_task_card, frag_task_settings, frag_task_filters,
                              frag_task_file, frag_task_list)
from tsuzuki.ui_board import frag_task_board
from tsuzuki.workfile import FileText
from tsuzuki.views import SessionRow
from tests.fixtures import sid, t

S1, S2, S3 = sid(1), sid(2), sid(3)
HOME = "/Users/me"
ROOT = "/Users/me/tasks"
TASK = ROOT + "/2026-11-20-a"
# 台帳や task.md から来うる悪意のある文字。タグにも属性にもならず、文字のまま出なければならない
EVIL = '<script>alert(1)</script>"\'><img src=x onerror=alert(1)>&amp;'
EVIL_NAME = '2026-11-20-x" onclick="alert(1)'
EVIL_FILE = '<img src=x onerror=alert(1)>"\'&amp;.md'
# 一覧の見出しの「一覧・ボード」（一覧を出しているとき）
LIST_SWITCH = ('<span class="viewsw" role="group" aria-label="タスクの表示"><button class="vw on" data-action="task-board" '
               'data-board="" aria-pressed="true">一覧</button><button class="vw" data-action="task-board" '
               'data-board="1" aria-pressed="false">ボード</button></span>')

ALLOWED_TAGS = {"div", "span", "em", "h4", "button", "br", "p", "ul", "ol", "li", "pre", "code", "blockquote", "hr",
                "table", "thead", "tbody", "tr", "th", "td", "strong", "a", "h1", "h2", "h3", "h5", "h6", "input",
                "form", "label", "select", "option", "textarea", "details", "summary", "progress"}
ALLOWED_ATTRS = {"class", "id", "disabled", "title", "href", "rel", "target", "align", "start", "aria-label", "type",
                 "aria-expanded", "aria-pressed", "role", "draggable", "max",
                 "name", "value", "required", "maxlength", "placeholder", "autocomplete", "spellcheck", "rows", "hidden", "selected"}


class Markup(HTMLParser):
    """断片を読み、開始タグ（名前と属性）と文字を集める。"""

    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.tags, self.chunks = [], []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.chunks.append(data)

    @property
    def text(self) -> str:
        return "".join(self.chunks)

    def values(self, name: str):
        return [attrs[name] for _, attrs in self.tags if name in attrs]

    def tags_with(self, name: str, value: str):
        return [(tag, attrs) for tag, attrs in self.tags if attrs.get(name) == value]


def day(iso: str) -> str:
    return fmt_local(iso).split(" ")[0]


def local_day(date: str) -> str:
    """task.md の日付（地方時）の、画面での日付。"""
    return day(iso_utc(time.mktime(time.strptime(date, "%Y-%m-%d"))))


def make_row(**kw) -> TaskRow:
    values = dict(name="2026-11-20-a", title="ログインのセッション切れを延ばす", ticket="#123", stage="実装",
                  stage_label="実装・テスト", stage_from_pr=False, status="active", place_id=4, place_label="web-app",
                  last_at=t(60 * 24 * 21), n_sessions=2, live=False, pr_numbers=[], line2_label="次の一手",
                  line2="結合テストを通す")
    values.update(kw)
    if "stage" in kw and "stage_label" not in kw:
        values["stage_label"] = stage_label(values["stage"])
    return TaskRow(**values)


def session_row(**kw) -> SessionRow:
    values = dict(id=S1, title="結合テストの失敗を直す", kind="interactive", place_id=4, place_display="dev/web-app",
                  ended_at=t(60 * 24 * 21), n_prompts=3, n_children=0, prs=[], summary="", summary_is_recap=False,
                  live=False, transcript_exists=True, place_label="web-app", live_label="")
    values.update(kw)
    return SessionRow(**values)


def session_item(rule="フォルダーで開始", confidence="confirmed", label="確定", n_children=0, **kw) -> TaskSessionItem:
    return TaskSessionItem(row=session_row(**kw), rule_label=rule, confidence=confidence, confidence_label=label,
                           n_children=n_children)


def file_item(path, *, rel_path=None, kind="other", kind_label="その他", title=None, excerpt="", relation=None,
              doc_id=None, missing=False, copied=False, ext="", mtime=None, size=None, cleanup=False) -> TaskFileItem:
    return TaskFileItem(path=path, rel_path=rel_path or path, kind=kind, kind_label=kind_label,
                        title=title or path.rsplit("/", 1)[-1], excerpt=excerpt, relation=relation, doc_id=doc_id,
                        missing=missing, copied=copied, ext=ext, mtime=mtime, size=size, cleanup=cleanup)


def conv(path: str, label: str) -> str:
    """行の「この資料で新しい会話」のボタン（依頼は既定の雛形から）。"""
    ref = at_reference(path).replace('"', "&quot;")
    return ('<button class="doc-conv" data-action="doc-conversation" data-path="%s" data-prompt="%s を読んで、書かれている'
            '作業を進めてください。" aria-label="この資料で新しい会話：%s">この資料で新しい会話</button>' % (path, ref, label))


def make_detail(*, stage="実装", stage_from_pr=False, warnings=(), file_path=None, row=None, **kw) -> TaskDetail:
    """2026-11-20-a のカードのデータ。セッションは確定の S1 と、推定（弱）の S2 の2つ。"""
    files = [file_item(TASK + "/task.md", rel_path="task.md", kind="cover", kind_label="表紙",
                       title="ログインのセッション切れを延ばす", doc_id=11),
             file_item(TASK + "/research-expiry.md", rel_path="research-expiry.md", kind="research",
                       kind_label="調査", title="期限はどこで決まるか", excerpt="期限は2か所で決まる", relation="作った",
                       doc_id=12)]
    if file_path is not None:
        files.append(file_item(file_path, rel_path=file_path[len(TASK) + 1:], kind="research", kind_label="調査"))
    values = dict(
        row=row or make_row(stage=stage, stage_from_pr=stage_from_pr),
        path=TASK, task_md=TASK + "/task.md", md_mtime=1795243515.25, md_size=321, task_md_doc_id=11,
        created="2026-11-20", updated_at="2026-11-21T09:40:00Z",
        sections={"目的": "期限を延ばす", "現在地": "単体テストを足した", "次の一手": "- 結合テストを通す",
                  "待っていること": "なし", "決めたこと": "延長は 8 時間"},
        after=None, warnings=list(warnings), ticket_links=[("#123", "https://github.com/o/web-app/issues/123")],
        branch="fix/session-timeout", prs=[], folder_files=files, folder_cut=False,
        shared_docs=[file_item(ROOT + "/shared/auth-overview.md", kind="notes", kind_label="メモ",
                               title="認証の全体像", relation="読んだ", doc_id=13)],
        other_docs=[file_item("/Users/me/dev/web-app/docs/api.md", kind="readme", kind_label="説明・規約",
                              title="API 一覧", relation="読んだ", doc_id=14)],
        sessions=[session_item(), session_item(id=S2, title="チケット 123 の古い会話", ended_at=t(10),
                                               rule="チケット番号", confidence="weak", label="推定（弱）")],
        repo="/Users/me/dev/web-app", shared_total=1, other_total=1)
    values.update(kw)
    return TaskDetail(**values)


class SafeMarkup:
    def assertSafe(self, fragment: str) -> Markup:
        """知っているタグと属性だけで、インラインのスクリプトも style 属性もイベント属性もないこと。"""
        lowered = fragment.lower()
        self.assertNotIn("<script", lowered)
        self.assertNotIn("<img", lowered)
        self.assertNotIn(" style=", lowered)
        m = Markup(fragment)
        for tag, attrs in m.tags:
            self.assertIn(tag, ALLOWED_TAGS, fragment)
            for name in attrs:
                self.assertTrue(name in ALLOWED_ATTRS or name.startswith("data-"), (tag, name, fragment))
        return m


class UiTasksTest(SafeMarkup, unittest.TestCase):

    def test_escapes_and_attributes(self):
        row = make_row(name="2026-11-20-a<b>", title='題 "x" <y>')
        html = frag_task_list([row], selected="2026-11-20-a<b>", status="open")
        self.assertIn('data-task="2026-11-20-a&lt;b&gt;"', html)
        self.assertIn("題 &quot;x&quot; &lt;y&gt;", html)
        self.assertNotIn(" style=", html)  # CSP で style 属性は止まる

    def test_card_stage_and_notes(self):
        html = frag_task_card(make_detail(stage="PR", stage_from_pr=True, warnings=["task.md に現在地がありません"]),
                              resume_default="vscode")
        self.assertIn('data-stage="PR"', html)
        self.assertRegex(html, r'class="stp cur"[^>]*data-stage="PR"')
        self.assertIn("PR の記録から", html)
        self.assertIn("task.md に現在地がありません", html)
        self.assertIn('data-copy="@/Users/me/tasks/2026-11-20-a/task.md"', html)
        self.assertIn("推定（弱）", html)  # make_detail に推定（弱）のセッションを1つ入れておく
        self.assertNotIn(" style=", html)

    def test_list_row_counts_prompts_after_the_handoff(self):
        def row_html(**kw):
            return frag_task_list([make_row(**kw)], selected=None, status="open")
        self.assertNotIn("引き継ぎ後", row_html())
        self.assertIn('<span class="after-handoff">引き継ぎ後 9回</span>', row_html(after_handoff=9))
        self.assertIn('<span class="after-handoff many">引き継ぎ後 10回</span>', row_html(after_handoff=10))

    def test_card_shows_the_difference_from_the_previous_version(self):
        from tsuzuki.taskversions import SectionDiff, VersionItem
        v3, v2, v1 = (VersionItem(3, "2026-11-21T09:40:00Z", 3.0, 10), VersionItem(2, "2026-11-21T08:00:00Z", 2.0, 9),
                      VersionItem(1, "2026-11-20T08:00:00Z", 1.0, 8))
        diff = (v3, v2, [SectionDiff("## 現在地", ["- 足した <b>"], ["- 消した"])])
        html = frag_task_card(make_detail(versions=[v3, v2, v1], version_diff=diff), resume_default="vscode")
        self.assertIn('<details class="md-diff"><summary>前の版との違い</summary>', html)
        self.assertIn('<select class="md-version" data-task="2026-11-20-a">', html)
        self.assertIn('<option value="3" selected="">', html)
        self.assertIn('<option value="2">', html)
        self.assertNotIn('<option value="1"', html)  # 一番古い版は、前の版がないので選べない
        self.assertIn('<div class="diff-h">## 現在地</div><div class="diff-del">− - 消した</div>'
                      '<div class="diff-add">＋ - 足した &lt;b&gt;</div>', html)
        self.assertNotIn("前の版との違い", frag_task_card(make_detail(versions=[v1], version_diff=(v1, None, [])),
                                                       resume_default="vscode"))

    def test_card_marks_long_sections(self):
        html = frag_task_card(make_detail(long_sections=[("現在地", 1200), ("決めたこと", 1500)]), resume_default="vscode")
        self.assertIn('<span class="long">長い（1,200字）</span>', html)
        self.assertIn('決めたこと<span class="long">長い（1,500字）</span>', html)

    def test_card_offers_to_write_pr_to_task_md(self):
        html = frag_task_card(make_detail(stage="PR", stage_from_pr=True), resume_default="vscode")
        self.assertRegex(html, r'<button[^>]*data-action="task-stage"[^>]*data-stage="PR"[^>]*>段階を PR にする</button>')
        html = frag_task_card(make_detail(stage="実装"), resume_default="vscode")
        self.assertNotIn("段階を PR にする", html)

    def test_card_says_how_the_stage_was_read_and_where_the_pr_came_from(self):
        html = frag_task_card(make_detail(stage="PR", stage_alias="レビュー<待ち>"), resume_default="vscode")
        self.assertIn("task.md の段階「レビュー&lt;待ち&gt;」を PR と読んでいます", html)
        html = frag_task_card(make_detail(prs=[], pr_said=True), resume_default="vscode")
        self.assertIn("PR 番号なし（本人の入力から）", html)
        html = frag_task_card(make_detail(prs=["#5", "https://github.com/o/r/pull/7"], pr_said=True),
                              resume_default="vscode")
        self.assertIn("PR #5", html)
        self.assertIn('href="https://github.com/o/r/pull/7"', html)
        self.assertNotIn("番号なし", html)

    def test_at_reference(self):
        self.assertEqual(at_reference("/Users/me/tasks/a/task.md"), "@/Users/me/tasks/a/task.md")
        self.assertEqual(at_reference("/Users/me/tasks/a/research a b.md"), '@"/Users/me/tasks/a/research a b.md"')
        self.assertEqual(at_reference('/Users/me/tasks/a/research "a b".md'), '@/Users/me/tasks/a/research "a b".md')

    def test_paths_with_spaces_and_quotes_stay_whole(self):
        html = frag_task_card(make_detail(file_path="/Users/me/tasks/2026-11-20-a/research a b.md"),
                              resume_default="vscode")
        self.assertIn('data-copy="@&quot;/Users/me/tasks/2026-11-20-a/research a b.md&quot;"', html)
        html = frag_task_card(make_detail(file_path='/Users/me/tasks/2026-11-20-a/research "a b".md'),
                              resume_default="vscode")
        self.assertIn('data-copy="@/Users/me/tasks/2026-11-20-a/research &quot;a b&quot;.md"', html)

    # @ の形

    def test_at_reference_other_spaces(self):
        self.assertEqual(at_reference("/r/a\tb.md"), '@"/r/a\tb.md"')
        self.assertEqual(at_reference("/r/全角　空白.md"), '@"/r/全角　空白.md"')
        self.assertEqual(at_reference("/r/日本語.md"), "@/r/日本語.md")

    def test_at_reference_lives_in_tasks(self):
        # @ の形は tasks に1つだけ置き、画面・新しい会話・tsuzuki task new が同じものを使う
        from tsuzuki import tasks
        self.assertIs(at_reference, tasks.at_reference)

    # 左：状況・場所・共通の資料

    def test_filters(self):
        counts = {"open": 4, "done": 12, "all": 16}
        places = [(3, "web-app", 2), (5, "billing-api", 1), (None, "場所なし", 1)]
        html = frag_task_filters(counts, places, status="open", place=None, shared_place=7)
        self.assertSafe(html)
        self.assertEqual(re.findall(r'<div class="ph">([^<]*)</div>', html), ["状況", "場所", "共通の資料", "チケットのリンク先"])
        self.assertIn('<div class="place on" data-status=""><span>進行中と待ち</span><em>4</em></div>', html)
        self.assertIn('<div class="place" data-status="done"><span>完了</span><em>12</em></div>', html)
        self.assertIn('<div class="place" data-status="all"><span>すべて</span><em>16</em></div>', html)
        self.assertIn('<div class="place on" data-place=""><span>すべて</span><em>4</em></div>', html)
        self.assertIn('<div class="place" data-place="3"><span>web-app</span><em>2</em></div>', html)
        self.assertIn('<div class="place" data-place="0"><span>場所なし</span><em>1</em></div>', html)  # 場所なしは 0
        # 共通の資料は、資料の画面を共通の資料の場所で絞って開く（既存の docs の操作）
        shared = Markup(html).tags_with("data-action", "docs")
        self.assertEqual(len(shared), 1)
        self.assertEqual(shared[0][1]["data-place"], "7")
        chosen = frag_task_filters(counts, places, status="done", place=3, shared_place=7)
        self.assertIn('<div class="place on" data-status="done">', chosen)
        self.assertIn('<div class="place on" data-place="3">', chosen)
        self.assertIn('<div class="place" data-place="">', chosen)
        self.assertIn('<div class="place on" data-place="0">', frag_task_filters(counts, places, status="all",
                                                                               place=0, shared_place=None))
        none = frag_task_filters(counts, [], status="open", place=None, shared_place=None)
        self.assertEqual(Markup(none).tags_with("data-action", "docs"), [])
        self.assertIn("shared/ はまだありません", none)

    def test_ticket_url_section(self):
        counts = {"open": 1, "done": 0, "all": 1}
        for value in (None, EVIL):
            with self.subTest(value):
                html = frag_task_filters(counts, [], status="open", place=None, shared_place=None, ticket_url=value)
                m = self.assertSafe(html)
                self.assertNotIn(EVIL, html)
                edit = m.tags_with("data-action", "ticket-url-edit")
                self.assertEqual(len(edit), 1)
                form = m.tags_with("id", "ticket-url")
                self.assertEqual(len(form), 1)
                self.assertEqual(form[0][0], "form")
                self.assertIn("hidden", form[0][1])
                self.assertEqual(len(m.tags_with("data-action", "form-cancel")), 1)
                field = m.tags_with("name", "url")
                self.assertEqual(len(field), 1)
                self.assertEqual(field[0][1]["placeholder"], "https://redmine.example.com/issues")
        none = frag_task_filters(counts, [], status="open", place=None, shared_place=None)
        self.assertIn("リポジトリの Issue（GitHub）", none)
        self.assertEqual(Markup(none).tags_with("name", "url")[0][1].get("value", ""), "")
        shown = frag_task_filters(counts, [], status="open", place=None, shared_place=None, ticket_url=EVIL)
        self.assertNotIn("リポジトリの Issue（GitHub）", shown)
        self.assertEqual(Markup(shown).tags_with("name", "url")[0][1]["value"], EVIL)

    def card_prep(self, missing, **kw):
        values = dict(start="~/dev/app", readme="~/tasks/README.md", rule_file="~/dev/app/CLAUDE.local.md",
                      skills_dir="~/dev/app/.claude/skills", allow_file="~/dev/app/.claude/settings.local.json")
        values.update(kw)
        return frag_task_card(make_detail(), resume_default="vscode", prep=CardPrep(missing=tuple(missing), **values))

    def test_card_prep_is_a_collapsed_list_between_the_fields_and_the_conversations(self):
        html = self.card_prep(["allow", "skills", "rule", "readme"])
        m = self.assertSafe(html)
        details = m.tags_with("class", "prep")
        self.assertEqual([t for t, _ in details], ["details"])
        self.assertNotIn("open", details[0][1])
        self.assertIn("<summary>Claude で使う準備：あと 4つ</summary>", html)
        self.assertIn('<p class="prep-intro">このタスクの会話を始めるフォルダー（~/dev/app）に置きます。'
                      'そこで始めた会話にだけ効き、ほかのプロジェクトの会話には効きません。</p>', html)
        self.assertEqual(re.findall(r'<div class="prep-name">([^<]*)</div>', html),
                         ["✗ 決まりのファイル", "✗ CLAUDE.local.md の決まり", "✗ スキル", "✗ 書き込みの許可"])
        self.assertEqual(re.findall(r'<div class="prep-what">([^<]*)</div>', html), [
            "~/tasks/README.md がありません",
            "~/dev/app/CLAUDE.local.md に、タスクの決まりを読む文を足します",
            "task-start・task-handoff・session-recall を ~/dev/app/.claude/skills に置きます",
            "~/dev/app/.claude/settings.local.json の additionalDirectories に、タスクの置き場所を足します"])
        self.assertEqual(len(m.tags_with("data-action", "tasks-readme")), 1)
        prep = m.tags_with("data-action", "task-prep")
        self.assertEqual([a["data-item"] for _, a in prep], ["rule", "skills", "allow"])
        self.assertEqual(re.findall(r'class="btn"[^>]*data-action="(?:tasks-readme|task-prep)"[^>]*>([^<]*)<', html),
                         ["置く", "足す", "置く", "足す"])
        self.assertLess(html.index("ブランチ・PR"), html.index('<details class="prep">'))
        self.assertLess(html.index('<details class="prep">'), html.index('<div class="sec">会話'))

    def test_card_prep_marks_stale_items_and_offers_to_add(self):
        html = self.card_prep(["skills"], stale=("readme", "rule"), rule_line="- 作業用のファイルの1行")
        m = self.assertSafe(html)
        self.assertIn("<summary>Claude で使う準備：あと 3つ</summary>", html)
        self.assertEqual(re.findall(r'<div class="prep-name">([^<]*)</div>', html),
                         ["△ 決まりのファイル（古い）", "△ CLAUDE.local.md の決まり（古い）", "✗ スキル"])
        self.assertEqual(re.findall(r'<div class="prep-what">([^<]*)</div>', html)[:2], [
            "~/tasks/README.md に「作業用のファイル」の節がありません。末尾に足します",
            "~/dev/app/CLAUDE.local.md に、作業用のファイルの1行を足します"])
        self.assertEqual([a.get("data-mode") for _, a in m.tags_with("data-action", "tasks-readme")], ["section"])
        self.assertEqual([a["data-item"] for _, a in m.tags_with("data-action", "task-prep")], ["rule", "skills"])
        self.assertEqual(re.findall(r'<div class="prep-btns">(.*?)</div>', html)[1],
                         '<button class="btn" data-action="task-prep" data-item="rule">足す</button>'
                         '<button class="btn" data-action="copy" data-copy="- 作業用のファイルの1行">1行をコピー</button>')
        self.assertNotIn('class="prep"', self.card_prep([], stale=()))

    def test_card_prep_marks_old_skills_and_says_they_are_not_overwritten(self):
        html = self.card_prep([], stale=("readme", "skills"), readme_missing=("引き継ぎを書くとき",),
                              stale_skills=("~/.claude/skills/task-start/SKILL.md",))
        self.assertEqual(re.findall(r'<div class="prep-name">([^<]*)</div>', html),
                         ["△ 決まりのファイル（古い）", "△ スキル（古い）"])
        self.assertEqual(re.findall(r'<div class="prep-what">([^<]*)</div>', html), [
            "~/tasks/README.md に「引き継ぎを書くとき」の節がありません。末尾に足します",
            "~/.claude/skills/task-start/SKILL.md に、今の手順がありません。上書きはしないので、"
            "消してから「置く」を押すと、~/dev/app/.claude/skills に今のスキルを置きます"])
        self.assertIn('data-action="task-prep" data-item="skills">置く</button>', html)

    def test_card_prep_shows_only_what_is_missing_and_nothing_when_complete(self):
        html = self.card_prep(["allow"])
        self.assertIn("<summary>Claude で使う準備：あと 1つ</summary>", html)
        self.assertEqual(html.count('<div class="prep-item">'), 1)
        self.assertEqual(Markup(html).tags_with("data-action", "tasks-readme"), [])
        self.assertNotIn('class="prep"', self.card_prep([]))
        self.assertNotIn('class="prep"', frag_task_card(make_detail(), resume_default="vscode"))

    def test_card_prep_note_is_one_escaped_line_without_items(self):
        html = frag_task_card(make_detail(), resume_default="vscode", prep=CardPrep(missing=(), note=EVIL))
        self.assertSafe(html)
        self.assertNotIn(EVIL, html)
        self.assertEqual(html.count('<p class="prep-intro">'), 1)
        self.assertNotIn("prep-item", html)
        self.assertNotIn("<details", html.split('class="prep"')[1].split("</div>")[0])

    def test_card_prep_escapes_hostile_paths(self):
        html = self.card_prep(["readme", "rule", "skills", "allow"], start=EVIL, readme=EVIL, rule_file=EVIL,
                              skills_dir=EVIL, allow_file=EVIL)
        self.assertSafe(html)
        self.assertNotIn(EVIL, html)

    def test_the_left_column_has_no_prep_block(self):
        html = frag_task_filters({"open": 1}, [], status="open", place=None, shared_place=None,
                                 tasks_root="/r", home=HOME, tasks_root_value="/r")
        self.assertNotIn("prep", html)
        self.assertNotIn("<details", html)
        self.assertNotIn("Claude で使う準備", html)

    def test_tasks_root_section(self):
        counts = {"open": 1, "done": 0, "all": 1}
        for value in ("~/tasks", EVIL):
            with self.subTest(value):
                html = frag_task_filters(counts, [], status="open", place=None, shared_place=None,
                                         tasks_root=value, home=HOME, tasks_root_value=value)
                m = self.assertSafe(html)
                self.assertNotIn(EVIL, html)
                self.assertIn("タスクの置き場所</div>", html)
                self.assertEqual(len(m.tags_with("data-action", "tasks-root-edit")), 1)
                form = m.tags_with("id", "tasks-root")
                self.assertEqual((len(form), form[0][0]), (1, "form"))
                self.assertIn("hidden", form[0][1])
                field = m.tags_with("name", "path")
                self.assertEqual((len(field), field[0][1]["value"], field[0][1]["placeholder"]),
                                 (1, value, "~/tasks"))
                self.assertEqual(len(m.tags_with("data-action", "form-cancel")), 2)  # チケットの欄と、この欄
        plain = frag_task_filters(counts, [], status="open", place=None, shared_place=None,
                                  tasks_root=ROOT, home=HOME, tasks_root_value="~/tasks")
        self.assertIn("<span>~/tasks</span>", plain)  # ホームの下は ~ で出す
        self.assertNotIn('class="note"', plain)
        self.assertEqual(Markup(plain).tags_with("data-action", "copy"), [])
        # 置き場所が決まっていない（設定を解けない）ときは、欄を出さない
        self.assertNotIn("tasks-root", frag_task_filters(counts, [], status="open", place=None, shared_place=None))

    # 中央：一覧

    def test_list_rows(self):
        rows = [make_row(live=True, n_sessions=4, pr_numbers=["134", "135"]),
                make_row(name="2026-11-21-b", title="お知らせ文", ticket=None, stage="調査", n_sessions=0,
                         line2_label="要約", line2="変更点を集めた"),
                make_row(name="2026-11-19-c", title="締め日の扱い", status="waiting", stage="調整",
                         line2_label="待っていること", line2="経理の回答"),
                make_row(name="2026-11-18-d", title="PR の記録から", stage="PR", stage_from_pr=True,
                         ticket="https://github.com/o/r/issues/77, #78")]
        html = frag_task_list(rows, selected="2026-11-21-b", status="open")
        m = self.assertSafe(html)
        head = re.search(r'<div class="listhead"><span>([^<]*)</span>(.*?)</div>', html)
        self.assertEqual(head.group(1), "進行中と待ち 4件 ・ 最近動いた順")
        self.assertEqual(head.group(2), LIST_SWITCH + '<button class="btn" data-action="new-task">＋ 新しいタスク</button>')
        self.assertEqual(re.findall(r'<div class="grp">([^<]*)</div>', html), ["進行中 3", "待ち 1"])
        self.assertEqual(m.values("data-task"), ["2026-11-20-a", "2026-11-21-b", "2026-11-18-d", "2026-11-19-c"])
        self.assertIn('<div class="row on" data-task="2026-11-21-b">', html)
        self.assertIn('<div class="row" data-task="2026-11-20-a">', html)
        first = html[html.index('data-task="2026-11-20-a"'):html.index('data-task="2026-11-21-b"')]
        self.assertIn('ログインのセッション切れを延ばす<span class="chip tk">#123</span>'
                      '<span class="chip stage">実装・テスト</span>', first)
        self.assertIn("web-app ・ %s ・ 会話 4 ・ PR #134 #135" % fmt_local(t(60 * 24 * 21)), first)
        self.assertIn('<span class="badge live">実行中</span>', first)
        self.assertIn('<div class="r">次の一手：結合テストを通す</div>', first)
        second = html[html.index('data-task="2026-11-21-b"'):]
        self.assertIn('<span class="chip tk none">チケットなし</span>', second)
        self.assertIn('<div class="r">要約：変更点を集めた</div>', second)
        self.assertNotIn("会話 0", second)
        waiting = html[html.index('data-task="2026-11-19-c"'):]
        self.assertIn('<div class="r"><span class="chip wait">待ち</span>経理の回答</div>', waiting)
        from_pr = html[html.index('data-task="2026-11-18-d"'):html.index('<div class="grp">待ち')]
        self.assertIn('<span class="chip tk">#77 #78</span>', from_pr)
        self.assertIn('<span class="chip stage" title="PR の記録から">PR</span>', from_pr)

    def test_list_groups_by_status(self):
        rows = [make_row(name="a", status="active"), make_row(name="w", status="waiting"),
                make_row(name="d", status="done", stage="完了")]
        html = frag_task_list(rows, selected=None, status="all")
        self.assertIn("<span>すべて 3件 ・ 最近動いた順</span>", html)
        self.assertEqual(re.findall(r'<div class="grp">([^<]*)</div>', html), ["進行中 1", "待ち 1", "完了 1"])
        done = frag_task_list([rows[2]], selected=None, status="done")
        self.assertIn("<span>完了 1件 ・ 最近動いた順</span>", done)
        self.assertNotIn('class="row on"', html)

    def test_empty_list_still_offers_a_new_task(self):
        html = frag_task_list([], selected=None, status="open")
        self.assertIn('data-action="new-task"', html)
        self.assertIn('<div class="empty">タスクがありません</div>', html)
        self.assertNotIn('class="grp"', html)

    # 右：タスクのカード

    def test_card_frame_and_header(self):
        d = make_detail()
        html = frag_task_card(d, resume_default="vscode")
        m = self.assertSafe(html)
        self.assertTrue(html.startswith('<div class="task-card" data-task="2026-11-20-a" data-mtime="1795243515.25" '
                                        'data-size="321" data-hows="vscode,copy" data-sub-prompt="@/Users/me/tasks/2026-11-20-a/'
                                        'task.md を読んで、サブタスク「{subtask}」を進めてください。">'), html[:300])
        self.assertIn("<h4>ログインのセッション切れを延ばす</h4>", html)
        meta = re.search(r'<div class="meta">(.*?)</div>', html).group(1)
        meta = re.sub(r"<button.*?</button>", "", meta)  # パスの後ろのコピーのボタンは別に調べる
        self.assertEqual(htmllib.unescape(meta), "#123 ・ %s ・ %s〜%s ・ 会話 2" % (
            TASK, local_day("2026-11-20"), day(t(60 * 24 * 21))))
        # 渡した home の下は ~ で出す
        tilde = frag_task_card(d, resume_default="vscode", home=HOME)
        self.assertIn(" ・ ~/tasks/2026-11-20-a<button", tilde)
        self.assertEqual(m.tags_with("class", "task-card")[0][1]["data-task"], "2026-11-20-a")

    def test_sessions_come_before_documents(self):
        html = frag_task_card(make_detail(), resume_default="vscode")
        sessions = html.index('<div class="sec">会話 2</div>')
        documents = html.index('<div class="sec">資料 ')
        self.assertLess(sessions, documents)
        self.assertLess(documents, html.index('class="foot"'))

    def test_card_copies_the_folder_path(self):
        d = make_detail()
        html = frag_task_card(d, resume_default="vscode", home=HOME)
        self.assertSafe(html)
        meta = re.search(r'<div class="meta">(.*?)</div>', html).group(1)
        self.assertIn('<button class="more" data-action="copy" data-copy="%s">パスをコピー</button>' % TASK, meta)
        self.assertIn('<button class="more" data-action="copy" data-copy="%s">パスをコピー</button>'
                      '<button class="more" data-action="open-task">Finder で開く</button>' % TASK, meta)
        self.assertIn("~/tasks/2026-11-20-a", meta)
        self.assertLess(meta.index("~/tasks/2026-11-20-a"), meta.index("パスをコピー"))

    def test_card_foot_has_the_trash_button(self):
        html = frag_task_card(make_detail(), resume_default="vscode", home=HOME)
        self.assertSafe(html)
        foot = html.rsplit('<div class="foot">', 1)[1]
        button = re.search(r"<button[^>]*>ゴミ箱に入れる</button>", foot).group(0)
        self.assertIn('data-action="task-trash"', button)
        confirm = htmllib.unescape(re.search(r'data-confirm="([^"]*)"', button).group(1))
        self.assertEqual(confirm, "「ログインのセッション切れを延ばす」のフォルダー（~/tasks/2026-11-20-a）を、"
                                  "中のファイルごとゴミ箱に入れます。")
        live = frag_task_card(make_detail(row=make_row(live=True)), resume_default="vscode", home=HOME)
        live_button = re.search(r"<button[^>]*>ゴミ箱に入れる</button>", live.rsplit('<div class="foot">', 1)[1])
        self.assertIn(htmllib.escape(confirm + "このタスクの会話が実行中です。"), live_button.group(0))
        evil = frag_task_card(make_detail(row=make_row(title=EVIL)), resume_default="vscode", home=HOME)
        self.assertSafe(evil)

    def test_mtime_keeps_full_precision(self):
        html = frag_task_card(make_detail(md_mtime=1795243515.1234567), resume_default="vscode")
        mtime = Markup(html).values("data-mtime")[0]
        self.assertEqual(mtime, repr(1795243515.1234567))
        self.assertEqual(float(mtime), 1795243515.1234567)

    def test_card_buttons(self):
        html = frag_task_card(make_detail(), resume_default="vscode")
        self.assertIn('<button class="btn" data-action="task-conversation" data-how="vscode">'
                      '新しい会話（VS Code）</button>', html)
        self.assertIn('<button class="btn pri" data-action="copy" data-copy="@%s/task.md">@task.md をコピー</button>'
                      % TASK, html)
        self.assertIn('<button class="btn" data-action="open-doc" data-doc="11" data-how="vscode">task.md を開く'
                      '</button>', html)
        self.assertIn('data-how="vscode-terminal">新しい会話（VS Code のターミナル）',
                      frag_task_card(make_detail(), resume_default="vscode-terminal"))
        self.assertIn('data-action="task-conversation" data-how="terminal">新しい会話（Terminal）',
                      frag_task_card(make_detail(), resume_default="terminal"))
        self.assertIn('data-action="task-conversation" data-how="copy">新しい会話（コピー）',
                      frag_task_card(make_detail(), resume_default="copy"))

    def test_card_has_a_vscode_terminal_button_when_the_extension_is_installed(self):
        extra = ('<button class="btn" data-action="task-conversation" data-how="vscode-terminal">'
                 '新しい会話（VS Code のターミナル）</button>')
        for default in ("vscode", "terminal", "copy"):
            with self.subTest(default=default):
                html = frag_task_card(make_detail(), resume_default=default, vscode_terminal=True)
                self.assertIn('data-action="task-conversation" data-how="%s">' % default, html)
                self.assertEqual(html.count("新しい会話（"), 2)
                start = html.index('data-action="task-conversation" data-how="%s"' % default)
                self.assertTrue(html[start:].split("</button>", 1)[1].startswith(extra))
                self.assertNotIn(extra, frag_task_card(make_detail(), resume_default=default))
                self.assertNotIn(extra, frag_task_card(make_detail(), resume_default=default, vscode_terminal=False))
        # 既定がもう VS Code のターミナルなら、新しい会話のボタンは1つだけ
        html = frag_task_card(make_detail(), resume_default="vscode-terminal", vscode_terminal=True)
        self.assertEqual(html.count("新しい会話（"), 1)
        self.assertEqual(html.count('data-how="vscode-terminal"'), 1)

    def test_card_has_no_resume_button(self):
        # タスクのカードに「続きから」はない（会話の行からセッションのカードを開いて再開する）
        for default in ("vscode", "vscode-terminal", "terminal", "copy"):
            with self.subTest(default=default):
                html = frag_task_card(make_detail(), resume_default=default)
                self.assertNotIn('data-action="resume"', html)
                self.assertNotIn("続きから", html)
                self.assertIn('class="btn pri" data-action="copy" data-copy="@%s/task.md"' % TASK, html)

    def test_card_buttons_for_a_new_task(self):
        # 作ったばかりのタスクのカード：会話がなく、task.md は台帳にまだない
        html = frag_task_card(make_detail(sessions=[], task_md_doc_id=None), resume_default="vscode")
        self.assertIn('<button class="btn pri" data-action="copy" data-copy="@%s/task.md">@task.md をコピー'
                      % TASK, html)
        self.assertIn('data-action="open-doc" data-doc="" data-how="vscode" disabled>task.md を開く', html)
        self.assertIn("まだ会話はありません", html)

    def test_card_stages_and_waiting(self):
        html = frag_task_card(make_detail(stage="実装"), resume_default="vscode")
        stages = re.findall(r'<button class="(stp[^"]*)" data-action="task-stage" data-stage="([^"]*)">'
                            r'([^<]*)</button>', html)
        self.assertEqual([s[1] for s in stages], list(STAGES))
        self.assertEqual([s[2] for s in stages], [stage_label(s) for s in STAGES])
        self.assertEqual([s[0] for s in stages], ["stp done"] * 3 + ["stp cur"] + ["stp"] * 3)
        self.assertIn('<button class="btn" data-action="task-waiting" data-waiting="true">待ちにする</button>', html)
        self.assertNotIn("PR の記録から", html)
        waiting = frag_task_card(make_detail(row=make_row(status="waiting")), resume_default="vscode")
        self.assertIn('<button class="btn" data-action="task-waiting" data-waiting="false">待ちを解く</button>', waiting)
        done = frag_task_card(make_detail(row=make_row(status="done", stage="完了")), resume_default="vscode")
        self.assertNotIn('data-action="task-waiting"', done)
        self.assertIn('class="stp cur" data-action="task-stage" data-stage="完了"', done)

    def test_waiting_form(self):
        html = frag_task_card(make_detail(), resume_default="vscode")
        self.assertEqual(html.count('class="waiting-form"'), 1)
        form = re.search(r'<form class="waiting-form" data-waiting="true" hidden[^>]*>(.*?)</form>', html).group(1)
        self.assertIn('<div class="lab">何を待っていますか（task.md の『待っていること』に書きます）</div>', form)
        self.assertIn('<textarea name="reason" rows="4" maxlength="4000"></textarea>', form)
        self.assertIn('<button type="submit" class="btn pri">待ちにする</button>', form)
        self.assertIn('<button type="button" class="btn" data-action="form-cancel">やめる</button>', form)
        self.assertLess(html.index('class="steps"'), html.index('class="waiting-form"'))
        waiting = frag_task_card(make_detail(row=make_row(status="waiting"), sections={"待っていること": EVIL}),
                                 resume_default="vscode")
        form = re.search(r'<form class="waiting-form" data-waiting="false" hidden[^>]*>(.*?)</form>', waiting).group(1)
        self.assertIn('<div class="lab">待っていることを直してから解きます（task.md の『待っていること』に書きます）</div>',
                      form)
        self.assertIn('rows="4" maxlength="4000">%s</textarea>' % htmllib.escape(EVIL), form)
        self.assertIn('>待ちを解く</button>', form)
        done = frag_task_card(make_detail(row=make_row(status="done", stage="完了")), resume_default="vscode")
        self.assertNotIn("waiting-form", done)
        # 「なし」は空の入力欄にする
        none = frag_task_card(make_detail(row=make_row(status="waiting"), sections={"待っていること": "なし"}),
                              resume_default="vscode")
        self.assertIn('maxlength="4000"></textarea>', none)

    def test_card_current_and_next(self):
        html = frag_task_card(make_detail(), resume_default="vscode")
        box = re.search(r'<div class="box">(.*?)</div><div class="kv">', html).group(1)
        self.assertIn('<div class="lab">現在地（task.md ・ %s に更新）</div>' % fmt_local("2026-11-21T09:40:00Z"), box)
        self.assertIn('<div class="md"><p>単体テストを足した</p></div>', box)
        self.assertIn('<div class="lab">次の一手</div><div class="md"><ul><li>結合テストを通す</li></ul></div>', box)
        self.assertNotIn("その後", box)
        after = frag_task_card(make_detail(after=("結合テストが通った", t(60 * 24 * 21))), resume_default="vscode")
        self.assertIn('<div class="after"><div class="lab">その後の会話の要約（%s）</div><div class="body">結合テストが'
                      '通った</div></div>' % fmt_local(t(60 * 24 * 21)), after)
        # 現在地がなければ、最新の要約を出し、そのことを添える
        bare = make_detail(sections={}, after=("最新の要約の文", t(5)), warnings=["task.md に現在地がありません"])
        html = frag_task_card(bare, resume_default="vscode")
        box = re.search(r'<div class="box">(.*?)</div><div class="kv">', html).group(1)
        self.assertIn('<div class="lab">最新の会話の要約（%s）</div><div class="body">最新の要約の文</div>' % fmt_local(t(5)),
                      box)
        self.assertIn('<div class="note">task.md に現在地がありません</div>', box)
        self.assertNotIn("現在地（", box)
        self.assertNotIn('class="notice"', html)  # 枠の中に添えたので、最後の注意には出さない

    def test_card_fields(self):
        html = frag_task_card(make_detail(prs=["https://github.com/o/web-app/pull/134"]), resume_default="vscode")
        self.assertEqual(re.findall(r'<div class="kv"><div class="k">([^<]*)</div>', html),
                         ["待っていること", "決めたこと", "チケット", "ブランチ・PR"])
        for part in ('<div class="k">待っていること</div><div class="v none">なし</div>',
                     '<div class="k">決めたこと</div><div class="v"><div class="md"><p>延長は 8 時間</p></div></div>',
                     '<div class="k">チケット</div><div class="v"><a href="https://github.com/o/web-app/issues/123" '
                     'rel="noopener noreferrer" target="_blank">#123</a></div>',
                     '<div class="k">ブランチ・PR</div><div class="v">fix/session-timeout ・ <a href="https://github.com/'
                     'o/web-app/pull/134" rel="noopener noreferrer" target="_blank">PR #134</a></div>'):
            self.assertIn(part, html)
        # 目的は欄には出さず、題の下に1行で出す
        self.assertEqual(html.count("期限を延ばす"), 1)
        self.assertIn('<div class="purpose"><span class="lab">目的</span><div class="md"><p>期限を延ばす</p></div></div>', html)
        none = frag_task_card(make_detail(row=make_row(ticket=None), ticket_links=[], branch=None,
                                          sections={"待っていること": "経理の回答\n- 締め日"}), resume_default="vscode")
        self.assertIn('<div class="k">チケット</div><div class="v none">チケットなし</div>', none)
        self.assertIn('<div class="k">ブランチ・PR</div><div class="v none">ブランチなし ・ PR なし</div>', none)
        self.assertIn('<div class="k">待っていること</div><div class="v"><div class="md"><p>経理の回答</p>\n<ul><li>締め日'
                      '</li></ul></div></div>', none)
        self.assertIn('<div class="k">決めたこと</div><div class="v none">なし</div>', none)

    def test_card_with_several_tickets(self):
        d = make_detail(row=make_row(ticket="#123, #456, Redmine 7"),
                        ticket_links=[("#123", "https://x.example/issues/123"), ("#456", "https://x.example/issues/456"),
                                      ("Redmine 7", None)])
        html = frag_task_card(d, resume_default="vscode")
        link = '<a href="https://x.example/issues/%s" rel="noopener noreferrer" target="_blank">#%s</a>'
        self.assertIn('<div class="k">チケット</div><div class="v">%s ・ %s ・ Redmine 7</div>'
                      % (link % ("123", "123"), link % ("456", "456")), html)
        self.assertNotIn("チケットを開く", html)
        evil = frag_task_card(make_detail(ticket_links=[(EVIL, None)]), resume_default="vscode")
        self.assertSafe(evil)

    def test_ticket_links_are_http_only(self):
        for url in ("javascript:alert(1)", "file:///etc/passwd", "vscode://x/y", "data:text/html,x"):
            with self.subTest(url=url):
                html = frag_task_card(make_detail(row=make_row(ticket=url), ticket_links=[(url, url)], prs=[url]),
                                      resume_default="vscode")
                self.assertSafe(html)
                self.assertNotIn("href", html)
                self.assertIn(htmllib.escape(url), html)  # リンクにはせず、文字として出す
        http = frag_task_card(make_detail(row=make_row(ticket="#9"), ticket_links=[("#9", "http://jira.example/9")]),
                              resume_default="vscode")
        self.assertIn('href="http://jira.example/9"', http)

    def test_card_with_only_folder_files_is_not_empty(self):
        # 資料がフォルダーのファイルだけのカードに、「資料はありません」を出さない
        d = make_detail(shared_docs=[], other_docs=[], shared_total=0, other_total=0)
        html = frag_task_card(d, resume_default="vscode")
        self.assertNotIn("資料はありません", html)
        empty = frag_task_card(make_detail(folder_files=[], shared_docs=[], other_docs=[], shared_total=0,
                                           other_total=0), resume_default="vscode")
        self.assertIn("資料はありません", empty)
        pinned_only = frag_task_card(make_detail(folder_files=[], shared_docs=[], other_docs=[], shared_total=0,
                                                 other_total=0, pinned=[make_detail().folder_files[1]]),
                                     resume_default="vscode")
        self.assertNotIn("資料はありません", pinned_only)

    def test_card_documents(self):
        missing = file_item("/Users/me/old/gone.md", missing=True, relation="名指し", doc_id=30)
        d = make_detail(folder_cut=True, other_docs=make_detail().other_docs + [missing], other_total=2)
        html = frag_task_card(d, resume_default="vscode")
        self.assertSafe(html)
        self.assertIn('<div class="sec">資料 5<button class="more" data-action="copy-picked">選んだファイルの @ をまとめてコピー'
                      '</button></div>', html)
        self.assertEqual(re.findall(r'<div class="fold">([^<]*)<span class="n">([^<]*)</span></div>', html),
                         [("このタスクのフォルダー", "2"), ("共通の資料", "1"), ("ほかの場所の資料", "2")])
        rows = re.findall(r'<div class="doc dc(?: cpy)?">(.*?)</div>', html, re.S)
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[1], (
            '<input type="checkbox" class="pick" data-copy="@{t}/research-expiry.md" '
            'aria-label="選ぶ：research-expiry.md">'
            '<button class="at" data-action="copy" data-copy="@{t}/research-expiry.md" '
            'aria-label="@ をコピー：research-expiry.md" title="@ をコピー：research-expiry.md">@</button>'
            '<button class="pin" data-action="task-pin" data-path="{t}/research-expiry.md" data-pin="true" '
            'aria-pressed="false" aria-label="印を付ける：research-expiry.md" title="印を付ける">☆</button>'
            '<span class="ty">調査</span>'
            '<span class="p" data-doc="12" title="期限はどこで決まるか\n{t}/research-expiry.md\n期限は2か所で決まる">'
            '<span class="tt">期限はどこで決まるか</span><span class="fn"><span class="fb">research-expiry.md</span>'
            + conv(TASK + "/research-expiry.md", "research-expiry.md") + '</span>'
            '</span><span class="rl">作った</span><span class="tm"></span><span class="sz"></span>').format(t=TASK))
        # ファイル名の列：共通の資料は置き場所からのパス、ほかの場所の資料はパス（フォルダーの部分と名前に分ける）
        self.assertIn('<span class="fn"><span class="fd">shared/</span><span class="fb">auth-overview.md</span><button',
                      rows[2])
        self.assertIn('<span class="fd">/Users/me/dev/web-app/docs/</span><span class="fb">api.md</span>', rows[3])
        tilde = frag_task_card(d, resume_default="vscode", home=HOME)
        self.assertIn('<span class="fd">~/dev/web-app/docs/</span><span class="fb">api.md</span>', tilde)
        # 冒頭は行に出さず、題の title に入れる。右の端の「@ コピー」はない
        self.assertNotIn(">期限は2か所で決まる<", html)
        self.assertNotIn("@ コピー</button>", html)
        # 見つからない資料：印を出し、選ぶ欄と @ を止め、開けない。☆ は押せる（印を外せるように）
        self.assertIn('<span class="tag missing">見つかりません</span>', rows[4])
        self.assertRegex(rows[4], r'title="gone\.md\n/Users/me/old/gone\.md\n見つかりません"')  # 題の title にも
        self.assertRegex(rows[4], r'<input type="checkbox" class="pick"[^>]* disabled>')
        self.assertRegex(rows[4], r'<button class="at"[^>]* disabled>@</button>')
        self.assertIn('<span class="p" title=', rows[4])
        self.assertNotRegex(rows[4], r'<button class="pin"[^>]* disabled')
        work = html[html.index('<div class="sec">作業用のファイル'):]
        self.assertIn("フォルダーのファイルが多いため、すべては並べていません", work)
        self.assertNotIn("（ほか", html)
        # 題がファイル名と同じなら、ファイル名の列を空ける（ファイル名の列に名前だけを出す所）
        plain = frag_task_card(make_detail(folder_files=[file_item(TASK + "/memo.md", rel_path="memo.md")]),
                               resume_default="vscode")
        self.assertIn('<span class="tt">memo.md</span><span class="fn"><button class="doc-conv"', plain)  # 名前は出さない
        other = frag_task_card(make_detail(other_docs=[file_item("/Users/me/x/memo.md")]), resume_default="vscode")
        self.assertIn('<span class="tt">memo.md</span><span class="fn"><span class="fd">/Users/me/x/</span>', other)

    def test_folders_fold_under_their_own_rows(self):
        when = 1795243515.0
        files = [file_item(TASK + "/task.md", rel_path="task.md", kind="cover", kind_label="表紙", title="題", doc_id=11),
                 file_item(TASK + "/old site/b/x.html", rel_path="old site/b/x.html", title="X"),
                 file_item(TASK + "/notes/m.md", rel_path="notes/m.md", title="M"),
                 file_item(TASK + "/old site/a.html", rel_path="old site/a.html", title="A")]
        dirs = {"old site": DirStat(2, when), "old site/b": DirStat(1, None), "notes": DirStat(1, None)}
        html = frag_task_card(make_detail(folder_files=files, doc_dirs=dirs), resume_default="vscode")
        self.assertSafe(html)
        folder = html[html.index("このタスクのフォルダー"):html.index("共通の資料")]
        self.assertIn('このタスクのフォルダー<span class="n">4</span>', folder)  # 見出しはフォルダーの中も数える
        # 直下のファイルの後に、フォルダーを名前順に。フォルダーの中は、閉じた箱に入れる
        order = re.findall(r'<span class="tt">([^<]*)</span>|class="dn" aria-expanded="false">([^<]*)<span', folder)
        self.assertEqual([a or b for a, b in order], ["題", "notes/", "M", "old site/", "A", "b/", "X"])
        self.assertIn('<div class="dir-body" data-key="doc:old site" hidden>', folder)
        self.assertIn('<div class="dir-body" data-key="doc:old site/b" hidden>', folder)
        self.assertEqual(folder.count('<div class="dir-body"'), 3)
        dirs_rows = re.findall(r'<div class="doc dc dir" data-action="dir-toggle">(.*?)</div>', folder)
        self.assertEqual(dirs_rows[1], (
            '<span></span><button class="at" data-action="copy" data-copy="@&quot;{t}/old site&quot;" '
            'aria-label="@ をコピー：old site/" title="@ をコピー：old site/">@</button><span></span>'
            '<button type="button" class="dn" aria-expanded="false">old site/<span class="n">2件</span></button>'
            '<span class="rl"></span><span class="tm">{w}</span><span class="sz"></span>').format(
                t=TASK, w=fmt_local(iso_utc(when))))
        self.assertIn('aria-label="@ をコピー：old site/b/"', dirs_rows[2])
        # フォルダーの中の行のファイル名の列は、名前だけ
        self.assertIn('<span class="tt">X</span><span class="fn"><span class="fb">x.html</span>%s</span>'
                      % conv(TASK + "/old site/b/x.html", "old site/b/x.html"), folder)
        # / で始まる相対パス（来ないはずの形）でも、空の名前のフォルダーを作らない
        odd = frag_task_card(make_detail(folder_files=[file_item("/x/a.md", rel_path="/x/a.md")]), resume_default="vscode")
        self.assertNotIn('class="dn"', odd)

    def work(self):
        when = 1795243515.0
        return [file_item(TASK + "/check-login.sql", rel_path="check-login.sql", ext=".sql", relation="書いた",
                          mtime=when, size=1200),
                file_item(TASK + "/result.csv", rel_path="result.csv", ext=".csv", doc_id=40, mtime=when, size=49152),
                file_item(TASK + "/Makefile", rel_path="Makefile"),
                file_item(TASK + "/sql/seed users.sql", rel_path="sql/seed users.sql", ext=".sql", mtime=when, size=3000)]

    def test_card_work_files(self):
        html = frag_task_card(make_detail(work_files=self.work(), work_total=4,
                                          work_dirs={"sql": DirStat(3, 1795243515.0)}), resume_default="vscode")
        self.assertSafe(html)
        section = html[html.index('<div class="sec">作業用のファイル 4</div>'):html.index('<div class="foot">')]
        self.assertLess(html.index('<div class="sec">資料 '), html.index("作業用のファイル 4"))
        self.assertNotIn("./", section)
        rows = re.findall(r'<div class="doc wk">(.*?)</div>', section)
        when = fmt_local(iso_utc(1795243515.0))
        self.assertEqual(rows[0], (
            '<input type="checkbox" class="pick" data-copy="@{t}/check-login.sql" aria-label="選ぶ：check-login.sql">'
            '<button class="at" data-action="copy" data-copy="@{t}/check-login.sql" '
            'aria-label="@ をコピー：check-login.sql" title="@ をコピー：check-login.sql">@</button>'
            '<button class="pin" data-action="task-pin" data-path="{t}/check-login.sql" data-pin="true" '
            'aria-pressed="false" aria-label="印を付ける：check-login.sql" title="印を付ける">☆</button>'
            '<span class="ty">SQL</span>'
            '<span class="p" data-file="check-login.sql" title="{t}/check-login.sql"><span class="fn">'
            '<span class="fb">check-login.sql</span>' + conv(TASK + "/check-login.sql", "check-login.sql") + '</span>'
            '</span><span class="rl">書いた</span><span class="tm">{w}</span><span class="sz">1KB</span>').format(
                t=TASK, w=when))
        self.assertIn('<span class="p" data-doc="40" title=', rows[1])
        self.assertIn('<span class="ty"></span>', rows[2])  # 拡張子のないファイル
        # sql/ は閉じたフォルダーの行。数は 300件で切る前の数
        self.assertIn('<div class="doc wk dir" data-action="dir-toggle"><span></span><button class="at"', section)
        self.assertIn('>@</button><span></span><button type="button" class="dn"', section)  # 印の列は空ける
        self.assertIn('class="dn" aria-expanded="false">sql/<span class="n">3件</span>', section)
        self.assertIn('<div class="dir-body" data-key="work:sql" hidden>', section)
        self.assertIn('data-copy="@&quot;%s/sql/seed users.sql&quot;"' % TASK, rows[3])
        self.assertNotIn("作業用のファイル", frag_task_card(make_detail(), resume_default="vscode"))

    def test_pinned_work_files_come_first_in_their_section(self):
        pinned = [file_item(TASK + "/api/login.http", rel_path="api/login.http", ext=".http", relation="書いた"),
                  file_item(TASK + "/gone.sql", rel_path="gone.sql", ext=".sql", missing=True)]
        html = frag_task_card(make_detail(work_files=self.work(), work_total=6, work_pinned=pinned,
                                          work_dirs={"sql": DirStat(3, 1795243515.0)}), resume_default="vscode")
        self.assertSafe(html)
        section = html[html.index('<div class="sec">作業用のファイル 6</div>'):html.index('<div class="foot">')]
        block = section[:section.index("check-login.sql")]
        self.assertIn('<div class="fold">印を付けたファイル<span class="n">2</span></div>', block)
        rows = re.findall(r'<div class="doc wk">(.*?)</div>', block)
        self.assertEqual(len(rows), 2)
        self.assertIn('data-pin="false" aria-pressed="true" aria-label="印を外す：api/login.http" title="印を外す">★',
                      rows[0])
        self.assertIn('<span class="p" data-file="api/login.http"', rows[0])
        self.assertIn('<span class="fd">api/</span><span class="fb">login.http</span>', rows[0])  # フォルダーも出す
        self.assertIn('<span class="ty">HTTP</span>', rows[0])
        self.assertIn('<span class="rl">書いた</span>', rows[0])
        # 見つからないファイルは開けず、選べず、@ も止める。印は外せる
        self.assertIn('<span class="tag missing">見つかりません</span>', rows[1])
        self.assertNotIn("data-file=", rows[1])
        self.assertIn('class="pick" data-copy="@%s/gone.sql" aria-label="選ぶ：gone.sql" disabled' % TASK, rows[1])
        self.assertRegex(rows[1], r'<button class="at"[^>]* disabled>@</button>')
        self.assertIn('aria-label="印を外す：gone.sql"', rows[1])
        self.assertNotRegex(rows[1], r'<button class="pin"[^>]* disabled')
        # 印の束の後に、いつもの並び
        self.assertLess(section.index("印を付けたファイル"), section.index("check-login.sql"))
        # 上限の添え書きは、印の束を除いた数で出す
        many = frag_task_card(make_detail(work_files=self.work(), work_total=312, work_pinned=pinned),
                              resume_default="vscode")
        self.assertIn("（ほか 306件）", many)
        # 作業用のファイルが印の束だけでも、段を出す
        only = frag_task_card(make_detail(work_pinned=pinned[1:], work_total=1), resume_default="vscode")
        self.assertIn('<div class="sec">作業用のファイル 1</div>', only)
        self.assertIn("印を付けたファイル", only)

    def test_doc_conversation_buttons(self):
        # 資料と作業用のファイルの行に「この資料で新しい会話」。雛形と開き方はカードに持たせる。見つからない行には出さない
        work = [file_item(TASK + "/a.http", rel_path="a.http", ext=".http"),
                file_item(TASK + "/gone.sql", rel_path="gone.sql", ext=".sql", missing=True)]
        html = frag_task_card(make_detail(work_files=work, work_total=2), resume_default="vscode",
                              doc_prompt="@{doc} を読んで")
        self.assertIn('data-hows="vscode,copy"', html)
        for path in (TASK + "/research-expiry.md", ROOT + "/shared/auth-overview.md", TASK + "/a.http"):
            self.assertIn('<button class="doc-conv" data-action="doc-conversation" data-path="%s" data-prompt="@%s を読んで"'
                          % (path, path), html)
        self.assertNotIn('data-action="doc-conversation" data-path="%s/gone.sql"' % TASK, html)
        both = frag_task_card(make_detail(), resume_default="terminal", vscode_terminal=True)
        self.assertIn('data-hows="terminal,vscode-terminal,copy"', both)
        self.assertIn('data-hows="copy"', frag_task_card(make_detail(), resume_default="copy"))
        self.assertIn('data-prompt="@%s/research-expiry.md を読んで、書かれている作業を進めてください。"' % TASK, both)
        self.assertEqual(DOC_PROMPT_DEFAULT, Config().doc_conversation_prompt)
        self.assertEqual(SUBTASK_PROMPT_DEFAULT, Config().subtask_conversation_prompt)

    def test_cleanup_candidates(self):
        # 片付け候補：印と「ゴミ箱へ」（確かめる文つき）。資料の行にも作業用のファイルの行にも。見つからなければ出さない
        doc = file_item(TASK + "/plan.before-edit.md", rel_path="plan.before-edit.md", title="計画", cleanup=True)
        work = [file_item(TASK + "/sub/a.sql.bak", rel_path="sub/a.sql.bak", ext=".bak", cleanup=True),
                file_item(TASK + "/gone.tmp", rel_path="gone.tmp", ext=".tmp", cleanup=True, missing=True)]
        base = make_detail()
        html = frag_task_card(make_detail(folder_files=base.folder_files + [doc], work_files=work, work_total=2),
                              resume_default="vscode")
        self.assertEqual(html.count('<span class="tag cleanup"'), 2)
        self.assertIn('<button class="trash-file" data-action="task-file-trash" data-path="%s/plan.before-edit.md" '
                      'data-confirm="「plan.before-edit.md」をゴミ箱に入れます。"' % TASK, html)
        self.assertIn('data-action="task-file-trash" data-path="%s/sub/a.sql.bak"' % TASK, html)
        self.assertNotIn('data-path="%s/gone.tmp" data-confirm' % TASK, html)
        self.assertNotIn("片付け候補", frag_task_card(make_detail(), resume_default="vscode"))

    def test_work_files_folder_heading(self):
        work = lambda html: html[html.index('<div class="sec">作業用のファイル'):]  # 資料の段にも同じ見出しがある
        folds = lambda html: re.findall(r'<div class="fold">([^<]*)<span class="n">([^<]*)</span></div>', work(html))
        pinned = [file_item(TASK + "/api/login.http", rel_path="api/login.http", ext=".http"),
                  file_item(TASK + "/gone.sql", rel_path="gone.sql", ext=".sql", missing=True)]
        # 印があるとき：印の束の後に、印のないファイルの見出し（数を足すと段の数）
        html = frag_task_card(make_detail(work_files=self.work(), work_total=6, work_pinned=pinned,
                                          work_dirs={"sql": DirStat(3, 1795243515.0)}), resume_default="vscode")
        self.assertEqual(folds(html), [("印を付けたファイル", "2"), ("このタスクのフォルダー", "4")])
        section = work(html)[work(html).index("このタスクのフォルダー"):]
        self.assertLess(section.index("check-login.sql"), section.index("sql/"))
        self.assertNotIn("api/login.http", section)  # 印の束の行は見出しの前
        # 印がないときも出す
        plain = frag_task_card(make_detail(work_files=self.work(), work_total=4), resume_default="vscode")
        self.assertEqual(folds(plain), [("このタスクのフォルダー", "4")])
        # 300件を超えるとき：数は切る前の数。添え書きは見出しの下
        many = frag_task_card(make_detail(work_files=self.work(), work_total=312, work_pinned=pinned),
                              resume_default="vscode")
        self.assertEqual(folds(many), [("印を付けたファイル", "2"), ("このタスクのフォルダー", "310")])
        self.assertLess(work(many).index("このタスクのフォルダー"), work(many).index("（ほか 306件）"))
        # 全部に印を付けたとき、ファイルがないときは出さない
        only = frag_task_card(make_detail(work_pinned=pinned[1:], work_total=1), resume_default="vscode")
        self.assertEqual(folds(only), [("印を付けたファイル", "1")])
        only_cut = frag_task_card(make_detail(folder_cut=True), resume_default="vscode")
        self.assertEqual(folds(only_cut), [])

    def test_work_rows_without_a_doc_open_as_files(self):
        html = frag_task_card(make_detail(work_files=self.work(), work_total=4), resume_default="vscode")
        rows = re.findall(r'<div class="doc wk">(.*?)</div>', html[html.index("作業用のファイル 4"):])
        self.assertIn('<span class="p" data-file="check-login.sql" title=', rows[0])
        self.assertNotIn("data-file", rows[1])  # 台帳の資料（data-doc="40"）は今のまま
        self.assertIn('data-doc="40"', rows[1])
        self.assertIn('data-file="sql/seed users.sql"', rows[3])

    def test_task_file_view(self):
        content = FileText("SELECT 1;\n" + EVIL, False, 1200, 1795243515.0)
        html = frag_task_file("2026-11-20-a", "sql/a b.sql", TASK + "/sql/a b.sql", content)
        m = self.assertSafe(html)
        self.assertIn(EVIL, m.text)  # 中身は文字として出る
        self.assertIn("<h4>a b.sql</h4>", html)
        self.assertIn('<div class="md"><pre>SELECT 1;\n', html)
        buttons = m.tags_with("data-action", "open-task-file")
        self.assertEqual([(b[1]["data-how"], b[1]["data-task"], b[1]["data-file"]) for b in buttons],
                         [("vscode", "2026-11-20-a", "sql/a b.sql"), ("finder", "2026-11-20-a", "sql/a b.sql")])
        self.assertEqual([b[1]["class"] for b in buttons], ["btn pri", "btn"])
        self.assertIn('@"%s/sql/a b.sql"' % TASK, m.values("data-copy"))
        self.assertEqual(len(m.tags_with("data-action", "find")), 1)  # 中を探す
        self.assertIn('<button class="btn" data-action="find">探す</button></div>', html)
        self.assertIn("SQL ・ 1KB ・ %s 更新" % fmt_local(iso_utc(1795243515.0)), html)
        self.assertNotIn("<iframe", html)
        self.assertNotIn('data-how="browser"', html)
        # ホームの下のパスは ~ で出す。名前は escape する
        home = frag_task_file(EVIL_NAME, EVIL_FILE, "/Users/me/tasks/x/" + EVIL_FILE,
                              FileText("", False, 0, 0.0), home="/Users/me")
        hm = self.assertSafe(home)
        self.assertIn("~/tasks/x/" + EVIL_FILE, hm.text)
        self.assertIn(EVIL_NAME, hm.values("data-task"))
        self.assertIn(EVIL_FILE, hm.values("data-file"))

    def test_task_file_view_without_text_or_cut(self):
        binary = frag_task_file("2026-11-20-a", "x.png", TASK + "/x.png", FileText(None, False, 10, 0.0))
        self.assertIn("テキストでないため、中身は出しません。VS Code か Finder で開いてください", binary)
        self.assertNotIn("<pre>", binary)
        self.assertEqual(len(self.assertSafe(binary).tags_with("data-action", "open-task-file")), 2)
        cut = frag_task_file("2026-11-20-a", "big.log", TASK + "/big.log", FileText("x", True, 5000000, 0.0))
        self.assertIn("先頭の 1MB だけ出しています。続きは VS Code で開いてください", cut)
        self.assertIn("<pre>x</pre>", cut)
        plain = frag_task_file("2026-11-20-a", "Makefile", TASK + "/Makefile", FileText("all:\n", False, 5, 0.0))
        self.assertIn('<div class="meta">5B ・ ', plain)  # 拡張子がなければ種類を出さない

    def test_work_files_notes(self):
        capped = frag_task_card(make_detail(work_files=self.work(), work_total=24, folder_cut=True),
                                resume_default="vscode")
        section = capped[capped.index("作業用のファイル 24"):]
        self.assertEqual(re.findall(r'<div class="listnote">([^<]*)</div>', section),
                         ["新しい順に300件まで並べています（ほか 20件）", "フォルダーのファイルが多いため、すべては並べていません"])
        self.assertIn('</div></div><div class="listnote">', section)  # 添え書きはフォルダーの箱の外、段の最後
        only_cut = frag_task_card(make_detail(folder_cut=True), resume_default="vscode")
        self.assertIn('<div class="sec">作業用のファイル 0</div>', only_cut)

    def test_work_file_names_are_escaped_and_quoted(self):
        evil = file_item(TASK + "/" + EVIL + "/" + EVIL_FILE, rel_path=EVIL + "/" + EVIL_FILE, ext=".md")
        spaced = file_item(TASK + '/a b/"x y".sql', rel_path='a b/"x y".sql', ext=".sql")
        html = frag_task_card(make_detail(work_files=[evil, spaced], work_total=2), resume_default="vscode")
        m = self.assertSafe(html)
        self.assertIn(EVIL_FILE, m.text)
        self.assertIn('@%s/a b/"x y".sql' % TASK, m.values("data-copy"))
        self.assertIn('@"%s/a b"' % TASK, m.values("data-copy"))  # フォルダーの @
        self.assertIn("work:a b", m.values("data-key"))

    def test_document_rows_show_when_and_size(self):
        item = file_item(TASK + "/research-x.md", rel_path="research-x.md", kind="research", kind_label="調査",
                         relation="作った", mtime=1795243515.0, size=6144)
        html = frag_task_card(make_detail(folder_files=[item]), resume_default="vscode")
        self.assertIn('<span class="rl">作った</span><span class="tm">%s</span><span class="sz">6KB</span>'
                      % fmt_local(iso_utc(1795243515.0)), html)

    def test_shared_and_other_show_ten_then_the_rest_on_request(self):
        many = [file_item(ROOT + "/shared/n%02d.md" % i, kind="notes", kind_label="メモ", doc_id=100 + i)
                for i in range(11)]
        html = frag_task_card(make_detail(shared_docs=many, shared_total=11), resume_default="vscode")
        self.assertSafe(html)
        shared = html[html.index("共通の資料"):html.index("ほかの場所の資料")]
        body = shared[shared.index('<div class="more-body" data-key="more:shared" hidden>'):]
        self.assertEqual(len(re.findall(r'<div class="doc dc">', shared)), 11)
        self.assertEqual(len(re.findall(r'<div class="doc dc">', body)), 1)
        self.assertIn("n10.md", body)
        self.assertIn('<button type="button" class="more" data-action="bundle-more" aria-expanded="false">'
                      '<span class="lo">ほか 1件を出す</span><span class="lc">畳む</span></button>', shared)
        ten = frag_task_card(make_detail(shared_docs=many[:10], shared_total=10), resume_default="vscode")
        self.assertNotIn("more-body", ten)
        self.assertNotIn("bundle-more", ten)
        other = frag_task_card(make_detail(other_docs=many, other_total=11), resume_default="vscode")
        self.assertIn('data-key="more:other"', other)

    def test_documents_heading_counts_all_not_capped(self):
        # 資料の見出しの数は、並べた数（50件まで）でなく全体の数。50件の添え書きは、残りを出したときに見える
        many = [file_item(ROOT + "/shared/n%d.md" % i, kind="notes", kind_label="メモ", doc_id=100 + i)
                for i in range(50)]
        d = make_detail(folder_files=[], shared_docs=many, shared_total=70, other_docs=[], other_total=0)
        html = frag_task_card(d, resume_default="vscode")
        self.assertIn('<div class="sec">資料 70', html)
        self.assertIn('共通の資料<span class="n">70</span>', html)
        self.assertIn("ほか 40件を出す", html)
        body = html[html.index('<div class="more-body"'):]
        self.assertIn('<div class="listnote">新しい順に50件まで並べています（ほか 20件）</div></div>', body)

    def test_pinned_bundle_comes_first(self):
        pinned = [file_item(TASK + "/sub/sum.md", rel_path="sub/sum.md", kind="research", kind_label="調査",
                            title="まとめ", doc_id=20),
                  file_item("/Users/me/dev/web-app/docs/x.md", kind="readme", kind_label="説明・規約", title="外",
                            doc_id=21),
                  file_item(ROOT + "/shared/s.md", kind="notes", kind_label="メモ", title="共通", doc_id=22)]
        html = frag_task_card(make_detail(pinned=pinned), resume_default="vscode", home=HOME)
        self.assertSafe(html)
        self.assertIn('<div class="sec">資料 7', html)  # 印の分も数える
        self.assertEqual(re.findall(r'<div class="fold">([^<]*)<span', html)[0], "印を付けた資料")
        block = html[html.index("印を付けた資料"):html.index("このタスクのフォルダー")]
        rows = re.findall(r'<div class="doc dc cpy">(.*?)</div>', block, re.S)
        self.assertEqual(len(rows), 3)
        self.assertIn('<button class="pin" data-action="task-pin" data-path="%s/sub/sum.md" data-pin="false" '
                      'aria-pressed="true" aria-label="印を外す：sub/sum.md" title="印を外す">★</button>' % TASK, rows[0])
        self.assertIn('<span class="fd">sub/</span><span class="fb">sum.md</span>', rows[0])
        self.assertIn('<span class="fd">~/dev/web-app/docs/</span><span class="fb">x.md</span>', rows[1])
        self.assertIn('<span class="fd">shared/</span><span class="fb">s.md</span>', rows[2])
        # タスクへコピーは、ほかの場所の資料の行だけ。ほかの行は、その列を空ける
        self.assertIn('data-action="task-copy-doc" data-doc="21"', rows[1])
        self.assertNotIn("task-copy-doc", rows[0] + rows[2])
        self.assertTrue(rows[0].endswith('<span class="sz"></span><span></span>'))
        # 印の束にほかの場所の資料がなければ、コピーの列を作らない
        own = frag_task_card(make_detail(pinned=pinned[:1]), resume_default="vscode")
        self.assertIn('<div class="doc dc">', own[own.index("印を付けた資料"):own.index("このタスクのフォルダー")])
        self.assertIn('data-pin="true" aria-pressed="false"', html)  # 印のない資料は ☆

    def test_card_sessions(self):
        items = [session_item(live=True, n_children=2),
                 session_item(id=S2, title="古い会話", rule="チケット番号", confidence="weak", label="推定（弱）"),
                 session_item(id=S3, title="親が別のヘッドレス", kind="headless", rule="子の会話から",
                              confidence="strong", label="推定（強）")]
        html = frag_task_card(make_detail(sessions=items), resume_default="vscode")
        self.assertIn('<div class="sec">会話 3</div>', html)
        rows = re.findall(r'<div class="link" data-action="card" data-session="([^"]*)">(.*?)</div>', html)
        self.assertEqual([r[0] for r in rows], [S1, S2, S3])
        self.assertEqual(rows[0][1], (
            '<span class="badge live">実行中</span><span class="pt">結合テストの失敗を直す</span><span class="tiny">%s</span>'
            '<span class="ev">フォルダーで開始 ・ 確定</span><span class="tiny">＋ヘッドレス 2</span>'
            '<button class="more" data-action="task-unlink" data-session="%s">外す</button>') % (
            fmt_local(t(60 * 24 * 21)), S1))
        self.assertIn('<span class="ev">チケット番号 ・ 推定（弱）</span>', rows[1][1])
        self.assertIn('<span class="badge headless">ヘッドレス</span>', rows[2][1])

    def test_card_notes_come_last(self):
        warnings = ["task.md の見出し情報を読めません", "段階の値を読めません: 実装中"]
        html = frag_task_card(make_detail(warnings=warnings), resume_default="vscode")
        notes = re.findall(r'<div class="notice">([^<]*)</div>', html)
        self.assertEqual(notes, warnings)
        self.assertTrue(html.endswith('<div class="notice">段階の値を読めません: 実装中</div></div>'), html[-200:])

    # 新しいタスク

    def test_new_task_form(self):
        html = frag_new_task([("/Users/me/dev/web-app", "dev/web-app"), ("/w/x", "x")])
        m = self.assertSafe(html)
        self.assertEqual(m.tags[0], ("form", {"id": "new-task", "class": "new-task", "autocomplete": "off"}))
        self.assertEqual([a["name"] for tag, a in m.tags if tag in ("input", "select")],
                         ["title", "short_name", "ticket", "repo", "workspace"])
        self.assertIn('<label class="kv"><span class="k">ワークスペース</span><input name="workspace" maxlength="1000" '
                      'spellcheck="false" placeholder="~/dev/app.code-workspace（任意）"></label>', html)
        self.assertIn('<div class="note">%s</div>' % htmllib.escape(WORKSPACE_NOTE, quote=True), html)
        self.assertIn("required", m.tags_with("name", "title")[0][1])
        self.assertIn("required", m.tags_with("name", "short_name")[0][1])
        self.assertNotIn("required", m.tags_with("name", "ticket")[0][1])
        self.assertEqual([a.get("value") for tag, a in m.tags if tag == "option"],
                         ["", "/Users/me/dev/web-app", "/w/x"])
        self.assertIn('<option value="/Users/me/dev/web-app" title="/Users/me/dev/web-app">dev/web-app</option>', html)
        self.assertIn('<button type="submit" class="btn pri">作る</button>', html)
        self.assertIn('<option value="">なし</option></select>', frag_new_task([]))
        form = self.assertSafe(html)
        self.assertEqual(form.tags_with("name", "ticket")[0][1]["placeholder"], "#123, #456（任意）")
        self.assertIn('<div class="note">複数あるときは , で区切ります</div>', html)

    # 設定を変える

    def test_settings_form(self):
        tf = TaskFile(title=EVIL, ticket=EVIL, repo=EVIL, workspace=EVIL)
        html = frag_task_settings(EVIL_NAME, tf, EVIL, repos=[("/w/x", "x")], mtime=1795243515.25, size=321)
        m = self.assertSafe(html)
        self.assertEqual(m.tags[0][0], "form")
        form = m.tags[0][1]
        self.assertEqual((form["id"], form["data-task"], form["data-mtime"], form["data-size"]),
                         ("task-settings", EVIL_NAME, "1795243515.25", "321"))
        self.assertEqual([a["name"] for tag, a in m.tags if tag in ("input", "select")],
                         ["title", "short_name", "ticket", "repo", "workspace"])
        self.assertEqual(m.tags_with("name", "title")[0][1]["value"], EVIL)
        self.assertEqual(m.tags_with("name", "short_name")[0][1]["value"], 'x" onclick="alert(1)')
        self.assertEqual(m.tags_with("name", "ticket")[0][1]["value"], EVIL)
        self.assertEqual(m.tags_with("name", "workspace")[0][1]["value"], EVIL)
        self.assertEqual(m.tags_with("name", "workspace")[0][1]["placeholder"], "~/dev/app.code-workspace（任意）")
        self.assertEqual(m.tags_with("name", "ticket")[0][1]["placeholder"], "#123, #456（任意）")
        self.assertIn('<div class="note">複数あるときは , で区切ります</div>', html)
        self.assertIn('<div class="note">新しく決めたときと変えたときに保存すると、このファイルの folders の先頭に '
                      '{&quot;path&quot;: &quot;.&quot;}（ワークスペースのあるフォルダー）を足します。先頭にすでにあれば何もしません。'
                      '新しい会話は、VS Code のターミナル・Terminal・コピーではワークスペースのあるフォルダーで、'
                      'VS Code のパネルでは最初のフォルダーで始まるので、こうするとどれでもワークスペースのあるフォルダーで始まります。'
                      'ワークスペースのファイルがリポジトリの中にあると、その変更が Git に出ます。'
                      'このワークスペースを VS Code で開いているときは、VS Code が窓を読み込み直し、パネルの会話が途切れることがあります。</div>', html)
        self.assertEqual(html.count('class="note"'), 3)
        self.assertNotIn("VS Code で開くときの場所", html)
        options = [a for tag, a in m.tags if tag == "option"]
        self.assertEqual([a.get("value") for a in options], ["", EVIL, "/w/x"])
        self.assertIn("selected", options[1])
        self.assertNotIn("selected", options[0])
        self.assertIn('<button type="submit" class="btn pri">保存</button>', html)
        self.assertIn('data-action="form-cancel">やめる</button>', html)
        # 今の repo が一覧にあれば、その option が選ばれ、足さない
        again = Markup(frag_task_settings("a", TaskFile(title="t", repo="/w/x"), "t", repos=[("/w/x", "x")],
                                          mtime=1.0, size=1))
        options = [a for tag, a in again.tags if tag == "option"]
        self.assertEqual([a.get("value") for a in options], ["", "/w/x"])
        self.assertIn("selected", options[1])
        # repo がなければ「なし」が選ばれる
        none = Markup(frag_task_settings("a", TaskFile(title="t"), "t", repos=[], mtime=1.0, size=1))
        self.assertIn("selected", [a for tag, a in none.tags if tag == "option"][0])

    def test_settings_form_short_name(self):
        # 題の次に短い名前の欄。日付のあるフォルダー名では日付の後ろを入れ、注意にそのタスクの日付を出す
        html = frag_task_settings("2026-11-19-serch-page", TaskFile(title="t"), "t", repos=[], mtime=1.0, size=1)
        m = self.assertSafe(html)
        self.assertEqual([a["name"] for tag, a in m.tags if tag in ("input", "select")][:2], ["title", "short_name"])
        field = m.tags_with("name", "short_name")[0][1]
        self.assertEqual((field["value"], field["maxlength"], field["spellcheck"]), ("serch-page", "80", "false"))
        self.assertIn("required", field)
        self.assertIn('<span class="k">短い名前</span>', html)
        self.assertIn('<div class="note">フォルダー名は「2026-11-19-短い名前」になります。'
                      '変えると、フォルダーの名前が変わります</div>', html)
        # 日付のないフォルダー名・日付だけのフォルダー名では、名前をまるごと入れ、注意に日付を出さない
        for name in ("notes", "2026-11-19"):
            html = frag_task_settings(name, TaskFile(title="t"), "t", repos=[], mtime=1.0, size=1)
            self.assertEqual(Markup(html).tags_with("name", "short_name")[0][1]["value"], name)
            self.assertIn('<div class="note">フォルダー名は「短い名前」になります。'
                          '変えると、フォルダーの名前が変わります</div>', html)

    def test_copy_to_task_button(self):
        missing = file_item("/Users/me/old/gone.md", missing=True, relation="名指し", doc_id=30)
        unknown = file_item("/Users/me/old/named.md", relation="名指し")  # 台帳にない（doc_id が None）
        done = file_item("/Users/me/dev/web-app/docs/done.md", doc_id=31, copied=True)
        d = make_detail(other_docs=make_detail().other_docs + [missing, unknown, done], other_total=4)
        html = frag_task_card(d, resume_default="vscode")
        self.assertEqual(html.count('data-action="task-copy-doc"'), 4)  # ほかの場所の資料の4行だけ
        for row in re.findall(r'<div class="doc dc">(.*?)</div>', html, re.S):
            self.assertNotIn("task-copy-doc", row)
        rows = re.findall(r'<div class="doc dc cpy">(.*?)</div>', html, re.S)
        self.assertEqual(len(rows), 4)
        self.assertTrue(rows[0].endswith('<button class="cp" data-action="task-copy-doc" data-doc="14">タスクへコピー'
                                         '</button>'))
        self.assertRegex(rows[1], r'data-action="task-copy-doc"[^>]* disabled>タスクへコピー')
        self.assertRegex(rows[2], r'<button class="cp" data-action="task-copy-doc" title="台帳にない資料はコピーできません" '
                                  r'disabled>タスクへコピー')
        self.assertIn('<span class="tag copied">コピー済み</span>', rows[3])
        self.assertIn("\nコピー済み\"", rows[3])
        self.assertNotIn("コピー済み", rows[0])

    def test_card_foot_order(self):
        html = frag_task_card(make_detail(), resume_default="vscode", home=HOME)
        foot = html[html.index('<div class="foot">'):]
        self.assertLess(foot.index('data-action="task-settings"'), foot.index('data-action="task-trash"'))
        self.assertIn("設定を変える</button>", foot)

    # サブタスク・目的・今のタスク

    def test_list_puts_the_current_task_first(self):
        rows = [make_row(name="a", title="A", purpose="期限を延ばす", sub_done=1, sub_total=3),
                make_row(name="w", title="W", status="waiting", current=True),
                make_row(name="d", title="D", status="done", stage="完了")]
        html = frag_task_list(rows, selected="w", status="all")
        m = self.assertSafe(html)
        self.assertEqual(m.values("data-task"), ["w", "a", "d"])
        self.assertEqual(re.findall(r'<div class="grp[^"]*">([^<]*)</div>', html), ["今のタスク", "進行中 1", "完了 1"])
        self.assertIn('<div class="grp cur">今のタスク</div><div class="row on" data-task="w">', html)
        a = html[html.index('data-task="a"'):html.index('data-task="d"')]
        self.assertIn('<div class="row" data-task="a" title="目的：期限を延ばす">', html)
        self.assertIn(' ・ <span class="subp">サブタスク 1/3</span>', a)
        self.assertNotIn("サブタスク", html[html.index('data-task="d"'):])  # サブタスクがなければ出さない

    def test_card_shows_the_whole_purpose_across_the_card(self):
        def purpose(text):
            html = frag_task_card(make_detail(sections={"目的": text, "現在地": "x"}), resume_default="vscode")
            # 見出しとボタンの枠（.dh）の外、段階の上に置く（ボタンの分だけ狭くならない）
            self.assertRegex(html, r'<div class="btns">(?:<button[^>]*>[^<]*</button>)+</div></div><div class="purpose">')
            body = html[html.index('<div class="purpose">'):html.index('<div class="steps">')]
            self.assertTrue(body.startswith('<div class="purpose"><span class="lab">目的</span><div class="md">'), body)
            return body[body.index('<div class="md">') + len('<div class="md">'):-len("</div></div>")]
        self.assertEqual(purpose("- 期限を **延ばす**\n- 夜間も切れない"),
                         "<ul><li>期限を <strong>延ばす</strong></li><li>夜間も切れない</li></ul>")
        # 文の途中の改行はつなぎ、文の終わりの改行と空行は残す
        self.assertEqual(purpose("ログインの期限を\n延ばす。\n夜間も切れない\n\n次の段落"),
                         "<p>ログインの期限を延ばす。<br>\n夜間も切れない</p>\n<p>次の段落</p>")
        self.assertEqual(purpose("- 期限を延ばす"), "<p>期限を延ばす</p>")  # 1行だけなら、箇条書きの印は出さない
        none = frag_task_card(make_detail(sections={"現在地": "x"}), resume_default="vscode")
        self.assertNotIn("purpose", none)

    def test_card_current_button(self):
        off = frag_task_card(make_detail(), resume_default="vscode")
        self.assertIn('会話 2<button class="more cur" data-action="task-current" data-on="true" aria-pressed="false">'
                      '☆ 今のタスクにする</button></div>', off)
        on = frag_task_card(make_detail(current=True), resume_default="vscode")
        self.assertIn('<button class="more cur on" data-action="task-current" data-on="false" aria-pressed="true" '
                      'title="今のタスクから外す">★ 今のタスク</button>', on)

    def subtask_views(self):
        subs = parse_subtasks("## サブタスク\n\n- [x] 期限の決まり方を調べる\n- [/] 延長の **設計** をまとめる\n"
                              "  - [x] 案を出す\n  - [ ] 決める\n  - 夜間の扱い\n- [ ] 結合テスト\n- [-] 古い案\n")
        research = make_detail().folder_files[1]
        work = file_item(TASK + "/check.sql", rel_path="check.sql", ext=".sql")
        gone = file_item(HOME + "/old/gone.md", missing=True, doc_id=30)
        docs = {0: [SubtaskDoc("research-expiry.md", research)],
                1: [SubtaskDoc("check.sql", work), SubtaskDoc("gone.md", gone)]}
        return [SubtaskView(sub=sub, docs=docs.get(sub.index, [])) for sub in subs]

    def test_card_subtask_board(self):
        html = frag_task_card(make_detail(subtasks=self.subtask_views()), resume_default="vscode", home=HOME)
        m = self.assertSafe(html)
        section = html[html.index('<div class="subtasks">'):html.index('<div class="box">')]
        self.assertLess(html.index('<div class="steps'), html.index('<div class="subtasks">'))
        self.assertIn('<div class="sec subhead">サブタスク <span class="subp">1/3 済み</span><progress class="subbar" '
                      'value="1" max="3"></progress><button class="more" data-action="subtask-add">＋ 足す</button></div>',
                      section)
        self.assertIn('<form class="subtask-form" autocomplete="off" hidden><input name="text" maxlength="300" required="" '
                      'aria-label="足すサブタスク"', section)
        cols = re.findall(r'<div class="sub-col" data-state="(\w+)"><div class="ch">([^<]*)<em>(\d+)</em>', section)
        self.assertEqual(cols, [("todo", "未着手 ", "1"), ("doing", "進行中 ", "1"), ("done", "済み ", "2")])
        cards = [(a["class"], a["data-sub"], a["data-text"]) for tag, a in m.tags if "data-sub" in a]
        self.assertEqual(cards, [("sub todo", "2", "結合テスト"), ("sub doing", "1", "延長の **設計** をまとめる"),
                                 ("sub done", "0", "期限の決まり方を調べる"), ("sub dropped", "3", "古い案")])
        doing = section[section.index('data-sub="1"'):section.index('data-sub="0"')]
        self.assertIn('<div class="sx">延長の <strong>設計</strong> をまとめる <span class="steps-n">1/2</span></div>', doing)
        self.assertIn('<div class="sdocs"><span class="sdoc" title="{t}/check.sql" data-file="check.sql">check.sql</span>'
                      '<span class="sdoc gone" title="~/old/gone.md">gone.md</span></div>'.format(t="~/tasks/2026-11-20-a"),
                      doing)
        self.assertIn('<div class="snotes"><div class="sn"><span class="mk">✓</span>案を出す</div><div class="sn">'
                      '<span class="mk">□</span>決める</div><div class="sn"><span class="mk">・</span>夜間の扱い</div></div>',
                      doing)
        self.assertEqual(re.findall(r'data-action="subtask-state" data-state="(\w+)">([^<]*)<', doing),
                         [("done", "✓ 済み"), ("todo", "↩ 未着手へ")])
        done = section[section.index('data-sub="0"'):]
        self.assertIn('<span class="sdoc" title="{t}/research-expiry.md" data-doc="12">research-expiry.md</span>'.format(
            t="~/tasks/2026-11-20-a"), done)
        self.assertIn('<div class="sx"><span class="tag dropped">やめた</span>古い案</div>', done)
        self.assertEqual(re.findall(r'data-action="subtask-state" data-state="(\w+)">', done), ["todo", "todo"])
        todo = section[section.index('data-sub="2"'):section.index('data-sub="1"')]
        self.assertEqual(re.findall(r'data-action="subtask-state" data-state="(\w+)">', todo), ["doing", "done"])

    def test_card_without_subtasks(self):
        html = frag_task_card(make_detail(), resume_default="vscode")
        section = html[html.index('<div class="subtasks">'):html.index('<div class="box">')]
        self.assertIn('<div class="sec subhead">サブタスク <button class="more" data-action="subtask-add">＋ 足す</button>',
                      section)
        self.assertIn('<div class="none">%s</div>' % NO_SUBTASKS, section)
        self.assertNotIn("sub-board", section)
        done = frag_task_card(make_detail(row=make_row(status="done", stage="完了")), resume_default="vscode")
        self.assertNotIn('class="subtasks"', done)  # 完了したタスクで、サブタスクがなければ出さない

    def test_file_rows_name_their_subtasks(self):
        doc = file_item(TASK + "/research-expiry.md", rel_path="research-expiry.md", title="期限の調査", doc_id=12)
        doc.subtasks = ["期限を調べる", "<b>比べる</b> と **まとめる**"]
        other = file_item(HOME + "/dev/web-app/docs/api.md", title="API 一覧", relation="読んだ", doc_id=14)
        other.subtasks = ["API を見る"]
        work = file_item(TASK + "/check.sql", rel_path="check.sql", ext=".sql")
        work.subtasks = ["確かめる"]
        html = frag_task_card(make_detail(folder_files=[doc], other_docs=[other], work_files=[work], work_total=1),
                              resume_default="vscode")
        self.assertSafe(html)
        # 行の最後（ほかの場所の資料は「タスクへコピー」の前）に、2行目として置く
        self.assertIn('<span class="sz"></span><span class="subs" title="サブタスク：期限を調べる\nサブタスク：&lt;b&gt;'
                      '比べる&lt;/b&gt; と **まとめる**">▸ 期限を調べる ・ &lt;b&gt;比べる&lt;/b&gt; と <strong>まとめる'
                      '</strong></span></div>', html)
        self.assertIn('<span class="subs" title="サブタスク：API を見る">▸ API を見る</span><button class="cp" '
                      'data-action="task-copy-doc" data-doc="14">タスクへコピー</button></div>', html)
        self.assertIn('<span class="sz"></span><span class="subs" title="サブタスク：確かめる">▸ 確かめる</span></div>', html)
        self.assertEqual(html.count('class="subs"'), 3)  # サブタスクに書かれていない行には出さない

    # エスケープ

    def test_every_fragment_escapes_hostile_text(self):
        row = make_row(name=EVIL_NAME, title=EVIL, ticket=EVIL, place_label=EVIL, line2=EVIL, line2_label=EVIL,
                       pr_numbers=[EVIL], status="waiting", purpose=EVIL, sub_done=1, sub_total=2,
                       current=True)
        evil_file = file_item(TASK + "/" + EVIL_FILE, rel_path=EVIL_FILE, kind=EVIL, kind_label=EVIL, title=EVIL,
                              excerpt=EVIL, relation=EVIL, doc_id=5)
        evil_nested = file_item(TASK + "/" + EVIL + "/" + EVIL_FILE, rel_path=EVIL + "/" + EVIL_FILE, kind=EVIL,
                                kind_label=EVIL, title=EVIL, relation=EVIL, ext=EVIL)
        evil_file.subtasks = [EVIL]
        evil_subs = [SubtaskView(sub=sub, docs=[SubtaskDoc(EVIL, evil_file), SubtaskDoc(EVIL, evil_nested)])
                     for sub in parse_subtasks("## サブタスク\n\n- [/] %s\n  - [x] %s\n- [-] %s\n" % (EVIL, EVIL, EVIL))]
        detail = make_detail(
            row=row, path=ROOT + "/" + EVIL_NAME, task_md=ROOT + "/" + EVIL_NAME + "/task.md", created=EVIL,
            updated_at=EVIL, sections={k: EVIL for k in ("目的", "現在地", "次の一手", "待っていること", "決めたこと")},
            subtasks=evil_subs, current=True,
            after=(EVIL, EVIL), warnings=[EVIL], ticket_links=[(EVIL, EVIL), (EVIL, None)], branch=EVIL, prs=[EVIL, "https://x.example/" + EVIL],
            folder_files=[evil_file, evil_nested], shared_docs=[evil_file], other_docs=[evil_file], pinned=[evil_file],
            work_files=[evil_nested], work_total=1,
            sessions=[session_item(id='x" onclick="alert(1)', title=EVIL, rule=EVIL, label=EVIL, live=True)])
        fragments = {
            "filters": frag_task_filters({"open": 1, "done": 0, "all": 1}, [(4, EVIL, 1)], status="open", place=4,
                                         shared_place=7),
            "list": frag_task_list([row], selected=EVIL_NAME, status="open"),
            "board": frag_task_board([row, make_row(name=EVIL, title=EVIL, stage=EVIL, purpose=EVIL + "\n" + EVIL)],
                                     status="open"),
            "purpose": frag_task_card(make_detail(row=row, sections={"目的": EVIL + "\n" + EVIL}), resume_default="vscode"),
            "card": frag_task_card(detail, resume_default="vscode", home=HOME),
            "new": frag_new_task([(EVIL, EVIL)]),
            "settings": frag_task_settings(EVIL_NAME, TaskFile(title=EVIL, repo=EVIL), EVIL, repos=[(EVIL, EVIL)],
                                           mtime=1.5, size=2),
        }
        for name, fragment in fragments.items():
            with self.subTest(fragment=name):
                m = self.assertSafe(fragment)
                self.assertIn(EVIL, m.text)
        self.assertEqual(Markup(fragments["list"]).values("data-task"), [EVIL_NAME])
        self.assertEqual(Markup(fragments["board"]).values("data-task"), [EVIL_NAME] * 2 + [EVIL] * 2)  # 行の枠と、押す所
        self.assertIn(EVIL, Markup(fragments["card"]).values("data-text"))
        self.assertEqual(Markup(fragments["card"]).values("data-task"), [EVIL_NAME])
        self.assertIn(EVIL, Markup(fragments["new"]).values("value"))
        self.assertNotIn("href", fragments["card"].replace('href="https://x.example/', ""))
        # 悪意のある名前のファイルも、@ の形のまま属性に入り、属性を抜け出さない
        self.assertIn(at_reference(TASK + "/" + EVIL_FILE), Markup(fragments["card"]).values("data-copy"))


if __name__ == "__main__":
    unittest.main()
