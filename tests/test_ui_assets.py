"""画面の資材（index.html・app.js・app.css）と、偽のデータを作る scripts/make_demo.py のテスト。"""
import hashlib
import json
import os
import pkgutil
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

from tsuzuki import taskviews, views
from tsuzuki.config import load_config, resolve_tasks_root
from tsuzuki.indexer import update
from tsuzuki.search import SearchQuery, search
from tsuzuki.store import LEDGER_FILENAME, open_ledger
from tsuzuki.subtasks import MAX_TEXT
from tests.fixtures import allow_system_tmp

ROOT = Path(__file__).resolve().parent.parent
MAKE_DEMO = ROOT / "scripts" / "make_demo.py"
# 断片の data-action（タスクの操作を含む）。app.js はすべてを受け持つ
ACTIONS = {"resume", "copy", "conversation", "card", "hit", "children", "forks", "orphans", "open-doc", "open-place", "docs",
           "fold", "read-more", "task-stage", "task-waiting", "task-settings", "copy-picked", "task-unlink", "task-conversation",
           "new-task", "task-open", "task-link", "task-trash", "task-file-trash", "doc-conversation", "doc-conversation-start", "task-copy-doc", "form-cancel", "ticket-url-edit",
           "tasks-root-edit", "tasks-readme", "task-prep", "open-task", "dir-toggle", "bundle-more", "task-pin",
           "open-task-file", "find",
           # タスクの一覧とボードの切り替え・今のタスク・サブタスク（上の帯の今のタスクのボタンも）
           "task-board", "panel-close", "task-current", "current-task-open", "subtask-state", "subtask-add",
           "subtask-more", "subtask-drop", "subtask-remove", "subtask-conversation", "subtask-conversation-start"}
# URL の # に残す状態の鍵（qdays・role・order は検索の期間・発言者・並び順。task と status はタスクの選択と状況）
HASH_KEYS = ["v", "p", "s", "q", "i", "t", "c", "d", "k", "days", "h", "fk", "qdays", "role", "order", "task",
             "status", "cq", "f", "b"]
# 断片（ui_render）が使う class。見た目はすべて app.css に置く
FRAGMENT_CLASSES = (
    "a", "after", "b", "back", "badge", "body", "btn", "btns", "card", "child", "children", "col", "cols", "conv",
    "conv-more", "conv-q", "dh",
    "doc", "doc-view", "docframe", "empty", "ev", "excerpt", "folder", "fork-src", "forks", "foot", "go", "gone", "head", "headless", "hist",
    "hits", "k", "kids", "kind", "kv", "lab", "link", "listhead", "listnote", "live", "m", "md", "meta", "more",
    "moved", "nav", "none", "notice", "on", "other", "p", "path", "ph", "place", "place-ov", "pri", "pt", "r", "recap",
    "rel", "reply", "reply-copy", "row", "sec", "t", "tiny", "tl", "tli", "tool", "tools", "turn", "ty", "u", "v", "via", "w", "who",
    "x",
    "waiting-form",
)
COLOR_VARIABLES = ("--bg-primary", "--bg-secondary", "--bg-tertiary", "--border", "--text-primary", "--text-secondary",
                   "--text-tertiary", "--accent", "--selected-bg")


def _asset(name: str) -> str:
    return pkgutil.get_data("tsuzuki", "ui/" + name).decode("utf-8")


def _function(js: str, name: str) -> str:
    """app.js の最上位の関数の本体。"""
    found = re.search(r"\n(?:async )?function %s\([^)]*\) \{\n(.*?)\n\}\n" % re.escape(name), js, re.S)
    if found is None:
        raise AssertionError("app.js に関数 %s がない" % name)
    return found.group(1)


def _rule(css: str, selector: str) -> str:
    """app.css の最上位（@media の外）の、ちょうどその選択子の規則の中身。"""
    found = re.search(r"^%s \{(.*?)\}" % re.escape(selector), css, re.S | re.M)
    if found is None:
        raise AssertionError("app.css に %s の規則がない" % selector)
    return found.group(1)


class _Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []  # (タグ, 属性の辞書)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class _Options(HTMLParser):
    """index.html の select ごとの選択肢 [(value, 文字)] と、select を包む label の文字（span）。"""

    def __init__(self):
        super().__init__()
        self.selects, self.labels = {}, {}
        self._select = self._option = self._span = None
        self._label_text = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "label":
            self._label_text = ""
        elif tag == "span":
            self._span = ""
        elif tag == "select":
            self._select = attrs.get("id")
            self.selects[self._select] = []
            self.labels[self._select] = self._label_text
        elif tag == "option" and self._select:
            self._option = [attrs.get("value"), ""]

    def handle_endtag(self, tag):
        if tag == "span" and self._span is not None:
            self._label_text, self._span = self._span, None
        elif tag == "option" and self._option is not None:
            self.selects[self._select].append(tuple(self._option))
            self._option = None
        elif tag == "select":
            self._select = None

    def handle_data(self, data):
        if self._option is not None:
            self._option[1] += data.strip()
        elif self._span is not None:
            self._span += data.strip()


class UiAssetsTest(unittest.TestCase):
    def test_shell_has_panes_and_meta(self):
        html = pkgutil.get_data("tsuzuki", "ui/index.html").decode()
        for part in ('id="pane-left"', 'id="pane-list"', 'id="pane-detail"', 'id="q"', 'name="tsuzuki-csrf"',
                     'src="/static/app.js"', 'id="place-select"', 'id="pane-right"', 'id="tabs"'):
            self.assertIn(part, html)
        self.assertNotIn("<script>", html)          # インラインのスクリプトを書かない
        self.assertNotIn('style="', html)

    def test_trash_asks_first(self):
        body = _function(_asset("app.js"), "trashTask")
        for part in ("askToContinue(button.dataset.confirm", "/api/task-trash", "busyWriting()"):
            self.assertIn(part, body)

    def test_trash_goes_to_the_tasks_view(self):
        body = _function(_asset("app.js"), "trashTask")
        self.assertIn('go({ v: "tasks", task: "", d: "", q: "", s: "", c: "", t: "", i: "" }, false)', body)

    def test_untouched_waiting_reason_is_not_sent(self):
        body = _function(_asset("app.js"), "onSubmit")
        self.assertIn("if (reason.value !== reason.defaultValue) body.reason = reason.value;", body)

    def test_script_avoids_dialogs_and_eval(self):
        js = pkgutil.get_data("tsuzuki", "ui/app.js").decode()
        for bad in ("eval(", "alert(", "confirm(", "prompt(", "new Function"):
            self.assertNotIn(bad, js)
        self.assertIn("X-Tsuzuki-CSRF", js)

    def test_shell_parts_from_the_brief(self):
        html = _asset("index.html")
        for part in ('<meta name="tsuzuki-csrf" content="{{CSRF}}">',
                     '<meta name="tsuzuki-resume-default" content="{{RESUME_DEFAULT}}">',
                     '<meta name="tsuzuki-headless-in-list" content="{{HEADLESS_IN_LIST}}">',
                     '<span class="logo">Tsuzuki</span>',
                     '<button data-view="sessions">セッション</button>', '<button data-view="docs">資料</button>',
                     '<input id="q" placeholder="セッションと資料を検索（/ で移動）"', '<span id="status">',
                     '<button id="reindex">更新</button>', '<select id="place-select"', 'id="pane-left"',
                     'id="pane-list"', 'id="pane-detail"', 'id="toast"', 'id="confirm"', 'id="banner"',
                     'id="pane-right"', 'id="tabs"', '<link rel="stylesheet" href="/static/app.css">',
                     '<script src="/static/app.js" defer></script>'):
            self.assertIn(part, html)

    def test_shell_has_no_inline_code_or_style(self):
        parser = _Tags()
        parser.feed(_asset("index.html"))
        self.assertTrue(parser.tags)
        for tag, attrs in parser.tags:
            self.assertNotIn("style", attrs, tag)
            self.assertEqual([a for a in attrs if a.startswith("on")], [], tag)
            self.assertNotEqual(tag, "style")
            if tag == "script":
                self.assertEqual(attrs.get("src"), "/static/app.js")

    def test_task_md_rows_show_the_task_card_in_the_current_view(self):
        js = _asset("app.js")
        url = re.search(r"\nfunction detailUrl\(st\) \{\n(.*?)\n\}\n", js, re.S).group(1)
        self.assertIn('findRow("doc", st.d)', url)
        self.assertIn('"/frag/task/" + encodeURIComponent(row.dataset.task)', url)
        self.assertLess(url.index("row.dataset.task"), url.index('"/frag/doc/"'))
        self.assertNotIn("openTask(picked", js)  # 行を押してもタスクの表示へは移らない

    def test_script_handles_every_action_and_keeps_state_in_the_hash(self):
        js = _asset("app.js")
        table = re.search(r"\nconst ACTIONS = \{\n(.*?)\n\};", js, re.S)
        self.assertIsNotNone(table, "app.js に ACTIONS の表がない")
        self.assertEqual(set(re.findall(r'^ {2}"([a-z-]+)":', table.group(1), re.M)), ACTIONS)
        keys = re.search(r"\nconst HASH_KEYS = (\[[^\]]*\]);", js)
        self.assertIsNotNone(keys, "app.js に HASH_KEYS がない")
        self.assertEqual(json.loads(keys.group(1)), HASH_KEYS)
        for part in ("history.pushState", "history.replaceState", "hashchange", "popstate", "application/json",
                     "navigator.clipboard.writeText", "/api/status", "/api/reindex", "/api/resume", "/api/open",
                     "/api/open-place", "/api/ticket-url", "location.reload()"):
            self.assertIn(part, js)
        # 見た目は class と hidden で切り替える。CSS の変数だけは CSSOM で書く（style 属性は CSP で止まる）
        self.assertEqual(re.findall(r"\.style\b(?!\.setProperty\(\"--)", js), [])
        self.assertEqual(len(re.findall(r"\.style\.", js)),
                         len(re.findall(r"document\.documentElement\.style\.setProperty\(\"--", js)))
        self.assertNotIn("setAttribute(\"style\"", js)

    def test_conversation_search_uses_its_own_key(self):
        js = _asset("app.js")
        self.assertIn('"cq"', js[js.index("const HASH_KEYS"):js.index("];", js.index("const HASH_KEYS"))])
        url = _function(js, "detailUrl")
        self.assertIn("query({ turn: st.t, q: st.cq })", url)
        self.assertIn("q: state.cq", _function(js, "readMore"))
        # 会話の中の検索は、上の検索窓の q と左の一覧を変えない
        search = _function(js, "runConversationSearch")
        self.assertIn("go({ cq:", search)
        self.assertNotIn("q: ", search.replace("cq:", ""))
        # 会話を開くときは、上の検索窓の語を会話の中の検索の語にする
        self.assertIn('"cq" in changes', _function(js, "go"))
        self.assertIn("if (!st.c) st.cq = \"\";", _function(js, "normalize"))

    def test_conversation_search_keeps_typing(self):
        js = _asset("app.js")
        self.assertIn("isComposing", _function(js, "onConversationInput"))
        self.assertIn("compositionend", js)
        self.assertIn("setSelectionRange", _function(js, "setupDetail") + _function(js, "restoreConversationBox"))
        load = js[js.index("function load(name, url, force, merge)"):js.index("function failPane")]
        self.assertLess(load.index("conversationBoxState()"), load.index("pane.node.innerHTML = text"))
        # 打っていた途中の欄を戻すのは、会話の中を探した結果の入れ替えだけ（戻る・進むなどの入れ替えでは戻さない）
        self.assertIn("url === convSearchUrl", load)
        self.assertIn("convSearchUrl = detailUrl(", _function(js, "runConversationSearch"))
        self.assertLess(load.index("pane.node.innerHTML = text"), load.index("restoreConversationBox("))

    def test_conversation_search_waits_for_the_ime(self):
        # 変換が始まったら、掛かっている検索の予定を止める。変換の途中では探さない
        js = _asset("app.js")
        start = js[js.index('document.addEventListener("compositionstart"'):]
        start = start[:start.index("});")]
        self.assertIn(".conv-q", start)
        self.assertIn("clearTimeout(convTimer)", start)
        self.assertIn("convComposing = true", start)
        self.assertIn("convComposing = false", js[js.index('document.addEventListener("compositionend"'):])
        self.assertIn("if (convComposing) return;", _function(js, "runConversationSearch"))

    def test_conversation_keeps_the_box_when_it_jumps_to_a_far_hit(self):
        # 探した結果を一致の周りへ出し直すときも、欄に打っていた途中なら、その入れ替えで欄を戻す
        js = _asset("app.js")
        setup = _function(js, "setupDetail")
        self.assertEqual(setup.count("go({ t: String("), 2)
        self.assertEqual(setup.count("keepConversationBox("), 2)
        for at in [i for i in range(len(setup)) if setup.startswith("go({ t: String(", i)]:
            self.assertIn("keepConversationBox(", setup[max(0, at - 160):at])
        self.assertIn("convSearchUrl = detailUrl(", _function(js, "keepConversationBox"))
        self.assertIn("document.activeElement", _function(js, "keepConversationBox"))

    def test_conversation_moves_across_unloaded_hits(self):
        js = _asset("app.js")
        stops = _function(js, "conversationStops")
        self.assertIn("hitTurns", stops)
        self.assertIn('querySelectorAll("mark:not(.find)")', stops)
        move = _function(js, "moveInConversation")
        self.assertIn("pendingStop", move)
        self.assertIn("go({ t: String(", move)

    def test_script_places_the_task_prep_and_keeps_the_card_prep_open(self):
        js = _asset("app.js")
        self.assertIn('"task-prep": (button) => sendTask("/api/task-prep"', js)
        action = js[js.index('"task-prep":'):js.index('"task-prep":') + 220]
        self.assertIn("button.dataset.item", action)
        self.assertIn('button.closest(".task-card").dataset.task', action)
        load = js[js.index("function load(name, url, force, merge)"):js.index("function failPane")]
        keep = load[load.index("const prepOpen"):load.index("pane.node.innerHTML = text")]
        self.assertIn('name === "detail" && force', keep)  # カードの取り直しだけ、開いた準備を保つ
        self.assertNotIn('"left"', keep)

    def test_left_swap_keeps_the_open_forms_and_the_card_swap_keeps_the_prep_open(self):
        js = _asset("app.js")
        load = js[js.index("function load(name, url, force, merge)"):js.index("function failPane")]
        self.assertIn('querySelector("details.prep[open]")', load)
        self.assertIn("prep.open = true", load)
        self.assertLess(load.index('details.prep[open]'), load.index("pane.node.innerHTML = text"))
        self.assertLess(load.index("prep.open = true"), load.index("afterSwap[name]"))
        skip = load.index('querySelector("form:not([hidden])")')
        self.assertIn('force && name === "left"', load[skip - 60:skip])
        self.assertLess(skip, load.index("pane.html = text"))  # 入れ替えない取り直しは pane.html を変えない
        self.assertIn("form.hidden = true", js[js.index("async function saveTicketUrl"):js.index("function openTasksRoot")])

    def test_script_places_the_tasks_readme(self):
        js = _asset("app.js")
        self.assertIn('"tasks-readme": (button) => placeTasksReadme(button)', js)
        place = _function(js, "placeTasksReadme")
        self.assertIn("busyWriting()", place)
        self.assertIn('postWrite("/api/tasks-readme"', place)
        # 古い README の「足す」は、ボタンの data-mode（section）を送る。「置く」は送らない
        self.assertIn('postWrite("/api/tasks-readme", button.dataset.mode ? { mode: button.dataset.mode } : {})', place)
        self.assertIn("toast(answer.message)", place)
        self.assertNotIn("panes.left", place)
        self.assertIn("reloadTasks()", place)

    def test_script_changes_the_tasks_root_with_a_confirmation(self):
        js = _asset("app.js")
        self.assertIn('"tasks-root-edit": () => openTasksRoot()', js)
        submit = _function(js, "onSubmit")
        self.assertIn('form.id === "tasks-root"', submit)
        save = _function(js, "saveTasksRoot")
        self.assertIn('"/api/tasks-root"', save)
        self.assertIn("postWrite(", save)
        self.assertIn("askToContinue(answer.message", save)
        self.assertIn("saveTasksRoot(form, true)", save)
        self.assertIn("panes.left.url = null", save)
        self.assertIn('go({ task: "", d: "" }, false)', save)

    def test_script_selects_only_rows_whose_id_fits_the_hash(self):
        # 台帳のセッション ID は UUID とは限らない。URL の # に残せない ID の行を選ぶと normalize で消え、
        # 最初の行の自動選択が同じ描画をくり返して画面が止まる。そうした行は ↑↓・クリック・自動選択で選ばない
        js = _asset("app.js")
        selectable = _function(js, "isSelectable")
        self.assertIn("SESSION_ID.test(", selectable)
        self.assertIn("NUMBER.test(", selectable)
        self.assertIn("isSelectable(row)", _function(js, "selectableRows"))
        self.assertIn('!row.closest("[hidden]")', _function(js, "selectableRows"))  # 畳んだ分岐元は選ばない
        self.assertIn("isSelectable(row)", _function(js, "rowChanges"))
        self.assertIn("rowChanges(row)", _function(js, "selectRow"))
        # 自動選択は、状態が変わるときだけ描画し直す
        self.assertIn("normalize(", _function(js, "changesState"))
        self.assertRegex(_function(js, "render"), r"if \(changes && changesState\(changes\)\) go\(changes, false\);")

    def test_stylesheet(self):
        css = _asset("app.css")
        narrow = re.search(r"@media \(max-width: 1199\.98px\) \{\n(.*?)\n\}", css, re.S)
        self.assertIsNotNone(narrow, "幅 1,200px 未満の @media がない")
        self.assertRegex(narrow.group(1), r"#pane-left\s*\{[^}]*display: none")
        self.assertRegex(narrow.group(1), r"#place-select")
        self.assertRegex(css, r"@media \(prefers-color-scheme: dark\) \{\s*:root:not\(\[data-theme=\"light\"\]\) \{")
        root = re.search(r"^:root \{(.*?)\}", css, re.S | re.M)
        self.assertIsNotNone(root)
        for var in COLOR_VARIABLES:
            self.assertIn(var + ":", root.group(1))
        for cls in FRAGMENT_CLASSES:
            self.assertRegex(css, r"\.%s(?![\w-])" % re.escape(cls), "app.css に .%s の見た目がない" % cls)
        for selector in ("#back", "#forward"):
            self.assertRegex(css, r"%s[,\s{:]" % re.escape(selector), "app.css に %s の見た目がない" % selector)
        self.assertNotIn("@import", css)  # 外から読まない
        self.assertNotRegex(css, r"url\(\s*['\"]?(https?:)?//")

    def test_task_card_meta_buttons_have_room(self):
        # パスの後ろの「パスをコピー」と「Finder で開く」は、前の文字やボタンとくっつけない
        css = _asset("app.css")
        self.assertIn("margin-left: .5rem", _rule(css, ".task-card > .dh .meta .more"))

    def test_back_and_forward_buttons(self):
        html = _asset("index.html")
        head = re.search(r'<header id="top">\s*(<button[^>]*>.*?</button>)\s*(<button[^>]*>.*?</button>)', html, re.S)
        self.assertIsNotNone(head, "header#top の最初の2つが button ではない")
        for button, ident in zip(head.groups(), ("back", "forward")):
            self.assertIn('id="%s"' % ident, button)
            self.assertIn('type="button"', button)
            self.assertRegex(button, r"\bdisabled\b")
        js = _asset("app.js")
        for part in ("history.back()", "history.forward()", "{ n:"):
            self.assertIn(part, js)
        self.assertIn('addEventListener("popstate", fromPopState)', js)
        self.assertIn("event.state", _function(js, "fromPopState"))
        self.assertIn("syncHistoryButtons()", _function(js, "fromPopState"))
        # 新しい項目を積むと先の項目は消えるので、「→」の限りは今の番号になる
        self.assertIn("furthest = position;", _function(js, "go"))
        remember = _function(js, "rememberPosition")
        self.assertRegex(remember, r"\} else \{[^}]*furthest = position;")
        self.assertIn("furthest = Math.max(furthest, position);", remember.split("} else {")[0])
        self.assertIn("function syncHistoryButtons()", js)
        self.assertIn("function rememberPosition(", js)

    def test_clicked_rows_are_kept_in_history(self):
        js = _asset("app.js")
        self.assertIn("selectRow(picked, true)", _function(js, "onClick"))
        # ↑↓ は積まない。ただしボードでカードを開くときは積む（「←」で閉じられる）
        self.assertIn("selectRow(rows[next], Boolean(state.b) && !state.task)", _function(js, "moveSelection"))

    def test_long_paths_do_not_scroll_the_panes_sideways(self):
        # パスのように切れ目のない文字は、どこででも折り返す（どのペインも横には動かない）
        css = _asset("app.css")
        self.assertIn("overflow-wrap: anywhere", _rule(css, "#pane-left, #pane-list, #pane-detail"))
        # 印は1行のまま。つながりの行は、入りきらない部分を次の行へ回し、印も場所と期間も縮めない・縮めすぎない
        self.assertIn("white-space: nowrap", _rule(css, ".badge"))
        self.assertIn("flex-wrap: wrap", _rule(css, ".link"))
        self.assertIn("flex-shrink: 0", _rule(css, ".link .badge"))
        self.assertNotRegex(css, r"\.link \.tiny \{[^}]*flex-shrink: 0")  # 長い場所の名前が行からはみ出さない
        # 左の列の場所の短い名前は、省略（…）せずに折り返す
        name = _rule(css, ".place span")
        self.assertIn("white-space: normal", name)
        self.assertNotIn("text-overflow", name)
        # 一覧を上限で切ったことの知らせと、つながりの根拠の小さな字
        self.assertIn("font-size", _rule(css, ".listnote"))
        self.assertIn("font-size", _rule(css, ".ev"))

    def test_search_can_be_narrowed_by_period_and_speaker_and_sorted(self):
        # 検索は期間・発言者（本人・Claude）で絞れ、並び順（新しい順・一致の多い順）を選べる
        parser = _Options()
        parser.feed(_asset("index.html"))
        self.assertEqual(parser.selects["opt-qdays"], [("7", "7日"), ("30", "30日"), ("90", "90日"), ("all", "すべて")])
        self.assertEqual(parser.selects["opt-role"], [("", "すべて"), ("user", "本人"), ("assistant", "Claude")])
        self.assertEqual(parser.selects["opt-order"], [("recent", "新しい順"), ("count", "一致の多い順")])
        self.assertEqual(parser.labels["opt-qdays"], "期間")
        self.assertEqual(parser.labels["opt-role"], "発言者")
        self.assertEqual(parser.labels["opt-order"], "並び順")
        # 3つは検索のときだけ出し、一覧の期間は検索のときに隠す
        css = _asset("app.css")
        self.assertRegex(css, r"body:not\(\.searching\) \.search-opt \{[^}]*display: none")
        self.assertRegex(css, r"body\.searching #opt-days-row \{[^}]*display: none")
        js = _asset("app.js")
        # 既定（すべて・新しい順）は # に書かない。一覧の期間（既定 30日）とは別の鍵
        normalize = _function(js, "normalize")
        self.assertIn('st.qdays = DAY_CHOICES.includes(st.qdays) ? st.qdays : "all";', normalize)
        self.assertIn('st.role = ROLES.includes(st.role) ? st.role : "";', normalize)
        self.assertIn('st.order = st.order === "count" ? "count" : "recent";', normalize)
        self.assertIn('(key === "qdays" && value === "all")', _function(js, "toHash"))
        self.assertIn('(key === "order" && value === "recent")', _function(js, "toHash"))
        # 一覧の検索と左の場所の数は、同じ絞り込みで頼む（サーバーは同じ検索を1回で済ませる）
        params = _function(js, "searchParams")
        for part in ("q: st.q", "place: st.p", "targets: searchTargets(st)", 'days: st.qdays === "all" ? "" : st.qdays',
                     "role: st.role", 'order: st.order === "recent" ? "" : st.order'):
            self.assertIn(part, params)
        self.assertIn('if (st.q) return "/frag/search" + query(searchParams(st));', _function(js, "listUrl"))
        self.assertIn('if (st.q) return "/frag/places" + query(searchParams(st));', _function(js, "leftUrl"))
        sync = _function(js, "syncChrome")
        for part in ("ui.qdays.value = st.qdays;", "ui.role.value = st.role;", "ui.order.value = st.order;"):
            self.assertIn(part, sync)
        # 絞り込みを変えたら、新しい検索と同じく最初の一致を選び直す
        for key, node in (("qdays", "ui.qdays"), ("role", "ui.role"), ("order", "ui.order")):
            self.assertIn('%s.addEventListener("change", () => refine({ %s: %s.value }));' % (node, key, node), js)
        self.assertIn('go(Object.assign({ s: "", d: "", c: "", t: "", i: "" }, changes), false);',
                      _function(js, "refine"))

    def test_long_conversation_reads_more_without_losing_the_place(self):
        # 「前を読む」「後を読む」で隣の窓を取りに行き、会話に足す。前に足すときは、読んでいた発言が
        # 画面の同じ高さに残るようにスクロールを戻す。足した後も一致の印（▲▼・一致 i/n）は今の印のまま数え直す
        js = _asset("app.js")
        self.assertIn('"read-more": (button) => readMore(button),', js)
        body = _function(js, "readMore")
        for part in ('params.offset = button.dataset.offset;',
                     'params[button.dataset.dir === "before" ? "before" : "after"] = button.dataset.turn;',
                     'fetchText("/frag/conversation/" + encodeURIComponent(button.dataset.session) + query(params))',
                     "button.disabled = true;", "if (!button.isConnected) return;",
                     'const anchor = button.dataset.dir === "before" ? button.nextElementSibling : null;',
                     'button.insertAdjacentHTML("beforebegin", text);', "button.remove();",
                     "ui.detail.scrollTop += anchor.getBoundingClientRect().top - top;", "refreshMarks();"):
            self.assertIn(part, body)
        self.assertLess(body.index("const top = "), body.index("insertAdjacentHTML"))
        marks = _function(js, "refreshMarks")
        for part in ("const current = marks[markIndex] || null;", "marks = conversationStops(conv);",
                     "const index = current ? marks.indexOf(current) : -1;", "showMark(index < 0 ? 0 : index, false);"):
            self.assertIn(part, marks)
        css = _asset("app.css")
        self.assertIn("display: block", _rule(css, ".conv-more"))

    def test_list_fills_in_while_indexing(self):
        # 初回の更新の間も、読み終えたセッションから一覧に出す。更新の時刻は終わったときにしか
        # 変わらないので、更新の間は状態を見るたびに一覧を取り直す（中身が同じなら入れ替えない）
        poll = _function(_asset("app.js"), "pollStatus")
        self.assertIn("const updated = lastUpdate !== undefined && (data.last_update_at !== lastUpdate || indexing);",
                      poll)
        # 更新の途中は右のペインまでは取り直さない（終わったときに一度だけ追いつく）
        self.assertIn("if (updated || moved || refreshHeld) refresh(!indexing);", poll)

    def test_narrow_place_select_keeps_the_full_path(self):
        # 狭い窓の場所の選択肢も短い名前。左の列の名前の title（表示名）を、選択肢と選択の title に写す
        body = _function(_asset("app.js"), "fillSelect")
        self.assertIn("option.title = name.title", body)
        self.assertIn("select.title = ", body)


class TaskViewAssetsTest(unittest.TestCase):
    """タスクの表示の画面の資材。"""


    def test_nav_has_tasks_first(self):
        html = _asset("index.html")
        self.assertLess(html.index('data-view="tasks"'), html.index('data-view="sessions"'))
        self.assertIn('name="tsuzuki-has-tasks"', html)

    def test_app_knows_task_keys(self):
        js = _asset("app.js")
        for word in ('"task"', '"status"', '"task-stage"', '"task-waiting"', '"copy-picked"', '"task-unlink"',
                     '"task-conversation"', "/frag/tasks", "/frag/task/", "/api/task-new"):
            self.assertIn(word, js)

    # 足したテスト

    def test_shell_offers_tasks(self):
        html = _asset("index.html")
        self.assertIn('<meta name="tsuzuki-has-tasks" content="{{HAS_TASKS}}">', html)
        self.assertIn('<button data-view="tasks">タスク</button>', html)
        self.assertLess(html.index('data-view="sessions"'), html.index('data-view="docs"'))
        self.assertIn('<select id="status-select" aria-label="状況">', html)  # 狭い窓で状況を選ぶ

    def test_first_view_follows_the_tasks_and_is_not_written_to_the_hash(self):
        # # に表示がなければ、タスクがあればタスク、なければセッション。既定の表示は # に書かない
        js = _asset("app.js")
        self.assertIn('const DEFAULT_VIEW = metaContent("tsuzuki-has-tasks") === "1" ? "tasks" : "sessions";', js)
        normalize = _function(js, "normalize")
        # v がない # （選んだセッション・資料、検索の語、一覧の期間・ヘッドレス）は、これまでどおり
        # セッションの表示で開く（days と h だけの # も）
        self.assertIn('if (!VIEWS.includes(st.v)) st.v = !st.task && (st.s || st.d || st.q || st.days || st.h || st.fk) ? '
                      '"sessions" : DEFAULT_VIEW;', normalize)
        # days と h は、既定の値を入れる前の # の値で見る
        self.assertLess(normalize.index("if (!VIEWS.includes(st.v))"), normalize.index("st.days = DAY_CHOICES"))
        self.assertLess(normalize.index("if (!VIEWS.includes(st.v))"), normalize.index("st.h = st.h ==="))
        self.assertLess(normalize.index("st.task = isTaskName"), normalize.index("if (!VIEWS.includes(st.v))"))
        self.assertLess(normalize.index("if (!SESSION_ID.test(st.s))"), normalize.index("if (!VIEWS.includes(st.v))"))
        self.assertIn("st.task = isTaskName(st.task) ? st.task : \"\";", normalize)
        self.assertIn("st.status = STATUSES.includes(st.status) ? st.status : \"\";", normalize)
        self.assertIn('(key === "v" && value === DEFAULT_VIEW)', _function(js, "toHash"))
        self.assertIn('const STATUSES = ["", "done", "all"];', js)
        # タスクのフォルダー名：/ を含まず、. で始まらない
        name = _function(js, "isTaskName")
        self.assertIn('!name.includes("/")', name)
        self.assertIn('!name.startsWith(".")', name)

    def test_task_view_loads_the_task_fragments(self):
        js = _asset("app.js")
        self.assertIn('if (st.v === "tasks") return (st.b ? "/frag/task-board" : "/frag/tasks") + query({ status: st.status, '
                      'place: st.p });', _function(js, "listUrl"))
        self.assertIn('if (st.v === "tasks") return "/frag/task-filters" + query({ status: st.status, place: st.p });',
                      _function(js, "leftUrl"))
        detail = _function(js, "detailUrl")
        self.assertIn('"/frag/task/" + encodeURIComponent(st.task)', detail)
        # カードの中の資料の題（data-doc）と会話の行は、タスクの表示のまま、そのタスクのタブで開く
        self.assertLess(detail.index("if (st.d)"), detail.index('if (st.v === "tasks" && !st.s)'))
        self.assertLess(detail.index('if (st.v === "tasks" && !st.s)'), detail.index('"/frag/conversation/" + st.s'))
        # 一覧の行の data-task も、↑↓・押す・最初の行の自動の選択の対象にする
        self.assertIn(".row[data-task]", _function(js, "selectableRows"))
        self.assertIn("isTaskName(row.dataset.task", _function(js, "isSelectable"))
        self.assertIn("task: row.dataset.task", _function(js, "rowChanges"))

    def test_doc_pane_gets_query_and_scrolls(self):
        js = _asset("app.js")
        detail = _function(js, "detailUrl")
        # 資料の URL に q を付ける（タスクの表示では付けない）
        self.assertIn('st.v === "tasks" ? "" : query({ q: st.q })', detail)
        self.assertIn('"/frag/doc/" + st.d +', detail)
        # 資料の断片の後で、最初の印へ送る（印がなければ送らない）
        setup = _function(js, "setupDetail")
        self.assertIn('ui.detail.querySelector(".doc-view .md mark:not(.find)")', setup)
        self.assertIn('scrollIntoView({ block: "center" })', setup)

    def test_task_writes_send_the_card_stamp_and_reload(self):
        # 段階と待ち：カードの data-mtime（repr の文字）を Number で送れば、サーバーの float にそのまま戻る
        js = _asset("app.js")
        write = _function(js, "writeTask")
        for part in ("taskBox(button)", "mtime: Number(box.dataset.mtime)", "size: Number(box.dataset.size)"):
            self.assertIn(part, write)
        self.assertIn('closest(".task-card, .brow")', _function(js, "taskBox"))
        self.assertIn('"task-stage": (button) => writeTask("/api/task-stage", button, '
                      '{ stage: button.dataset.stage }),', js)
        self.assertIn('"task-waiting": (button) => openWaitingForm(button)', js)
        submit = _function(js, "onSubmit")
        for part in ('"waiting-form"', '"/api/task-waiting"', "body.reason"):
            self.assertIn(part, submit)
        self.assertIn('"form-cancel": (button) => cancelForm(button)', js)
        self.assertIn('"task-settings": (button) => openSettings(button)', js)
        self.assertIn('load("detail", "/frag/task-settings/" + encodeURIComponent(task))', _function(js, "openSettings"))
        self.assertIn("saveSettings(form, false)", submit)
        save = _function(js, "saveSettings")
        for part in ('"/api/task-settings"', "mtime: Number(", "size: Number(", "workspace:", "reloadTasks()"):
            self.assertIn(part, save)
        # 短い名前も送る。このフォルダーで始めた会話があれば、確かめてから confirm 付きで送り直す。名前が変わったら、
        # 新しい名前のタスクへ移る（一覧と左も取り直す）
        for part in ('short_name: field("short_name")', "confirm: confirm === true",
                     "answer.needs_confirm && confirm !== true",
                     "askToContinue(answer.message, () => saveSettings(form, true))",
                     "answer.task !== form.dataset.task", "panes.list.url = panes.left.url = null",
                     'go({ task: answer.task, d: "", s: "", c: "" }, false)'):
            self.assertIn(part, save)
        cancel = _function(js, "cancelForm")
        self.assertIn('"task-settings"', cancel)
        self.assertIn('load("detail", detailUrl(state), true)', cancel)
        self.assertIn("form.hidden = true", cancel)
        unlink = _function(js, "unlinkSession")
        self.assertIn('sendTask("/api/task-link", { task: card.dataset.task, session_id: button.dataset.session, '
                      'action: "remove" })', unlink)
        # 書けなかったとき（ok が false）も文をそのまま知らせ、サーバーが読み直したタスクを取り直す
        send = _function(js, "sendTask")
        for part in ("if (busyWriting()) return null;", "const answer = await postWrite(path, body);",
                     "toast(answer.message, { undo: answer.undo });", "await reloadTasks();", "return answer;"):
            self.assertIn(part, send)
        reload = _function(js, "reloadTasks")
        for part in ('load("list", listUrl(st), true)', 'load("left", leftUrl(st), true)', 'load("detail", url, true)'):
            self.assertIn(part, reload)

    def test_copies_are_built_by_the_server(self):
        # @ の形はサーバーが作る（app.js は data-copy をつなぐだけ。@ を組み立てない）
        js = _asset("app.js")
        picked = _function(js, "copyPicked")
        self.assertIn("input.pick:checked", picked)
        self.assertIn('.join(" ")', picked)
        self.assertNotRegex(js, r"""["'`]@""")
        conversation = _function(js, "startConversation")
        self.assertIn('postWrite("/api/task-conversation", { task: card.dataset.task, how: how })', conversation)
        self.assertIn("copyText(answer.command)", conversation)

    def test_new_conversation_is_sent_once(self):
        # 「新しい会話」を続けて押しても、会話を2つ始めない（ほかの書く操作と同じく、答えを待つ間は送らない）
        conversation = _function(_asset("app.js"), "startConversation")
        self.assertIn("if (busyWriting()) return;", conversation)
        self.assertLess(conversation.index("if (busyWriting()) return;"), conversation.index("writing = true;"))
        self.assertLess(conversation.index("writing = true;"),
                        conversation.index('postWrite("/api/task-conversation"'))
        self.assertIn("} finally {\n    writing = false;\n  }", conversation)

    def test_slow_writes_and_dropped_clicks_are_told(self):
        # 書く操作は、更新の間は台帳の鍵を待つ（初回で1分ほど）。1.5秒たっても答えがなければ待っていると知らせ、
        # 答えを待つ間に押された操作は送らずにそう知らせる
        js = _asset("app.js")
        self.assertIn("const WRITE_WAIT_MS = 1500;", js)
        self.assertIn('const WRITE_WAIT_TEXT = "更新の終わりを待っています…";', js)
        self.assertIn('const WRITE_BUSY_TEXT = "前の操作の終わりを待っています";', js)
        post = _function(js, "postWrite")
        for part in ("setTimeout(", "WRITE_WAIT_MS", "toast(WRITE_WAIT_TEXT, { wait: true });",
                     "return await post(path, body);", "clearTimeout(timer);", "if (toastWaits) hideToast();"):
            self.assertIn(part, post)
        busy = _function(js, "busyWriting")
        self.assertIn("if (!writing) return false;", busy)
        self.assertIn("toast(WRITE_BUSY_TEXT", busy)
        # 待っている知らせは、答えが来るまで消さない
        self.assertIn("if (!sticky && !opts.wait) toastTimer = setTimeout(hideToast, undoKey ? UNDO_MS : TOAST_MS);",
                      _function(js, "toast"))
        # タスクに書く操作（段階・待ち・外す・足す・新しいタスク・新しい会話）はすべて、この2つを通す
        for name in ("sendTask", "linkToTask", "createTask", "startConversation", "startSubtaskConversation"):
            with self.subTest(name=name):
                body = _function(js, name)
                self.assertIn("busyWriting()", body)
                self.assertIn("postWrite(", body)
                self.assertNotIn("await post(", body)
                self.assertNotIn("if (writing) return;", body)

    def test_add_to_task_from_the_card_and_the_conversation(self):
        # 「タスクに足す」はセッションのカードと会話の画面の見出しにある。欄は .taskadd の中。
        # 会話は読んでいる所を保つため取り直さず、足したタスクを選択肢から外す（なくなれば欄ごと外す）
        link = _function(_asset("app.js"), "linkToTask")
        self.assertIn('button.closest(".taskadd")', link)
        self.assertIn('box.closest(".conv")', link)
        self.assertIn("option.remove()", link)
        self.assertIn("box.remove()", link)
        self.assertIn('load("detail", url, true)', link)

    def test_new_task_form(self):
        js = _asset("app.js")
        self.assertIn('const NEW_TASK_URL = "/frag/new-task";', js)
        self.assertIn('"new-task": () => openNewTask(),', js)
        create = _function(js, "createTask")
        self.assertIn('postWrite("/api/task-new", ', create)
        self.assertIn('workspace: field("workspace")', create)
        self.assertIn('go({ v: "tasks", task: answer.task,', create)
        self.assertIn('document.addEventListener("submit", onSubmit);', js)

    def test_phase1_handlers_fit_the_task_card(self):
        js = _asset("app.js")
        # 再開はタスクのカードから送らない（続きからのボタンはない。⌘Enter もタスクの表示では何もしない）
        self.assertNotIn("resumeTask", js)
        self.assertNotIn("data-session", _function(js, "cardSession"))
        self.assertNotIn("task-card", js[js.index('const ACTIONS = {'):js.index('"copy": (button)')])
        self.assertNotIn("task", _function(js, "resumeSession").split("{", 1)[0])
        self.assertNotIn("task:", _function(js, "resumeSession"))
        self.assertNotIn("tasks", _function(js, "defaultResume"))
        # 会話の行は、セッションの表示へ移ってカードを開く
        self.assertIn('"card": (button) => openCard(button.dataset.session),', js)
        self.assertIn('v: "sessions"', _function(js, "openCard"))
        # 共通の資料の行（data-action を持つ data-place）は、狭い窓の場所の選択肢に入れない
        sync = _function(js, "syncSelects")
        self.assertIn('".place[data-place]:not([data-action])"', sync)
        self.assertIn('".place[data-status]"', sync)
        # タスクのカードとボードの行の外枠は、行の選択として扱わない
        self.assertIn('picked.matches(".card, .task-card, .brow")', _function(js, "onClick"))

    def test_task_stylesheet(self):
        css = _asset("app.css")
        for selector in (".stp.cur", ".stp.done", ".chip.stage", ".chip.wait", ".chip.tk", ".task-card .md",
                         ".new-task input"):
            self.assertRegex(css, r"(^|[\s,])%s[\s,{:]" % re.escape(selector), selector)
        self.assertRegex(css, r"body\.tasks #list-opts \{[^}]*display: none")
        narrow = re.search(r"@media \(max-width: 1199\.98px\) \{\n(.*?)\n\}", css, re.S).group(1)
        self.assertRegex(narrow, r"body\.tasks #status-select \{[^}]*display: inline-block")

    def test_every_class_of_the_task_fragments_has_a_style(self):
        # ui_tasks の断片が使う class はすべて app.css に見た目がある（見本の A に合わせる）
        from tsuzuki.ui_board import frag_task_board
        from tsuzuki.ui_tasks import CardPrep, frag_new_task, frag_task_card, frag_task_filters, frag_task_list
        from tsuzuki.subtasks import parse_subtasks
        from tests.test_ui_tasks import UiTasksTest, file_item, make_detail, make_row
        subs = parse_subtasks("## サブタスク\n- [ ] 作る\n  - [x] 案\n- [/] 試す\n- [x] 調べる\n- [-] 見送る\n")
        rows = [make_row(live=True, pr_numbers=["24"], purpose="目的", sub_done=1, sub_total=3, subtasks=subs),
                make_row(name="b", status="waiting", ticket=None, current=True),
                make_row(name="c", status="done", stage="完了")]
        detail = make_detail(stage="PR", stage_from_pr=True, after=("その後の要約", "2026-11-21T09:00:00Z"),
                             folder_cut=True, warnings=["task.md に現在地がありません", "段階の値を読めません: x"],
                             subtasks=UiTasksTest.subtask_views(None), current=True)
        detail.sections["目的"] = "期限を延ばす\n夜間も"
        detail.folder_files[1].subtasks = ["一", "二", "三"]
        detail.folder_files.append(file_item("/Users/me/tasks/2026-11-20-a/gone.md", missing=True))
        detail.work_files.append(file_item("/Users/me/tasks/2026-11-20-a/sql/check.sql", rel_path="sql/check.sql",
                                           ext=".sql", relation="書いた", mtime=1.0, size=1))
        detail.work_total = 1
        fragments = (frag_task_filters({"open": 2}, [(3, "web-app", 2)], status="open", place=None, shared_place=7,
                                       tasks_root="/Users/me/tasks"),
                     frag_task_list(rows, selected="b", status="all"),
                     frag_task_card(detail, resume_default="vscode", prep=CardPrep(
                         missing=("readme", "rule", "skills", "allow"), start="~/dev/app", readme="~/tasks/README.md",
                         rule_file="~/dev/app/CLAUDE.local.md", skills_dir="~/dev/app/.claude/skills",
                         allow_file="~/dev/app/.claude/settings.local.json")), frag_new_task([("/r", "r")]),
                     frag_task_card(make_detail(), resume_default="vscode"),  # サブタスクのない段
                     frag_task_board(rows, status="all"))
        parser = _Tags()
        parser.feed("".join(fragments))
        classes = {c for _, attrs in parser.tags for c in (attrs.get("class") or "").split()}
        self.assertTrue({"task-card", "stp", "chip", "pick", "cp", "new-task", "prep", "prep-intro", "prep-item",
                         "prep-name", "prep-what", "prep-btns", "viewsw", "vw", "boardtop", "bhead", "brow", "btask",
                         "bst", "stage-pick", "bcols", "bdone", "star", "bp", "subbar", "subp", "purpose", "subtasks", "subhead", "subtask-form", "sub-board",
                         "sub-col", "sub", "subs", "sx", "sdocs", "sdoc", "gone", "snotes", "sn", "mk", "sbtns", "steps-n",
                         "dropped", "cur"} <= classes)
        css = _asset("app.css")
        for cls in sorted(classes):
            self.assertRegex(css, r"\.%s(?![\w-])" % re.escape(cls), "app.css に .%s の見た目がない" % cls)


    def test_script_moves_subtasks_on_the_card_and_the_board(self):
        js = _asset("app.js")
        self.assertIn('"subtask-state": (button) => writeSubtask(button, button.dataset.state)', js)
        self.assertIn('op: "state", index: Number(sub.dataset.sub), text: sub.dataset.text || "", state: next',
                      _function(js, "subtaskFields"))
        self.assertIn('writeTask("/api/task-subtask"', _function(js, "writeSubtask"))
        add = _function(js, "addSubtask")
        for part in ('postWrite("/api/task-subtask"', 'op: "add"', "busyWriting()", "boardRow(task)"):
            self.assertIn(part, add)
        # ドラッグ：同じタスク（カードかボードの行）の状態の列へ。見た目は class だけ
        self.assertIn('writeTask("/api/task-subtask", sub, subtaskFields(sub, col.dataset.state))', _function(js, "onDrop"))
        self.assertIn("taskBox(col) === taskBox(dragging)", _function(js, "dropTarget"))
        for name in ("onDragStart", "onDragOver", "onDragLeave", "onDrop", "markDrop", "endDrag", "dropTarget"):
            body = _function(js, name)
            self.assertNotIn(".style", body, name)
            self.assertNotIn("innerHTML", body, name)
        for event in ("dragstart", "dragover", "dragleave", "drop", "dragend"):
            self.assertIn('document.addEventListener("%s", ' % event, js)
        # ボードの段階の選択欄。書けなければ、選択を今の段階へ戻す
        self.assertIn("pickStage(target);", _function(js, "onChange"))
        pick = _function(js, "pickStage")
        self.assertIn('await sendTask("/api/task-stage", { task: row.dataset.task, stage: select.value, '
                      "mtime: Number(select.dataset.mtime)", pick)
        self.assertIn("if (select.isConnected) select.value = select.dataset.stage;", pick)

    def test_script_opens_the_subtask_menu(self):
        js = _asset("app.js")
        menu = _function(js, "toggleSubtaskMenu")
        for part in ('actionButton("会話を始める", "subtask-conversation")', 'actionButton("やめにする", "subtask-drop")',
                     'actionButton("消す", "subtask-remove")', "Math.max(SUBTASK_MAX, text.length)", "sub.after(form);"):
            self.assertIn(part, menu)
        self.assertIn("const SUBTASK_MAX = %d;" % MAX_TEXT, js)
        self.assertIn("sendTask(\"/api/task-subtask\"", _function(js, "changeSubtask"))
        self.assertIn("if (answer && answer.ok) form.remove();", _function(js, "changeSubtask"))  # 書けなければ残す
        self.assertIn('changeSubtask(form, { op: "edit", to: text })', _function(js, "saveSubtaskText"))
        start = _function(js, "startSubtaskConversation")
        self.assertIn('postWrite("/api/task-subtask-conversation", body)', start)
        self.assertIn("copyText(answer.command, answer.message, answer.undo)", start)
        # 依頼は折り返して全部を見せ、改行は1つの空白にして送る
        self.assertIn('document.createElement("textarea")', _function(js, "conversationForm"))
        self.assertIn('.replace(/\\s*\\n\\s*/g, " ")', _function(js, "promptText"))
        # Esc は開いた欄だけを閉じる（重ねたカードより先）
        key = _function(js, "onKey")
        self.assertLess(key.index("subEdit.remove();"), key.index("closePanel()"))

    def test_script_offers_undo_while_the_notice_is_shown(self):
        js = _asset("app.js")
        self.assertIn('makeButton("元に戻す", "", undoLast)', _function(js, "toast"))
        self.assertIn('undoKey = "";', _function(js, "hideToast"))
        self.assertIn('sendTask("/api/task-undo", { undo: key });', _function(js, "undoLast"))
        key = _function(js, "onKey")
        undo = key.index('event.key === "z"')
        # 文字を打つ欄の ⌘Z は、その欄の取り消しのまま
        self.assertLess(key.index('active.matches("input, select, textarea")'), undo)
        self.assertIn("&& undoKey) {", key[undo:undo + 130])

    def test_board_uses_the_whole_width_and_lays_the_card_over_it(self):
        js, css, html = _asset("app.js"), _asset("app.css"), _asset("index.html")
        # 中央と右を合わせた幅。幅の設定・つまみ・「中央」の切り替えはなく、中央を隠していても出す
        self.assertNotIn("board-width", css + js)
        self.assertNotIn("boardWidth", js)
        self.assertIn("grid-template-columns: var(--left-eff) minmax(0, 1fr)", _rule(css, "body.show-board #panes"))
        self.assertIn("display: block", _rule(css, "body.show-board #pane-list"))
        self.assertRegex(css, r'body\.show-board #toggle-list, body\.show-board \.col-handle\[data-col="list"\],\n'
                              r'[^{]*\{ display: none; \}')
        # カードは選んだときだけ重ねて出す。選ばずに開き、× と Esc で閉じる
        self.assertIn("display: none", _rule(css, "body.show-board #pane-right"))
        self.assertIn("position: absolute", _rule(css, "body.show-board.show-panel #pane-right"))
        self.assertIn('showPanel(st.b === "1" && Boolean(st.task));', _function(js, "syncChrome"))
        render = _function(js, "render")
        self.assertLess(render.index("if (st.b) {"), render.index("selectableRows()[0]"))
        self.assertIn('go(on ? Object.assign({ b: "1" }, NO_TASK) : { b: "" }, true)', _function(js, "switchBoard"))
        self.assertIn('<button id="panel-close" type="button" data-action="panel-close" aria-label="カードを閉じる"', html)
        key = _function(js, "onKey")
        self.assertLess(key.index('active.matches("input, select, textarea")'), key.index("closePanel()"))
        # 書いた直後の知らせが出ていても、Esc の1回で閉じる
        self.assertIn('if (active !== document.body || !document.body.classList.contains("show-panel")) return;', key)
        self.assertIn("if (state.b) showPanel(true);", _function(js, "openNewTask"))  # 新しいタスクの欄も重ねて出す

    def test_board_keeps_what_you_were_doing_when_it_is_reloaded(self):
        js = _asset("app.js")
        load = js[js.index("function load(name, url, force, merge)"):js.index("function failPane")]
        self.assertIn('const board = name === "list" && force ? boardState() : null;', load)
        self.assertLess(load.index("boardState()"), load.index("pane.node.innerHTML = text"))
        self.assertLess(load.index("pane.node.innerHTML = text"), load.index("restoreBoard(board)"))
        self.assertLess(load.index("restoreBoard(board)"), load.index("box.scrollTop = keep"))
        # 打っている途中（日本語の変換中も）とドラッグの途中は取り直しを見送り、次の確かめで取り直す
        refresh = _function(js, "refresh")
        self.assertLess(refresh.index("refreshHeld = boardBusy();"), refresh.index('load("list"'))
        busy = _function(js, "boardBusy")
        self.assertIn('active.matches(".brow .subtask-form input") ? active.value', busy)
        self.assertIn('active.closest(".brow :is(.sub-edit, .doc-conv-form)")', busy)  # 札の下に開いた欄
        # 段階の選択欄を開いている間も見送る（入れ替えると選択肢が閉じる）。選ぶか離れれば終わり、忘れても15秒で終わる
        self.assertIn("Date.now() < stagePickUntil", busy)
        self.assertIn('event.type !== "focusout" ? Date.now() + STAGE_PICK_MS : 0', _function(js, "holdForStagePick"))
        self.assertIn('for (const type of ["pointerdown", "keydown", "focusout"]) '
                      "document.addEventListener(type, holdForStagePick);", js)
        # 札の下に開いた欄は、取り直しの後も同じ札（番号と文が同じもの）の下に戻す
        self.assertLess(load.index("keepSubForms(pane.node)"), load.index("pane.node.innerHTML = text"))
        self.assertLess(load.index("restoreBoard(board)"), load.index("restoreSubForms(subForms, pane.node)"))
        self.assertLess(load.index("restoreSubForms(subForms, pane.node)"), load.index("box.scrollTop = keep"))
        self.assertIn("card.dataset.sub === kept.index\n      && card.dataset.text === kept.text", _function(js, "restoreSubForms"))

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_board_rows_stay_in_place_when_reloaded(self):
        # 並びは最近動いた順なので、サブタスクを動かした行は一番上に来る。取り直しでは前の並びのままにする
        script = ("let rows = [];"
                  "const parent = { insertBefore(row, end) { rows = rows.filter((r) => r !== row); rows.push(row); } };"
                  "const make = (name) => ({ dataset: { task: name.replace('*', '') }, parentNode: parent, nextSibling: null,"
                  " classList: { contains: () => name.endsWith('*') } });"
                  "const ui = { list: { querySelectorAll: () => rows } };"
                  "function keepBoardOrder(order) {\n%s\n}\n" % _function(_asset("app.js"), "keepBoardOrder") +
                  "const run = (now, before) => { rows = now.map(make); keepBoardOrder(before);"
                  " return rows.map((r) => r.dataset.task).join(''); };"
                  "process.stdout.write(JSON.stringify([run(['c', 'a', 'b'], ['a', 'b', 'c']),"
                  " run(['n', 'c', 'a'], ['a', 'b', 'c']), run(['c*', 'a', 'b'], ['a', 'b', 'c']), run([], ['a'])]));")
        out = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        # 前の並びのまま・新しいタスクは上・今のタスクは一番上・空
        self.assertEqual(json.loads(out.stdout), ["abc", "nac", "cab", ""])

    def test_script_shows_the_current_task_in_the_top_bar(self):
        js, html = _asset("app.js"), _asset("index.html")
        self.assertIn('<button id="current-task" type="button" data-action="current-task-open" hidden></button>', html)
        self.assertIn('currentTask: byId("current-task")', js)
        self.assertIn('"current-task-open": (button) => openCurrentTask(button.dataset.task)', js)
        show = _function(js, "showCurrentTask")
        self.assertIn("button.textContent = text", show)
        self.assertIn('isTaskName(current.name || "")', show)
        self.assertNotIn("innerHTML", show)
        self.assertIn("showCurrentTask(data.task_current)", _function(js, "pollStatus"))
        current = _function(js, "setCurrentTask")
        self.assertIn('sendTask("/api/task-current", { task: card.dataset.task, on: button.dataset.on === "true" })',
                      current)
        self.assertIn("pollStatus()", current)
        self.assertIn('status: done ? "all" : ""', _function(js, "openCurrentTask"))

    def test_script_pins_documents(self):
        js = _asset("app.js")
        self.assertIn('"task-pin": (button) => pinDoc(button)', js)
        pin = _function(js, "pinDoc")
        self.assertIn('sendTask("/api/task-pin"', pin)
        self.assertIn("path: button.dataset.path", pin)
        self.assertIn('pin: button.dataset.pin === "true"', pin)
        self.assertIn('.closest(".task-card")', pin)

    def test_script_opens_folders_and_keeps_them_open(self):
        js = _asset("app.js")
        self.assertIn('"dir-toggle": (row) => toggleDir(row)', js)
        self.assertIn('"bundle-more": (button) => toggleMore(button)', js)
        self.assertIn('const OPEN_KEY = "tsuzuki-open";', js)
        for name in ("toggleDir", "toggleMore"):
            body = _function(js, name)
            self.assertIn(".hidden", body, name)
            self.assertIn("aria-expanded", body, name)
            self.assertIn("saveOpen(", body, name)
        # 開いた箱は、タスクごとに覚える。保存が使えなくても動く
        for name in ("readOpen", "writeOpen"):
            body = _function(js, name)
            self.assertIn("localStorage", body, name)
            self.assertIn("try {", body, name)
        self.assertIn("OPEN_TASKS_MAX", _function(js, "writeOpen"))
        self.assertIn("dataset.task", _function(js, "saveOpen"))
        self.assertIn("dataset.task", _function(js, "restoreOpen"))
        # カードを入れ替えたら、見ていた所へ戻す前（afterSwap の前）に開き直す
        load = js[js.index("function load(name, url, force, merge)"):js.index("function failPane")]
        self.assertLess(load.index("pane.node.innerHTML = text"), load.index("restoreOpen()"))
        self.assertLess(load.index("restoreOpen()"), load.index("afterSwap[name]"))

    def test_file_rows_are_a_grid_with_a_hover(self):
        css = _asset("app.css")
        self.assertIn("display: grid", _rule(css, ".task-card .doc"))
        self.assertIn("grid-template-columns", _rule(css, ".task-card .doc.dc"))
        self.assertIn("grid-template-columns", _rule(css, ".task-card .doc.wk"))
        self.assertIn("grid-template-columns", _rule(css, ".task-card .doc.dc.cpy"))
        self.assertIn("background", _rule(css, ".task-card .doc:hover"))
        self.assertIn("display: contents", _rule(css, ".task-card .doc .p"))
        self.assertIn("text-overflow: ellipsis", _rule(css, ".task-card .doc .tt"))
        self.assertIn("padding-left", _rule(css, ".task-card .dir-body"))
        self.assertIn("row-gap: 0", _rule(css, ".task-card .doc"))  # 2行の行で、名前が次の行の題に寄らない
        self.assertIn("order: -1", _rule(css, ".tag"))  # 「見つかりません」は名前より前に出し、切らない
        # 中くらいのカード（アプリの既定の窓）：大きさの列を省いて1行のまま。狭いカード：ファイル名を2行目へ
        self.assertIn("container-type: inline-size", _rule(css, ".task-card"))
        middle = re.search(r"@container \(max-width: 759\.98px\) \{\n(.*?)\n\}", css, re.S)
        self.assertIsNotNone(middle, "中くらいのカードの @container がない")
        # 大きさを省くのは資料の行だけ（作業用のファイルの行には幅が残る）。狭いカードでは、どの行も省く
        self.assertRegex(middle.group(1), r"\.task-card \.doc\.dc \.sz \{ display: none; \}")
        self.assertNotIn(".doc.wk", middle.group(1))
        self.assertNotIn("grid-row", middle.group(1))
        narrow = re.search(r"@container \(max-width: 599\.98px\) \{\n(.*?)\n\}", css, re.S)
        self.assertIsNotNone(narrow, "狭いカードの @container がない")
        self.assertLess(middle.start(), narrow.start())  # 狭いほうが後（上書きする）
        # 1行目は題が更新日時の列まで使い、2行目にファイル名と更新日時（フォルダーの行は1行のまま）
        self.assertRegex(narrow.group(1), r"\.task-card \.doc\.dc \.tt \{ grid-column: 5 / 7; \}")
        self.assertRegex(narrow.group(1), r"\.task-card \.doc\.dc \.fn \{ grid-column: 4 / 6; grid-row: 2; \}")
        self.assertRegex(narrow.group(1), r"\.task-card \.doc\.dc \.tm \{ grid-column: 6; grid-row: 2; \}")
        self.assertRegex(narrow.group(1), r"\.task-card \.doc\.dc\.dir \.tm \{ grid-row: 1; \}")
        self.assertRegex(narrow.group(1), r"\.task-card \.doc \.rl \{ display: none; \}")
        self.assertRegex(narrow.group(1), r"\.task-card \.doc \.sz \{ display: none; \}")
        # 列の数：行が出す欄の数と合う（資料 9・コピーの列付き 10・作業用 8。中くらいで大きさ、狭いと関わりも省く）
        def columns(block, selector):
            rule = re.search(r"%s(?:, [^{]*)? \{[^}]*grid-template-columns: ([^;]*);" % re.escape(selector), block)
            self.assertIsNotNone(rule, selector)
            return len(re.findall(r"minmax\([^)]*\)|[\d.]+(?:px|rem)", rule.group(1)))
        self.assertEqual([columns(css, ".task-card .doc.dc {"[:-2]), columns(css, ".task-card .doc.dc.cpy"),
                          columns(css, ".task-card .doc.wk")], [9, 10, 8])
        self.assertEqual([columns(middle.group(1), ".task-card .doc.dc"), columns(middle.group(1), ".task-card .doc.dc.cpy")],
                         [8, 9])
        self.assertEqual([columns(narrow.group(1), ".task-card .doc.dc"), columns(narrow.group(1), ".task-card .doc.dc.cpy"),
                          columns(narrow.group(1), ".task-card .doc.wk")], [6, 6, 6])
        # 開閉の印と、「ほか N件を出す」と「畳む」の切り替えは aria-expanded で
        self.assertRegex(css, r'\.dn\[aria-expanded="true"\]::before \{[^}]*content: "▾"')
        self.assertRegex(css, r'\.more\[aria-expanded="true"\] \.lo')
        self.assertRegex(css, r'\.more\[aria-expanded="false"\] \.lc')


class SmallFixesAssetsTest(unittest.TestCase):
    """狭い窓のカードの見出し、検索窓の消去、表示の切り替え。"""

    def test_clear_and_theme_buttons(self):
        html = _asset("index.html")
        self.assertIn('id="q-clear"', html)
        self.assertIn('aria-label="検索語を消す"', html)
        self.assertIn('id="theme"', html)

    def test_theme_css(self):
        css = _asset("app.css")
        self.assertIn(':root[data-theme="dark"]', css)
        self.assertIn(':root:not([data-theme="light"])', css)

    def test_theme_js(self):
        js = _asset("app.js")
        for word in ('"tsuzuki-theme"', "effectiveTheme", "prefers-color-scheme: dark", "q-clear"):
            self.assertIn(word, js)
        self.assertRegex(js, r"try\s*\{[^}]*localStorage")

    def test_theme_choice_is_sent_to_the_app(self):
        # 表示を切り替えるたびアプリへ送る。ブラウザ（window.webkit がない）では try の中で何もしない
        body = _function(_asset("app.js"), "cycleTheme")
        call = "window.webkit.messageHandlers.tsuzukiTheme.postMessage(themeChoice)"
        self.assertIn(call, body)
        self.assertRegex(body, r"try\s*\{\s*" + re.escape(call) + r";\s*\}\s*catch")

    def test_card_header_wraps_outside_the_narrow_media_query(self):
        # 見出しの折り返しは窓の幅でなく見出しの幅で決める。規則はメディアクエリの外にある
        css = _asset("app.css")
        match = re.search(r"@media \(max-width: 1199\.98px\) \{\n(.*?)\n\}", css, re.S)
        self.assertIsNotNone(match)
        narrow = match.group(1)
        outside = css[:match.start()] + css[match.end():]
        for rule in (
            ".task-card > .dh, .card > .dh, .doc-view > .dh, .place-ov > .dh { flex-wrap: wrap; }",
            ".task-card > .dh .head, .card > .dh .head, .doc-view > .dh .head, .place-ov > .dh .head { flex: 1 1 18rem; }",
            ".dh .btns { max-width: 100%; }",
        ):
            self.assertIn(rule, outside)
        self.assertNotIn(".dh", narrow)

    def test_wide_code_gets_room_for_an_overlay_scrollbar(self):
        js, css = _asset("app.js"), _asset("app.css")
        mark = _function(js, "markWideCode")
        self.assertIn(".md pre", mark)
        self.assertIn("scrollWidth > ", mark)
        self.assertIn("offsetHeight === ", mark)  # バーが場所を取る設定（常に表示）では付けない
        self.assertIn('classList.toggle("hscroll"', mark)
        self.assertIn("markWideCode()", _function(js, "setupDetail"))
        self.assertIn("markWideCode()", _function(js, "readMore"))
        self.assertIn("ResizeObserver", js)  # 「中央を畳む」や窓の幅で、右のペインの幅が変わったとき
        self.assertIn("padding-bottom: calc(.5rem + 12px)", _rule(css, ".md pre.hscroll"))


    def test_folded_markdown_opens_for_code_and_marks(self):
        # Markdown の <details> の中のコードは、閉じている間は幅が測れない。開いたときに印を付け直す
        # （toggle は泡立たないので、捕まえる側で受ける）
        js, css = _asset("app.js"), _asset("app.css")
        self.assertIn('ui.detail.addEventListener("toggle", markWideCode, true);', js)
        # 検索の印が閉じた <details> の中にあれば、外側の <details> を全部開いてから送る
        around = _function(js, "openAround")
        self.assertIn('closest("details")', around)
        self.assertIn(".open = true", around)
        self.assertIn("parentElement", around)  # 入れ子の外側も
        self.assertIn("openAround(stop)", _function(js, "showMark"))
        setup = _function(js, "setupDetail")
        self.assertLess(setup.index("openAround(docMark)"), setup.index("docMark.scrollIntoView"))
        self.assertIn("cursor: pointer", _rule(css, ".md summary"))
        self.assertIn("margin", _rule(css, ".md details"))

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_refreshed_cards_keep_markdown_folds_as_they_were(self):
        # Claude が作業していると、タスクのカードや資料は台帳の更新ごとに取り直して入れ替わる。開いた折りたたみを
        # 閉じ直さない（閉じたものは閉じたまま）。数が変わったら（本文が変わったら）、そのまま
        js = _asset("app.js")
        load = js[js.index("function load(name, url, force, merge)"):js.index("function failPane")]
        self.assertIn('name === "detail" && force ? foldStates() : null', load)
        self.assertLess(load.index("foldStates()"), load.index("pane.node.innerHTML = text"))
        self.assertLess(load.index("pane.node.innerHTML = text"), load.index("restoreFolds(folds)"))
        self.assertLess(load.index("restoreFolds(folds)"), load.index("afterSwap[name]"))
        script = ("const ui = { detail: { querySelectorAll: (q) => q === '.md details' ? globalThis.folds"
                  " : [] } };"
                  "function foldStates() {\n%s\n}\nfunction restoreFolds(states) {\n%s\n}\n"
                  % (_function(js, "foldStates"), _function(js, "restoreFolds")) +
                  "globalThis.folds = [{ open: true }, { open: false }, { open: true }];"
                  "const states = foldStates();"
                  "globalThis.folds = [{ open: false }, { open: true }, { open: false }];"
                  "restoreFolds(states);"
                  "const same = globalThis.folds.map((f) => f.open);"
                  "globalThis.folds = [{ open: false }, { open: false }];"
                  "restoreFolds(states);"
                  "process.stdout.write(JSON.stringify([states, same, globalThis.folds.map((f) => f.open)]));")
        out = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [[True, False, True], [True, False, True], [False, False]])


class TabsAssetsTest(unittest.TestCase):
    """右のペインのタブ。"""

    def test_tabs_bar_sits_above_the_detail_pane(self):
        html = _asset("index.html")
        right = html[html.index('<div id="pane-right">'):html.index("</main>")]
        self.assertLess(right.index('<nav id="tabs" role="tablist" aria-label="タブ" hidden>'),
                        right.index('<section id="pane-detail"'))
        css = _asset("app.css")
        self.assertIn("var(--left-eff) var(--list-eff) minmax(0, 1fr)", _rule(css, "#panes"))
        self.assertIn("flex-direction: column", _rule(css, "#pane-right"))

    def test_tabs_are_kept_for_the_window(self):
        js = _asset("app.js")
        for name in ("loadTabs", "saveTabs"):
            body = _function(js, name)
            self.assertIn("sessionStorage", body)
            self.assertIn("try {", body)
        self.assertIn('"tsuzuki-tabs"', js)
        self.assertIn("tabIntent = \"history\"", _function(js, "fromHistory"))
        self.assertIn("syncTabs(", _function(js, "render"))

    def test_tab_labels_are_text(self):
        js = _asset("app.js")
        draw = _function(js, "drawTabs")
        self.assertIn("textContent", draw + _function(js, "labelActiveTab"))
        self.assertNotIn("innerHTML", draw)
        self.assertIn(".dh h4", _function(js, "labelActiveTab"))

    def test_tabs_open_with_command_click_and_middle_click(self):
        js = _asset("app.js")
        self.assertIn('addEventListener("auxclick"', js)
        self.assertIn("event.button === 1", js)
        self.assertIn("openInNewTab(", _function(js, "onClick"))
        self.assertIn('tabIntent = "new"', _function(js, "openInNewTab"))

    def test_switching_views_comes_back_to_the_tabs(self):
        self.assertIn("tabs.sessions", _function(_asset("app.js"), "switchView"))

    def test_task_view_keeps_sessions_and_docs_in_the_hash(self):
        js = _asset("app.js")
        norm = _function(js, "normalize")
        self.assertNotIn('if (st.v === "tasks") {\n    // タスクの表示ではセッションを選ばず', norm)
        self.assertIn("if (!st.task)", norm)
        url = _function(js, "detailUrl")
        self.assertIn('"/frag/card/" + st.s', url)
        self.assertIn('"card"', _function(js, "tabKey"))
        self.assertIn("state.task", _function(js, "openCard"))  # タスクの画面では、そのタスクのタブで開く

    def test_card_does_not_take_the_conversation_scroll(self):
        # 同じセッションのタブで、会話とカードを替えたら、前の面のスクロールの位置を戻さない
        # （会話の下の方の位置で、カードが下まで送られて開き、上の再開のボタンが見えなくなる）
        sync = _function(_asset("app.js"), "syncTabs")
        reset = '(tab.st.c || "") !== (st.c || "")) tab.scroll = 0;'
        self.assertIn(reset, sync)
        self.assertLess(sync.index(reset), sync.index("tabScroll = tab.scroll"))

    def test_refresh_keeps_the_scroll_position(self):
        # 取り直しの入れ替え（印を付けたあとなど）では、見ていた所に留まる。WebKit（アプリ）は innerHTML を
        # 入れ替えると箱のスクロールを 0 に戻すので、入れ替える前の位置を、開き直した後（高さがそろってから）に戻す
        js = _asset("app.js")
        load = js[js.index("function load(name, url, force, merge)"):js.index("function failPane")]
        keep = "const keep = force ? box.scrollTop : null;"
        self.assertIn(keep, load)
        self.assertIn('const box = name === "list" ? ui.list : pane.node;', load)  # 中央は外の箱
        self.assertLess(load.index(keep), load.index("pane.node.innerHTML = text"))
        restore = "if (keep !== null) box.scrollTop = keep;"
        self.assertIn(restore, load)
        self.assertLess(load.index("restoreOpen()"), load.index(restore))
        self.assertLess(load.index(restore), load.index("afterSwap[name]"))

    def test_tabs_can_be_reordered_by_dragging(self):
        js, css = _asset("app.js"), _asset("app.css")
        for event, handler in (("pointerdown", "onTabPointerDown"), ("pointermove", "onTabPointerMove"),
                               ("pointerup", "onTabPointerUp"), ("pointercancel", "onTabPointerUp")):
            self.assertIn('ui.tabs.addEventListener("%s", %s);' % (event, handler), js)
        down = _function(js, "onTabPointerDown")
        self.assertIn("setPointerCapture", down)
        self.assertIn("[data-tab-close]", down)  # 「×」からは動かさない
        self.assertIn('"card"', down)  # 左端のカードのタブは動かさない
        self.assertIn("tabDragged = false", down)
        # 少し動いただけなら押しただけ。帯の端では帯を横に送る
        move = _function(js, "onTabPointerMove")
        self.assertIn("TAB_DRAG_PX", move)
        self.assertIn("scrollLeft", move)
        # カードのタブの左には入れない（タスクの組の左端はカードのタブのまま）
        self.assertIn("Math.max(slot, 1)", _function(js, "showTabSlot"))
        up = _function(js, "onTabPointerUp")
        self.assertIn("splice(", up)
        self.assertIn("saveTabs()", up)
        self.assertIn("drawTabs()", up)
        self.assertIn('event.type !== "pointerup"', up)  # 取り消されたら並べ替えない
        # 並べ替えた直後の click ではタブを開かない
        click = _function(js, "onTabClick")
        self.assertIn("tabDragged", click)
        self.assertLess(click.index("tabDragged"), click.index("activateTab("))
        self.assertIn("endTabDrag()", _function(js, "drawTabs"))  # 描き直したら、押していたタブは忘れる
        self.assertIn("opacity", _rule(css, ".tab-item.dragging"))
        # 入る所の線は、選んだタブの背景より上に描く（.tab-item の影では、選んだタブのボタンの背景に隠れる）
        self.assertIn("position: relative", _rule(css, ".tab-item"))
        self.assertIn("left: 0", _rule(css, ".tab-item.drop-before::before"))
        self.assertIn("right: 0", _rule(css, ".tab-item.drop-after::after"))
        self.assertIn("position: absolute", _rule(css, ".tab-item.drop-before::before, .tab-item.drop-after::after"))
        self.assertIn("user-select: none", _rule(css, "#tabs"))

    def test_task_tabs_follow_trash_and_rename(self):
        js = _asset("app.js")
        self.assertIn("forgetTaskTabs(", _function(js, "trashTask"))
        self.assertIn("renameTaskTabs(", _function(js, "saveSettings"))
        self.assertIn('"d:"', _function(js, "renameTaskTabs"))
        self.assertIn("hidden = true", _function(js, "openNewTask"))  # 新しいタスクの入力欄ではタブを出さない

    def test_work_files_open_in_task_tabs(self):
        js, css = _asset("app.js"), _asset("app.css")
        self.assertIn('"f"', js[js.index("const HASH_KEYS"):js.index("const VIEWS")])
        self.assertIn('const TAB_KEYS = ["s", "c", "t", "cq", "d", "f"];', js)
        self.assertIn('f: "ファイル"', js[js.index("const TAB_FALLBACK"):].split("\n")[0])
        norm = _function(js, "normalize")
        self.assertIn("isWorkPath(st.f)", norm)
        self.assertIn('"/frag/task-file/" + encodeURIComponent(st.task) + query({ f: st.f })', _function(js, "detailUrl"))
        self.assertLess(_function(js, "detailUrl").index("/frag/task-file/"), _function(js, "detailUrl").index("if (st.d)"))
        self.assertLess(_function(js, "tabKey").index('"f:"'), _function(js, "tabKey").index('"d:"'))
        self.assertIn("changes = clearFileOnMove(changes);", _function(js, "go"))
        self.assertIn('f: ""', _function(js, "activateTab"))
        self.assertIn("dataset.file", _function(js, "detailChanges"))
        self.assertIn("[data-file]", _function(js, "onClick"))
        self.assertIn('"open-task-file": (button) => act("/api/open-task-file",\n'
                      '    { task: button.dataset.task, file: button.dataset.file, how: button.dataset.how }),', js)
        self.assertNotIn('"f:"', _function(js, "renameTaskTabs"))  # 名前を変えても閉じない
        self.assertIn(".task-card .doc .p[data-file] > *", css)
        self.assertIn(".task-card .doc .p[data-file] > :hover", css)

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_work_path_rule_and_moves(self):
        js = _asset("app.js")
        functions = ("function isWorkPath(rel) {\n%s\n}\nfunction clearFileOnMove(changes) {\n%s\n}\n"
                     % (_function(js, "isWorkPath"), _function(js, "clearFileOnMove")))
        ok = ["check.sql", "sql/a b#?%.sql", "日本語/確認.http", "a" * 1000]
        bad = ["", ".env", "../x", "sql/../x", "/x", "a//b", "a/", "a/.git/x", "x\x00", "a" * 1001]
        script = functions + (
            "const [ok, bad] = JSON.parse(process.argv[1]);"
            "process.stdout.write(JSON.stringify([ok.map(isWorkPath), bad.map(isWorkPath),"
            " clearFileOnMove({ task: 'b', d: '', s: '', c: '' }).f, clearFileOnMove({ d: '3' }).f,"
            " clearFileOnMove({ s: 'x' }).f, clearFileOnMove({ f: 'x.sql', d: '', s: '', c: '' }).f,"
            " 'f' in clearFileOnMove({ p: '2' })]));")
        out = subprocess.run([shutil.which("node"), "-e", script, json.dumps([ok, bad])],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [[True] * len(ok), [False] * len(bad), "", "", "", "x.sql", False])

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_work_files_open_from_task_cards_outside_the_task_screen(self):
        # 資料の画面や検索の結果でも、task.md の行を選ぶとタスクのカードが出る。その作業用のファイルの名前を
        # 押すと、タスクの画面に移って、そのタスクのタブで開く（押せる見た目のまま何も起きない、にしない）
        js = _asset("app.js")
        functions = ("function isTaskName(name) {\n%s\n}\nfunction detailChanges(picked) {\n%s\n}\n"
                     % (_function(js, "isTaskName"), _function(js, "detailChanges")))
        script = functions + (
            "const pick = (file, task) => ({ dataset: { file: file },"
            " closest: (sel) => sel === '.task-card' ? { dataset: { task: task } } : null });"
            "const out = [];"
            "for (const v of ['docs', 'sessions', 'tasks']) {"
            "  globalThis.state = { v: v };"
            "  out.push(detailChanges(pick('sql/a b.sql', '2026-12-08-x')));"
            "}"
            "globalThis.state = { v: 'docs' };"
            "out.push(detailChanges(pick('a.sql', '.hidden')));"
            "process.stdout.write(JSON.stringify(out));")
        out = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        moved = {"v": "tasks", "task": "2026-12-08-x", "f": "sql/a b.sql", "status": "all", "p": "", "q": "", "s": "",
                 "d": "", "c": "", "t": "", "i": ""}
        self.assertEqual(json.loads(out.stdout), [moved, moved, {"f": "sql/a b.sql", "d": "", "s": "", "c": ""}, None])

    def test_task_tabs_are_kept_per_task(self):
        js = _asset("app.js")
        # タスクの名前は "__proto__" や "constructor" でもよい。組の表はプロトタイプを持たず、自分の鍵だけを見る
        self.assertIn("Object.create(null)", _function(js, "loadTabs"))
        self.assertIn("Object.prototype.hasOwnProperty.call(tabs.tasks, ", _function(js, "taskTabs"))
        self.assertIn("taskTabs(st.task)", _function(js, "tabGroup"))
        # 組を作るのは描画の syncTabs だけ（移る前の状態で、ゴミ箱に入れた・名前を変えたタスクの組を作り直さない）
        self.assertNotIn("addTab(", _function(js, "tabGroup"))
        self.assertIn("ensureTaskTabs(st.task)", _function(js, "syncTabs"))
        self.assertIn("tabs.lastTask = task", _function(js, "ensureTaskTabs"))
        self.assertIn('card.key = "card"', _function(js, "ensureTaskTabs"))
        # 左端のカードのタブは閉じられない
        self.assertIn('"card"', _function(js, "drawTabs"))
        self.assertIn('"card"', _function(js, "closeTab"))
        # 一覧でタスクを押すと、そのタスクのカードのタブ（会話と資料を選び直す）
        self.assertIn('{ task: row.dataset.task, d: "", s: "", c: "", t: "", cq: "" }', _function(js, "rowChanges"))
        # 表示を切り替えて戻ったら、最後に見たタスクとそのタブ
        self.assertIn("tabs.lastTask", _function(js, "switchView"))
        # タスクやタブを移る前に、今のタブで見ていた所を覚える
        self.assertIn("next.task !== state.task", _function(js, "go"))


class FollowAssetsTest(unittest.TestCase):
    """動いている会話の印と、開いているカード・資料の追随。"""

    def test_the_your_turn_band_is_gone(self):
        html, js, css = _asset("index.html"), _asset("app.js"), _asset("app.css")
        self.assertIn('<section id="pane-list" aria-label="一覧"><div id="list"></div></section>', html)
        for gone in ("/frag/now", "/api/focus", "/api/now-seen", "tsuzukiBadge", "document.title"):
            self.assertNotIn(gone, js)
        self.assertNotRegex(css, r"#now\b|\.now-")

    def test_a_changed_state_reloads_the_list(self):
        poll = _function(_asset("app.js"), "pollStatus")
        self.assertIn("const moved = lastLiveSig !== undefined && data.live_sig !== lastLiveSig;", poll)
        self.assertIn("lastLiveSig = data.live_sig;", poll)

    def test_follow_skips_conversations_forms_and_selection(self):
        js = _asset("app.js")
        body = _function(js, "followDetail")
        self.assertIn('ui.detail.querySelector(".conv, form:not([hidden])")', body)
        # 移動の読み込みの途中は横取りしない。取り直すのはカードと資料だけ（場所の概要は開いた一覧が閉じる）
        self.assertIn("if (!url || panes.detail.abort || url !== detailUrl(st) || writing) return;", body)
        self.assertIn('const FOLLOW_PREFIXES = ["/frag/task/", "/frag/card/", "/frag/doc/", "/frag/task-file/"];', js)
        self.assertIn("!selection.isCollapsed", body)
        self.assertIn('active.type !== "checkbox"', body)
        self.assertIn('await load("detail", url, true, url.startsWith("/frag/doc/") ? followDocument : null);', body)
        self.assertIn("picked.has(box.dataset.copy)", body)  # チェックは付け直す
        self.assertIn("if (follow) followDetail(st);", _function(js, "refresh"))

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_document_link_rows_are_the_only_part_ignored(self):
        # app.js の DOC_LINK_ROW で結び付いた会話の行を取り除いて比べる。印だけ違えば同じ、本文が違えば違う、
        # 行の数が違っても（DOM の数で見分けるので）ここでは同じ。断片は ui_render.frag_doc が作る本物
        from tests.test_ui_render import doc_detail, row
        from tsuzuki.ui_render import frag_doc
        found = re.search(r"^const DOC_LINK_ROW = (/.*/g);$", _asset("app.js"), re.M)
        self.assertIsNotNone(found)
        link = lambda label: [("created", row(live=True, live_label=label, title="題 <a> の会話"))]
        reply = frag_doc(doc_detail(html="<p>本文</p>", links=link("返事待ち")))
        busy = frag_doc(doc_detail(html="<p>本文</p>", links=link("動作中")))
        edited = frag_doc(doc_detail(html="<p>直した本文</p>", links=link("動作中")))
        more = frag_doc(doc_detail(html="<p>本文</p>", links=link("動作中") * 2))
        self.assertIn('<div class="link" data-session=', reply)
        script = ("const re = %s; const strip = (s) => s.replace(re, '');"
                  "const [a, b, c, d] = JSON.parse(process.argv[1]);"
                  "process.stdout.write(JSON.stringify([a !== b, strip(a) === strip(b), strip(b) === strip(c),"
                  " strip(b) === strip(d)]));" % found.group(1))
        out = subprocess.run([shutil.which("node"), "-e", script, json.dumps([reply, busy, edited, more])],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [True, True, False, True])

    def test_follow_keeps_the_document_body(self):
        # 資料は、結び付いた会話の行のほかが同じなら、本文（HTML の枠・Mermaid・検索の印）を入れ替えない
        js = _asset("app.js")
        merge = _function(js, "followDocument")
        self.assertIn('(before || "").replace(DOC_LINK_ROW, "") !== after.replace(DOC_LINK_ROW, "")', merge)
        self.assertIn('ui.detail.querySelectorAll(".doc-view > .link")', merge)
        self.assertIn("shown.forEach((row, i) => row.replaceWith(next[i]));", merge)
        self.assertIn("if (force && text === pane.html) return true;\n      if (force && merge && merge(pane.html, text)) {", js)
        # 取り直しの入れ替えでは、検索の印へ送らない
        self.assertIn("setupDetail(refreshed);", js)
        self.assertIn('const docMark = refreshed ? null : ui.detail.querySelector(".doc-view .md mark:not(.find)");',
                      _function(js, "setupDetail"))


class MermaidAssetsTest(unittest.TestCase):
    """Markdown の資料の Mermaid の図。"""

    def test_mermaid_client(self):
        js = _asset("app.js")
        for word in ("/mermaid-frame", '"tsuzuki-mermaid"', "event.source", "effectiveTheme"):
            self.assertIn(word, js)
        self.assertIn(".mermaid-frame", _asset("app.css"))
        # 枠は、サーバーが覚えさせる版つきの URL で開く
        from tsuzuki.server import MERMAID_FRAME_URL
        self.assertIn('const MERMAID_URL = "%s";' % MERMAID_FRAME_URL, js)

    def test_conversation_diagrams_are_drawn_and_kept_when_reading_more(self):
        js = _asset("app.js")
        body = _function(js, "setupMermaid")
        self.assertIn(".conv .md .mermaid-block", body)
        self.assertIn('block.querySelector("iframe.mermaid-frame")', body)
        self.assertNotIn("mermaidFrames = [];", body)
        self.assertIn("setupMermaid();", _function(js, "readMore"))

    def test_client_isolates_the_frames_and_checks_the_replies(self):
        js = _asset("app.js")
        # 枠は scripts だけを許す隔離（同じ起源にはしない）。描くのは資料の画面の Markdown の図だけ
        self.assertIn('frame.setAttribute("sandbox", "allow-scripts")', js)
        self.assertNotIn("allow-same-origin", js)
        self.assertIn('".doc-view .md .mermaid-block, .conv .md .mermaid-block"', js)
        # 返事は、自分の作った枠（contentWindow）からの、決まった形のものだけを受け取る
        receive = _function(js, "receiveMermaid")
        self.assertIn("event.source", receive)
        self.assertIn(".contentWindow === event.source", receive)
        self.assertIn('"tsuzuki-mermaid-result"', receive)
        self.assertNotIn("innerHTML", receive)
        self.assertNotIn("innerHTML", _function(js, "failMermaid"))
        self.assertIn("textContent", _function(js, "failMermaid"))
        # 表示が変わったら描き直す。枠の高さには上限がある
        self.assertRegex(js, r'document\.addEventListener\("tsuzuki-theme", ')
        self.assertRegex(js, r"const MERMAID_MAX_HEIGHT = \d+;")

    def test_mermaid_stylesheet(self):
        # 図を描けたらコードを隠し、枠を出す。描けなければコードと失敗の文
        css = _asset("app.css")
        for cls in ("mermaid-block", "mermaid-src", "mermaid-frame", "mermaid-error"):
            self.assertRegex(css, r"\.%s(?![\w-])" % re.escape(cls), "app.css に .%s の見た目がない" % cls)
        self.assertIn("display: none", _rule(css, ".mermaid-block.drawn .mermaid-src"))
        # 描けた枠の高さは height 属性で決める（style は使わない）ので、描けた枠には CSS で高さを書かない
        self.assertIn("height: 0", _rule(css, ".mermaid-block:not(.drawn) .mermaid-frame"))
        self.assertNotIn("height", _rule(css, ".mermaid-frame"))
        self.assertIn('setAttribute("height", ', _function(_asset("app.js"), "showMermaid"))

    def test_frame_page(self):
        page = pkgutil.get_data("tsuzuki", "ui/mermaid-frame.html").decode("utf-8")
        self.assertEqual(page.count("{{MERMAID}}"), 1)
        for word in ('securityLevel: "strict"', "startOnLoad: false", 'theme === "dark" ? "dark" : "default"',
                     "mermaid.render(", '"tsuzuki-mermaid"', '"tsuzuki-mermaid-result"', "event.source !== window.parent",
                     'postMessage('):
            self.assertIn(word, page)
        # 外のものは読み込まず、知らせる先も親の画面だけ
        self.assertNotRegex(page, r"\b(src|href)=|@import|url\(|fetch\(|XMLHttpRequest|eval\(|new Function")
        self.assertNotIn("window.top", page)

    def test_frame_cleans_up_only_its_own_render(self):
        # mermaid は描画を順に行い、次の描画の作業用の要素（body の #d<ID>）を、前の描画の結果がこちらに届く前に
        # 足す。後始末は、その描画の ID の要素だけを消す（body の要素をまとめて消すと、次の描画が描けなくなる）。
        # 古い描画（count !== drawing）は、自分の要素を消すだけで、図も返事も変えない
        page = pkgutil.get_data("tsuzuki", "ui/mermaid-frame.html").decode("utf-8")
        self.assertNotIn("document.body.children", page)
        self.assertNotIn("clearStray", page)
        self.assertIn('var id = "tsuzuki-mermaid-" + count;', page)
        self.assertIn("mermaid.render(id, code)", page)
        self.assertIn('document.getElementById("d" + id)', page)
        for callback in ("}).then(function (result) {", "}, function (error) {"):
            with self.subTest(callback=callback):
                start = page.index(callback) + len(callback)
                lines = [line.strip() for line in page[start:].splitlines() if line.strip()]
                self.assertEqual(lines[:2], ["removeOwn(id);", "if (count !== drawing) return;"])

    def test_vendored_library(self):
        vendor = ROOT / "src" / "tsuzuki" / "ui" / "vendor"
        library = (vendor / "mermaid.min.js").read_bytes()
        record = (vendor / "VENDOR.md").read_text(encoding="utf-8")
        # 記録した版の sha256 と一致する（書き換えていない）
        self.assertIn(hashlib.sha256(library).hexdigest(), record)
        self.assertIn("https://registry.npmjs.org/mermaid/-/mermaid-11.", record)
        self.assertIn("MIT License", (vendor / "mermaid-LICENSE.txt").read_text(encoding="utf-8"))
        # 普通の <script> で読むと大域の mermaid を作る形。<script> の中にそのまま入れられる
        self.assertTrue(library.rstrip().endswith(b'globalThis["mermaid"] = globalThis.__esbuild_esm_mermaid_nm'
                                                  b'["mermaid"].default;'))
        self.assertNotRegex(library.decode("utf-8"), r"(?i)</?script")


class LayoutAssetsTest(unittest.TestCase):
    """カラムの幅・隠したカラム・文字の大きさの設定と、文字の大きさのボタン。"""

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_layout_values_are_cleaned(self):
        js = _asset("app.js")
        consts = "".join(re.search(r"\n(const %s = [^;]*;)" % name, js).group(1) + "\n"
                         for name in ("LAYOUT_DEFAULT", "LAYOUT_RANGES", "TEXT_SCALES"))
        script = consts + ("function cleanLayout(value) {\n%s\n}\nfunction nextScale(scale, step) {\n%s\n}\n"
                           % (_function(js, "cleanLayout"), _function(js, "nextScale"))) + (
            "const cases = [null, 'x', [], {leftWidth: 99, listWidth: 9999, hideLeft: 'true', hideList: true,"
            " textScale: 1.2, extra: 1}, {leftWidth: 300.6, textScale: 1.3}, {leftWidth: NaN, listWidth: '300'},"
            " {boardWidth: 1000}];"
            "const steps = [[1, 'up'], [1.5, 'up'], [0.9, 'down'], [1.35, 'reset'], [1.1, 'x'], [1.2, 'down']];"
            "process.stdout.write(JSON.stringify([cases.map(cleanLayout), steps.map(([s, t]) => nextScale(s, t))]));")
        out = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        base = {"leftWidth": 215, "listWidth": 375, "hideLeft": False, "hideList": False, "textScale": 1}
        cleaned, steps = json.loads(out.stdout)
        self.assertEqual(cleaned[:3], [base, base, base])
        self.assertEqual(cleaned[3], {"leftWidth": 160, "listWidth": 720, "hideLeft": False, "hideList": True,
                                      "textScale": 1.2})
        self.assertEqual(cleaned[4], dict(base, leftWidth=301))
        self.assertEqual(cleaned[5], base)  # 数でない幅は既定
        self.assertEqual(cleaned[6], base)  # 前の版で覚えたボードの幅は捨てる
        self.assertEqual(steps, [1.1, 1.5, 0.9, 1, 1.1, 1.1])

    def test_every_font_size_follows_the_text_scale(self):
        css = _asset("app.css")
        self.assertIn("--text-scale: 1;", _rule(css, ":root"))
        fixed = re.findall(r"font(?:-size)?:[^;{}]*\b\d+(?:\.\d+)?px(?![^;]*var\(--text-scale\))[^;]*;", css)
        self.assertEqual(fixed, [])
        self.assertIn("calc(13px * var(--text-scale))", _rule(css, "body"))

    def test_text_columns_scale_with_text(self):
        # 文字を大きくしても、カードの行の日時・種類・関わり・大きさの列が切れない
        css = _asset("app.css")
        for selector in (".task-card .doc.dc", ".task-card .doc.wk"):
            self.assertIn("var(--text-scale)", _rule(css, selector))
        for query in ("@container (max-width: 759.98px)", "@container (max-width: 599.98px)"):
            block = css[css.index(query):css.index("\n}\n", css.index(query))]
            self.assertIn("var(--text-scale)", block)

    def test_text_size_buttons_and_storage(self):
        html = _asset("index.html")
        top = html[html.index('<header id="top">'):html.index("</header>")]
        self.assertLess(top.index('id="text-down"'), top.index('id="theme"'))
        for part in ('id="text-down"', 'id="text-reset"', 'id="text-up"', ">A−<", ">A＋<"):
            self.assertIn(part, top)
        js = _asset("app.js")
        self.assertIn('const LAYOUT_KEY = "tsuzuki-layout";', js)
        save = _function(js, "saveLayout")
        self.assertIn("localStorage.setItem(LAYOUT_KEY", save)
        self.assertIn("messageHandlers.tsuzukiLayout.postMessage(JSON.stringify(layout))", save)
        self.assertIn('"tsuzuki-text-size"', js)
        self.assertIn('setProperty("--text-scale"', _function(js, "applyLayout"))
        # 覚えた値は、読むときも確かめる
        self.assertIn("cleanLayout(JSON.parse(localStorage.getItem(LAYOUT_KEY)", js)

    def test_header_status_shrinks_before_the_buttons(self):
        # 文字を大きくしても、上の帯の右のボタン（更新など）を窓の外へ押し出さない。索引の状態を先に「…」で切る
        css = _asset("app.css")
        idx = _rule(css, ".idx")
        for part in ("min-width: 0", "overflow: hidden", "text-overflow: ellipsis", "white-space: nowrap"):
            self.assertIn(part, idx)
        self.assertNotIn("flex: none", idx)


class ColumnsAssetsTest(unittest.TestCase):
    """カラムの幅（境目のつまみ）と、左・中央のカラムを隠す切り替え。"""

    def test_columns_have_fixed_grid_places(self):
        css = _asset("app.css")
        for selector, column in (("#pane-left", "1"), ("#pane-list", "2"), ("#pane-right", "3")):
            self.assertIn("grid-column: %s" % column, _rule(css, selector))
        panes = _rule(css, "#panes")
        self.assertIn("position: relative", panes)
        self.assertIn("var(--left-eff) var(--list-eff) minmax(0, 1fr)", panes)
        # 右のカラムは 360px より狭くしない（中央を先に縮める）
        start = panes.index("--list-eff:")
        self.assertIn("360px", panes[start:panes.index(";", start)])
        # 左を隠したときも、窓が狭いときと同じ所に絞り込みを出す
        for part in ("body.hide-left #pane-left", "body.hide-left .narrow", "body.hide-list #pane-list",
                     "body.hide-left { --left-eff: 0px; }", "body.col-dragging iframe"):
            self.assertIn(part, css)
        narrow = css[css.index("@media (max-width: 1199.98px)"):]
        self.assertIn("--left-eff: 0px", narrow[:narrow.index("\n}\n")])
        self.assertNotIn("body.reading", css)
        # つまみは境目に置く。隠したカラムのつまみは出さない
        self.assertIn("calc(var(--left-eff) - 3px)", css)
        self.assertIn("calc(var(--left-eff) + var(--list-eff) - 3px)", css)
        self.assertIn("cursor: col-resize", css)

    def test_column_buttons_and_handles(self):
        html = _asset("index.html")
        top = html[html.index('<header id="top">'):html.index("</header>")]
        self.assertLess(top.index('id="toggle-left"'), top.index('id="text-down"'))
        self.assertIn('<button id="toggle-left" type="button" aria-pressed="true">左</button>', top)
        self.assertIn('<button id="toggle-list" type="button" aria-pressed="true">中央</button>', top)
        panes = html[html.index('<main id="panes">'):html.index("</main>")]
        self.assertIn('<div class="col-handle" data-col="left" aria-hidden="true"></div>', panes)
        self.assertIn('<div class="col-handle" data-col="list" aria-hidden="true"></div>', panes)
        js = _asset("app.js")
        self.assertIn("setPointerCapture", _function(js, "onColumnPointerDown"))
        self.assertIn("col-dragging", _function(js, "onColumnPointerDown"))
        self.assertIn("saveLayout()", _function(js, "onColumnPointerUp"))
        self.assertNotIn("saveLayout()", _function(js, "onColumnPointerMove"))  # 動かす間は覚えない
        self.assertIn("layout.hideLeft", _function(js, "placeListOptions"))
        apply = _function(js, "applyLayout")
        for part in ('setProperty("--left-width"', 'setProperty("--list-width"', '"hide-left"', '"hide-list"'):
            self.assertIn(part, apply)
        # 会話の「中央を畳む」は同じ設定。会話を離れても戻さない
        self.assertIn('toggleColumn("list")', js[js.index('"fold":'):js.index("\n", js.index('"fold":'))])
        self.assertNotIn("setReading", js)
        self.assertNotIn("reading", _function(js, "setupDetail"))
        # 中央を隠している間は、見えない一覧の選択を動かさない
        self.assertIn("if (!listShown()) return;", _function(js, "moveSelection"))
        self.assertIn("!layout.hideList || Boolean(state.b)", _function(js, "listShown"))
        self.assertIn("layout.hideList", _function(js, "openSelectedConversation"))

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_column_width_follows_the_pointer(self):
        js = _asset("app.js")
        script = ("const ui = { panes: { getBoundingClientRect: () => ({ left: 10 }) },"
                  " list: { getBoundingClientRect: () => ({ left: 230 }) } };"
                  "function columnWidth(name, clientX) {\n%s\n}\n" % _function(js, "columnWidth") +
                  "process.stdout.write(JSON.stringify([columnWidth('left', 260), columnWidth('list', 600)]));")
        out = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [250, 370])


class FindAssetsTest(unittest.TestCase):
    """右のカラムの中を探す欄。"""

    def node(self, names, body):
        js = _asset("app.js")
        consts = re.search(r"\n(const FIND_LIMIT = [^;]*;)", js).group(1) + "\n"
        funcs = "".join("function %s(%s) {\n%s\n}\n" % (name, args, _function(js, name)) for name, args in names)
        out = subprocess.run([shutil.which("node"), "-e", consts + funcs + body], capture_output=True, text=True,
                             timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_find_ranges(self):
        got = self.node([("findRanges", "text, query, limit")], (
            "process.stdout.write(JSON.stringify(["
            "findRanges('Login ログイン login', 'LOGIN', 10),"
            "findRanges('a.b a+b', 'a+b', 10),"  # 正規表現の記号もそのまま
            "findRanges('aaaa', 'aa', 10),"  # 重ならない
            "findRanges('x y  x y', ' x y ', 10),"  # 前後の空白は捨て、中の空白は残す
            "findRanges('abc', '   ', 10),"
            "findRanges('ab ab ab', 'ab', 2),"
            "findRanges('(a)[b]\\\\c', ')[b]\\\\', 10),"
            # 段落の中の改行（折り返し）や続いた空白は、描くと1つの空白になるので、語の中の空白と一致させる
            "findRanges('The login\\nflow is  here.', 'login flow', 10),"
            "findRanges('The login\\nflow is  here.', 'is here', 10),"
            # ブロックの境の印（空白でない文字）はまたがない
            "findRanges('a\\u0000b', 'a b', 10),"
            "]));"))
        self.assertEqual(got, [[[0, 5], [11, 16]], [[4, 7]], [[0, 2], [2, 4]], [[0, 3], [5, 8]], [], [[0, 2], [3, 5]],
                               [[2, 7]], [[4, 14]], [[15, 23]], []])

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_find_splits_across_inline_nodes(self):
        got = self.node([("splitRanges", "ranges, spans")], (
            "process.stdout.write(JSON.stringify(splitRanges([[2, 7], [8, 9]], [[0, 4], [4, 6], [6, 10]])));"))
        self.assertEqual(got, [[[0, 2, 4], [1, 0, 2], [2, 0, 1]], [[2, 2, 3]]])

    @unittest.skipIf(shutil.which("node") is None, "node がありません")
    def test_find_survives_refresh_swaps(self):
        got = self.node([("keptIndex", "old, count")], (
            "process.stdout.write(JSON.stringify([keptIndex(3, 7), keptIndex(9, 4), keptIndex(2, 0), "
            "keptIndex(-1, 5)]));"))
        self.assertEqual(got, [3, 3, -1, -1])
        js = _asset("app.js")
        load = js[js.index("function load(name, url, force, merge)"):js.index("function failPane")]
        self.assertIn("runFind(", load)
        self.assertLess(load.index("afterSwap[name]"), load.index("runFind("))
        self.assertIn("refindIfOpen()", _function(js, "readMore"))
        # 印で包むとブラウザのスクロールの錨がずれるので、探し直しでは（取り直しでも、ほかの物を出したときでも）
        # 前のスクロールの位置に戻す
        run = _function(js, "runFind")
        self.assertIn("const top = ui.detail.scrollTop;", run)
        self.assertIn("\n  ui.detail.scrollTop = top;", run)

    def test_find_follows_partial_updates(self):
        # 全体を入れ替えずに中身が変わったら（資料の結び付いた会話の行の差し替え、読み足し、行の開け閉め、空にした・
        # 読めなかった）、探し直す。古い印を数えたまま、外れた印へ移らない
        js = _asset("app.js")
        refind = _function(js, "refindIfOpen")
        self.assertIn("ui.find.hidden", refind)
        self.assertIn("runFind(true)", refind)
        load = js[js.index("function load(name, url, force, merge)"):js.index("function failPane")]
        merged = load[load.index("merge(pane.html, text)"):]
        self.assertIn("refindIfOpen()", merged[:merged.index("return true;")])
        for name in ("failPane", "clearDetail", "toggleRows", "toggleDir", "toggleMore", "readMore", "failMermaid",
                     "dropMermaid"):
            self.assertIn("refindIfOpen()", _function(js, name), name)
        # 描けなかった図を描き直せたら（表示の切り替えなど）、そのコードはまた数えない
        self.assertIn("refindIfOpen()", _function(js, "showMermaid"))

    def test_find_does_not_carry_the_number_to_a_new_word(self):
        # 打っている途中（探すのを待っている間）に取り直しが来ても、待っている探しを消さず、前の語の番号を新しい語に
        # 当てない（待っていた探しが、見えている所の一致へ送る）
        run = _function(_asset("app.js"), "runFind")
        self.assertNotIn("clearTimeout", run)
        self.assertIn("const same = word === findWord;", run)
        self.assertIn("keep && same ? keptIndex(old, findHits.length) : -1", run)

    def test_find_bar_sits_under_the_tabs(self):
        html = _asset("index.html")
        right = html[html.index('<div id="pane-right">'):html.index("</main>")]
        self.assertLess(right.index('id="tabs"'), right.index('id="find"'))
        self.assertLess(right.index('id="find"'), right.index('id="pane-detail"'))
        for part in ('<div id="find" class="find" role="search" hidden>', 'id="find-q"',
                     'placeholder="この中を探す"', 'id="find-count"', 'id="find-prev"', 'id="find-next"',
                     'id="find-close"'):
            self.assertIn(part, right)

    def test_find_bar_styles_do_not_reach_the_marks(self):
        # 欄と印はどちらも class="find"。欄の飾り（flex・余白・下線・背景）は #find にだけ付け、本文の中の
        # <mark class="find"> を行から浮かせない
        css = _asset("app.css")
        self.assertIsNone(re.search(r"^\.find(?![\w-])", css, re.M))
        self.assertIn("display: flex", _rule(css, "#find"))
        self.assertNotIn("display", _rule(css, "mark.find"))

    def test_find_skips_hidden_and_controls(self):
        js = _asset("app.js")
        collect = _function(js, "findText")
        for part in ("iframe", "button", "input", "select", "textarea", "[hidden]", "getComputedStyle"):
            self.assertIn(part, collect)
        # 枠を付けた図の元のコードは、描いている途中も描けた後も数えない（取り直しのたびに数が揺れないように）。描けな
        # かった図（失敗の文がある）のコードは、それしか読めないので探す
        self.assertIn('node.matches(".mermaid-src")', collect)
        self.assertIn('querySelector(".mermaid-error")', collect)
        # 枠のない図（描かない所や、枠を外した図）のコードは、文字として見えているので探す
        self.assertIn('querySelector("iframe.mermaid-frame")', collect)
        # ブロックの境には空白でない印を入れる（語の中の空白は改行にも一致するので、境をまたがないように）
        self.assertIn('text += "\\u0000";', collect)
        self.assertNotIn('"\\n"', collect)
        self.assertIn("openAround(", _function(js, "showFindHit"))
        # 印は要素を作って包む（語を HTML にしない）
        marks = _function(js, "markFindRanges")
        self.assertIn('createElement("mark")', marks)
        self.assertNotIn("innerHTML", marks)
        self.assertNotIn("innerHTML", _function(js, "runFind"))
        # 今ある検索の印と混ぜない
        self.assertIn('querySelectorAll("mark:not(.find)")', _function(js, "conversationStops"))
        self.assertIn(".doc-view .md mark:not(.find)", _function(js, "setupDetail"))

    def test_command_f_routes(self):
        js = _asset("app.js")
        key = _function(js, "onKey")
        self.assertIn('event.key === "f"', key)
        route = _function(js, "onFindKey")
        self.assertIn(".conv-q", route)  # 台帳の会話は今の欄へ
        self.assertIn("openFind()", route)
        self.assertIn("ui.findQ", route)  # 欄にいるときの ⌘F はブラウザに任せる
        css = _asset("app.css")
        for name in ("--find-bg", "--find-current"):
            self.assertGreaterEqual(css.count(name + ":"), 3)  # ライト・ダーク（選んだとき・自動のとき）
        self.assertIn("mark.find", css)


class MakeDemoTest(unittest.TestCase):
    """scripts/make_demo.py が作る偽のデータを、本物の更新で台帳に入れて確かめる。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.out = os.path.join(self.tmp, "demo")

    def make_demo(self, out):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}  # スクリプトが自分でパスを足す
        return subprocess.run([sys.executable, str(MAKE_DEMO), out], capture_output=True, text=True, cwd=self.tmp,
                              env=env, timeout=120)

    def index_demo(self):
        """偽のデータを作り、tsuzuki serve と同じく、設定のタスクの置き場所も渡して台帳に入れる。"""
        proc = self.make_demo(self.out)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        ledger, claude = Path(self.out) / "ledger", Path(self.out) / "claude"
        home = Path(self.out) / "home"  # メモリの資料は ~/.claude の下で見分けるので、サーバーには偽のホームを渡す
        cfg = load_config(ledger)
        tasks_root = resolve_tasks_root(cfg, home=str(home), claude_dir=claude)
        with allow_system_tmp():
            conn = open_ledger(ledger / LEDGER_FILENAME)
            self.addCleanup(conn.close)
            report = update(conn, cfg, claude_dir=claude, ledger_dir=ledger, home=str(home), tasks_root=tasks_root)
        self.assertEqual((report.files_failed, report.format_warning, report.errors), (0, None, []))
        return proc, cfg, conn, tasks_root

    def test_demo_is_indexable(self):
        proc, cfg, conn, _ = self.index_demo()
        ledger, claude = Path(self.out) / "ledger", Path(self.out) / "claude"
        home = Path(self.out) / "home"
        # 画面を開くコマンドを出す
        self.assertIn(" HOME=%s " % home, proc.stdout)
        self.assertIn("TSUZUKI_HOME=%s" % ledger, proc.stdout)
        self.assertIn("--claude-dir %s serve" % claude, proc.stdout)
        # 一時領域では資料が索引に入らないことを知らせる
        self.assertIn("一時領域", proc.stderr)
        self.assertEqual(cfg.resume_default, "copy")  # ⌘Enter でアプリを起動しない
        self.assertEqual(cfg.display_strip_prefixes, [self.out])
        self.assertEqual(cfg.claude_dir, str(claude))  # --claude-dir を忘れても本物の ~/.claude を読まない
        one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731

        kinds = dict(conn.execute("SELECT kind, COUNT(*) FROM sessions GROUP BY kind"))
        self.assertEqual((kinds.get("interactive"), kinds.get("headless")), (10, 5))
        self.assertEqual(len(views.list_sessions(conn, days=30, live={})), 10)  # 一覧の既定の期間にすべて入る
        self.assertGreater(len(views.list_sessions(conn, days=30, live={})),
                           len(views.list_sessions(conn, days=7, live={})))
        recaps = one("SELECT COUNT(*) FROM sessions WHERE kind = 'interactive' AND recap IS NOT NULL")
        self.assertTrue(0 < recaps < 10)  # 要約あり・なし
        self.assertGreaterEqual(one("SELECT COUNT(*) FROM session_prs"), 2)
        self.assertTrue(one("SELECT COUNT(*) FROM messages WHERE role = 'tool'"))

        places = {display: pid for pid, display in conn.execute("SELECT id, display FROM places")}
        # タスクのフォルダーで始めたセッションの場所は「タスク」、shared/ は「共通の資料」
        self.assertEqual(set(places), {"work/recipe-site", "work/sales-report", "work/reading-notes", "タスク",
                                       "共通の資料"})
        relations = {tuple(r) for r in conn.execute("SELECT type, confidence FROM relations")}
        for rel in (("fork", "confirmed"), ("continued", "confirmed"), ("handoff", "strong"), ("child", "strong"),
                    ("reference", "strong")):
            self.assertIn(rel, relations)
        overview = views.place_overview(conn, places["work/recipe-site"], home=self.tmp)
        vias = [item.via_label for item in overview.timeline]
        for label in ("続きの会話へ", "引き継ぎ資料を読んで開始", "分岐", "別の場所へ移った"):
            self.assertIn(label, vias)
        self.assertTrue(overview.folders)
        self.assertEqual(views.place_overview(conn, places["work/sales-report"], home=self.tmp).orphans_total, 1)

        self.assertGreaterEqual(one("SELECT COUNT(*) FROM documents"), 8)
        doc_kinds = {k for (k,) in conn.execute("SELECT DISTINCT kind FROM documents")}
        self.assertLessEqual({"memory", "design", "handoff", "plan", "progress", "readme", "review", "other"},
                             doc_kinds)
        self.assertEqual(one("SELECT place_id FROM documents WHERE kind = 'memory'"), places["work/sales-report"])
        html_path = one("SELECT path FROM documents WHERE ext = '.html'")
        with open(html_path, encoding="utf-8") as f:
            self.assertIn("<svg", f.read())
        rendered = [views.document_detail(conn, doc_id, home=self.tmp).html or ""
                    for (doc_id,) in conn.execute("SELECT id FROM documents WHERE ext = '.md'")]
        self.assertTrue(any("<table>" in h and "<pre><code>" in h for h in rendered))
        self.assertEqual(one("SELECT COUNT(*) FROM history_prompts h LEFT JOIN sessions s ON s.id = h.session_id "
                             "WHERE s.id IS NULL"), 2)

        # 画面で確かめる検索（「引き継ぎ」）：会話・資料・入力履歴に当たり、一致のない場所がある
        result = search(conn, SearchQuery("引き継ぎ"))
        self.assertGreaterEqual(len(result.sessions), 2)
        self.assertGreaterEqual(len(result.sessions[0].turns), 2)  # 状況カードの ▲▼ で移れる
        self.assertTrue(result.documents)
        self.assertEqual(len(result.history), 2)
        hit_places = {pid for pid, n in result.places if n}
        self.assertIn(places["work/recipe-site"], hit_places)
        self.assertNotIn(places["work/reading-notes"], hit_places)

    def test_demo_has_tasks(self):
        # 偽のホームの下のタスクの置き場所（タスク3つと shared/）。設定の tasks_root がそこを指し、
        # 偽の記録のセッションは、タスクの規則で結び付く
        proc, cfg, conn, root = self.index_demo()
        home = Path(self.out) / "home"
        self.assertEqual(root, home / "tasks")
        self.assertEqual(cfg.tasks_root, str(home / "tasks"))  # 本物の ~/tasks を読まない
        self.assertIn(str(home / "tasks"), proc.stdout)
        self.assertTrue((home / "tasks" / "shared").is_dir())

        rows = {r.name: r for r in taskviews.list_tasks(conn, status="all", live={})}
        self.assertEqual(len(rows), 3)
        for name in rows:
            self.assertRegex(name, r"^\d{4}-\d{2}-\d{2}-[a-z0-9-]+$")  # YYYY-MM-DD-<短い名前>
        self.assertEqual(sorted(r.status for r in rows.values()), ["active", "done", "waiting"])
        self.assertTrue(any(r.stage_from_pr for r in rows.values()))  # PR の記録から
        self.assertTrue(any(r.ticket is None for r in rows.values()))  # チケットなし
        # 最後の動きは、セッションと資料の時刻（数日前）。フォルダーを作った今の時刻にならない
        day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
        for r in rows.values():
            self.assertLess(r.last_at[:19], day_ago, r.name)
        links = {tuple(r) for r in conn.execute("SELECT rule, confidence FROM task_sessions")}
        for link in (("cwd", "confirmed"), ("wrote", "confirmed"), ("read_task_md", "strong"),
                     ("from_source", "strong"), ("same_branch", "weak"), ("ticket", "weak")):
            self.assertIn(link, links)

        # 進行中のタスクのカード：フォルダーの資料、task.md が名指した共通の資料、ほかの場所の資料、その後の要約
        active = next(r for r in rows.values() if r.status == "active")
        detail = taskviews.task_detail(conn, active.name, live={}, home=str(home),
                                       exclude_dirs=cfg.doc_scan.exclude_dirs, ticket_template=cfg.ticket_url,
                                       default_branches=cfg.default_branches, max_depth=cfg.doc_scan.max_depth)
        self.assertGreaterEqual(len(detail.folder_files), 3)
        self.assertEqual({f.kind for f in detail.folder_files}, {"cover", "research", "design"})
        self.assertTrue(detail.shared_docs)
        self.assertTrue(detail.other_docs)
        self.assertIsNotNone(detail.after)
        self.assertIsNotNone(detail.task_md_doc_id)  # 「task.md を開く」を押せる
        self.assertEqual(detail.branch, "feature/search")
        self.assertTrue(detail.prs)

    def test_runs_again_over_its_own_output(self):
        self.assertEqual(self.make_demo(self.out).returncode, 0)
        projects = os.path.join(self.out, "claude", "projects")
        first = sorted(os.listdir(projects))
        # 前の回にサーバーが作った台帳と、前の回にはなかった記録。作り直すと残らない
        stale = [os.path.join(self.out, "ledger", LEDGER_FILENAME), os.path.join(projects, first[0], "stale.jsonl")]
        for path in stale:
            with open(path, "w", encoding="utf-8") as f:
                f.write("")
        again = self.make_demo(self.out)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(sorted(os.listdir(projects)), first)
        for path in stale:
            self.assertFalse(os.path.exists(path), path)

    def test_refuses_a_directory_it_did_not_make(self):
        os.makedirs(self.out)
        keep = os.path.join(self.out, "keep.txt")
        with open(keep, "w", encoding="utf-8") as f:
            f.write("消さない")
        proc = self.make_demo(self.out)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("空ではありません", proc.stderr)
        self.assertEqual(os.listdir(self.out), ["keep.txt"])


if __name__ == "__main__":
    unittest.main()
