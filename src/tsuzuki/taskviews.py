"""タスクの一覧とカードのデータ。

台帳の行から作る（HTML は作らない）。計算に使う結び付けは確定と推定（強）だけで、
推定（弱）はカードのセッションの一覧にだけ出す。task list は台帳を使わず task.md から作る。
"""
import calendar
import fnmatch
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Dict, List, NamedTuple, Optional, Sequence, Set, Tuple
from urllib.parse import unquote, urlparse

from tsuzuki import subtasks as ST
from tsuzuki import tasks as T
from tsuzuki.config import DEFAULT_DOC_EXTENSIONS
from tsuzuki.documents import KIND_LABELS, classify_kind
from tsuzuki.now import most_urgent
from tsuzuki.sources.live import LiveSession
from tsuzuki.taskcurrent import current_task
from tsuzuki.tasklinks import CONFIDENCE_LABELS, RULE_LABELS
from tsuzuki.taskpins import task_pins
from tsuzuki.taskversions import SectionDiff, VersionItem, list_versions, long_sections, version_diff
from tsuzuki.views import SessionRow, place_labels, session_rows

STATUS_LABELS = {"active": "進行中", "waiting": "待ち", "done": "完了"}
WORK_FILES_LIMIT = 300  # カードに並べる作業用のファイルの数（新しい順）
WORK_DOC_EXTS = (".csv", ".txt")  # 資料の拡張子でも、種類が「その他」なら作業用のファイルにする拡張子
DOC_BUNDLE_LIMIT = 50  # カードの共通の資料とほかの場所の資料に、それぞれ新しい順に並べる数
EXCERPT_CHARS = 80
# task.md の updated は分までなので、書いた分の終わり（＋60秒）までを「書く前」とみなす（引き継ぎの依頼を「その後」にしない）
UPDATED_PRECISION = 60.0
AFTER_HANDOFF_MANY = 10  # 「引き継ぎ後 N回」を目立たせる回数
NO_PLACE = "場所なし"
_TRUSTED = ("confirmed", "strong")
_KIND_ORDER = ("research", "design", "plan", "response", "notes")
# task_file は、タスクの置き場所の中の資料でないファイルへの書き込み（作ったか直したかは記録に残らない）
_REL_LABELS = {"created": "作った", "edited": "直した", "read": "読んだ", "named": "名指し", "task_file": "書いた"}
_REL_RANK = {"created": 0, "edited": 1, "read": 2, "named": 3, "task_file": 4}
_PR_NUMBER = re.compile(r"/(\d+)/?$")
_PULL_NUMBER = re.compile(r"/pull/([0-9]+)")
_BULLET_PREFIX = re.compile(r"^[-*+]\s+")
SUBTASK_CACHE_MAX = 1000  # 覚えておく task.md のサブタスクの数（超えたら忘れて読み直す）
_subtask_cache: Dict[str, Tuple[int, int, List[ST.Subtask]]] = {}  # task.md のパス → (更新時刻 ns, 大きさ, サブタスク)


@dataclass
class TaskRow:
    name: str
    title: str
    ticket: Optional[str]
    stage: str
    stage_label: str
    stage_from_pr: bool
    status: str
    place_id: Optional[int]
    place_label: str
    last_at: Optional[str]
    n_sessions: int
    live: bool
    pr_numbers: List[str]
    line2_label: str
    line2: str
    live_label: str = ""  # 結び付いた会話のうち、一番急ぐものの印（now.most_urgent）。動いていなければ空
    after_handoff: int = 0  # 引き継ぎ（task.md の updated）の後の、結び付いた会話の本人の入力の数
    purpose: str = ""  # 目的の全文（空白と改行は1つの空白にまとめる。最初の行の箇条書きの印は除く）
    sub_done: int = 0  # サブタスクのうち済みの数
    sub_total: int = 0  # サブタスクの数（やめたものを除く）
    subtasks: List[ST.Subtask] = field(default_factory=list)  # ボードに並べるサブタスク（書いた順）
    sub_mtime: float = 0.0  # subtasks を読んだときの task.md の更新時刻と大きさ（ボードからサブタスクを書くときに送り返す）
    sub_size: int = 0
    task_md: str = ""  # task.md のパス（ボードのサブタスクから会話を始める依頼に使う）
    md_mtime: float = 0.0  # 台帳の task.md の更新時刻と大きさ（ボードから段階を変えるときに送り返す）
    md_size: int = 0
    current: bool = False  # 今のタスク（taskcurrent）


@dataclass
class TaskFileItem:
    path: str
    rel_path: str
    kind: Optional[str]
    kind_label: str
    title: str
    excerpt: str
    relation: Optional[str]
    doc_id: Optional[int]
    missing: bool
    copied: bool = False  # ほかの場所の資料：タスクのフォルダーに同じ名前・同じ大きさのファイルがある
    mtime: Optional[float] = None  # ファイルの更新時刻と大きさ（見つからなければ None）
    size: Optional[int] = None
    ext: str = ""  # 拡張子（小文字、ドット付き。なければ空）
    cleanup: bool = False  # 片付け候補（このタスクのフォルダーの、印のないファイルで、名前が cleanup_patterns に合う）
    subtasks: List[str] = field(default_factory=list)  # このファイルを書いたサブタスクの文（節の順）


class DirStat(NamedTuple):
    """カードのフォルダーの行：中の（下のフォルダーも含む）ファイルの数と、一番新しい更新時刻。"""
    count: int
    newest: Optional[float]


@dataclass
class SubtaskDoc:
    label: str  # 札の文字（ファイル名。同じ名前が2つ以上あれば、フォルダーからの相対パス）
    item: TaskFileItem  # カードに並ぶファイルの行（開き方は行と同じ）


@dataclass
class SubtaskView:
    sub: ST.Subtask
    docs: List[SubtaskDoc]  # 行と補足に書かれた順


@dataclass
class TaskSessionItem:
    row: SessionRow
    rule_label: str
    confidence: str
    confidence_label: str
    n_children: int


@dataclass
class TaskDetail:
    row: TaskRow
    path: str
    task_md: str
    md_mtime: float
    md_size: int
    task_md_doc_id: Optional[int]
    created: Optional[str]
    updated_at: Optional[str]
    sections: Dict[str, str]
    after: Optional[Tuple[str, str]]
    warnings: List[str]
    ticket_links: List[Tuple[str, Optional[str]]]
    branch: Optional[str]
    prs: List[str]
    folder_files: List[TaskFileItem]
    folder_cut: bool
    shared_docs: List[TaskFileItem]
    other_docs: List[TaskFileItem]
    sessions: List[TaskSessionItem]
    repo: Optional[str]
    shared_total: int = 0  # 共通の資料の全部の数（shared_docs は DOC_BUNDLE_LIMIT まで）
    other_total: int = 0  # ほかの場所の資料の全部の数（other_docs は DOC_BUNDLE_LIMIT まで）
    work_files: List[TaskFileItem] = field(default_factory=list)  # 作業用のファイル（WORK_FILES_LIMIT まで）
    work_total: int = 0  # 作業用のファイルの全部の数（印の束の分も。見出しの数）
    pinned: List[TaskFileItem] = field(default_factory=list)  # 印を付けた資料（付けた順。元の束からは除く）
    work_pinned: List[TaskFileItem] = field(default_factory=list)  # 印を付けた作業用のファイル（付けた順。下の並びからは除く）
    # フォルダーごとの数と更新時刻。キーはタスクのフォルダーからの相対のフォルダー（"a"・"a/b"）
    doc_dirs: Dict[str, DirStat] = field(default_factory=dict)  # folder_files の分（印の分は除く）
    work_dirs: Dict[str, DirStat] = field(default_factory=dict)  # 作業用のファイルの全部（300件で切る前。印の分は除く）の分
    pr_said: bool = False  # 結び付いた会話で、本人が PR を作ったと言った（番号は分からない）
    stage_alias: Optional[str] = None  # task.md の stage の行を PR と読み替えたときの、書かれていた値
    versions: List[VersionItem] = field(default_factory=list)  # task.md の版（新しい順）
    # 最新の版とその前の版との違い（版、前の版、見出しごとの違い）。版がなければ None
    version_diff: Optional[Tuple[VersionItem, Optional[VersionItem], List[SectionDiff]]] = None
    long_sections: List[Tuple[str, int]] = field(default_factory=list)  # 長すぎる欄（名前、字数）
    subtasks: List[SubtaskView] = field(default_factory=list)  # 「## サブタスク」の節（書いた順）
    current: bool = False  # 今のタスク


# 時刻

def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _epoch(iso: Optional[str]) -> Optional[float]:
    if not iso:
        return None
    try:
        return float(calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


def _local_epoch(local: Optional[str]) -> Optional[float]:
    """task.md の updated（地方時、時差なし）を UTC の秒にする。"""
    if not local:
        return None
    try:
        return time.mktime(time.strptime(local, "%Y-%m-%dT%H:%M"))
    except (ValueError, OverflowError):
        return None


# 一覧

def list_tasks(conn: sqlite3.Connection, *, status: str = "open", place_id: Optional[int] = None,
               live: Dict[str, LiveSession]) -> List[TaskRow]:
    rows = _task_rows(conn, live)
    if status == "open":
        rows = [r for r in rows if r.status != "done"]
    elif status == "done":
        rows = [r for r in rows if r.status == "done"]
    if place_id is not None:
        rows = [r for r in rows if r.place_id == place_id]
    return rows


def task_counts(conn: sqlite3.Connection) -> Tuple[Dict[str, int], List[Tuple[Optional[int], str, int]]]:
    rows = _task_rows(conn, {})
    n_done = sum(1 for r in rows if r.status == "done")
    counts = {"open": len(rows) - n_done, "done": n_done, "all": len(rows)}
    per_place: Dict[Optional[int], Tuple[str, int]] = {}
    for r in rows:
        if r.status != "done":
            per_place[r.place_id] = (r.place_label, per_place.get(r.place_id, ("", 0))[1] + 1)
    places = [(pid, label, n) for pid, (label, n) in per_place.items()]
    places.sort(key=lambda p: (p[0] is None, -p[2], p[1]))
    return counts, places


def open_task_choices(conn: sqlite3.Connection, session_id: Optional[str] = None) -> List[Tuple[str, str]]:
    """「タスクに足す」の選択肢（進行中と待ちのタスク）。session_id があれば、そのセッションがまだ結び付いて
    いないタスクだけ。"""
    sql, params = "SELECT name, title FROM tasks WHERE stage != '完了'", ()  # type: Tuple[str, Tuple]
    if session_id is not None:
        sql, params = sql + " AND name NOT IN (SELECT task FROM task_sessions WHERE session_id = ?)", (session_id,)
    return [(r["name"], r["title"]) for r in conn.execute(sql + " ORDER BY md_mtime DESC, name", params)]


def session_tasks(conn: sqlite3.Connection, session_id: str) -> List[Tuple[str, str, str, str]]:
    found = conn.execute(
        "SELECT t.name, t.title, ts.rule, ts.confidence FROM task_sessions ts JOIN tasks t ON t.name = ts.task "
        "WHERE ts.session_id = ? ORDER BY t.md_mtime DESC, t.name", (session_id,))
    return [(name, title, RULE_LABELS.get(rule, rule), CONFIDENCE_LABELS.get(conf, conf))
            for name, title, rule, conf in found]


def _trusted_sessions(conn: sqlite3.Connection, task: Optional[str] = None) -> Dict[str, List[sqlite3.Row]]:
    """タスクごとの、確定と推定（強）で結び付いた空でないセッション（task_sessions と sessions の結合）。"""
    sql = ("SELECT ts.task, s.id, s.kind, s.started_at, s.ended_at, s.recap, s.recap_at, s.last_prompt, s.branch "
           "FROM task_sessions ts "
           "JOIN sessions s ON s.id = ts.session_id WHERE ts.confidence IN ('confirmed', 'strong') "
           "AND s.kind != 'empty'")
    params: Tuple = ()
    if task is not None:
        sql, params = sql + " AND ts.task = ?", (task,)
    out: Dict[str, List[sqlite3.Row]] = {}
    for r in conn.execute(sql, params):
        out.setdefault(r["task"], []).append(r)
    return out


def _newest(sessions: Sequence[sqlite3.Row]) -> List[sqlite3.Row]:
    return sorted(sessions, key=lambda s: (_epoch(s["ended_at"]) or 0.0, s["id"]), reverse=True)


def _pr_urls(conn: sqlite3.Connection, ids: Sequence[str]) -> Dict[str, List[str]]:
    found: Dict[str, List[str]] = {}
    for i in range(0, len(ids), 500):
        chunk = list(ids[i:i + 500])
        for sid, url in conn.execute("SELECT session_id, url FROM session_prs WHERE session_id IN (%s)"
                                     % ",".join("?" * len(chunk)), chunk):
            found.setdefault(sid, []).append(url)
    return found


def _said_sessions(conn: sqlite3.Connection, ids: Sequence[str]) -> Set[str]:
    """本人の入力で、PR を作ったと言った会話（session_pr_said）。"""
    found: Set[str] = set()
    for i in range(0, len(ids), 500):
        chunk = list(ids[i:i + 500])
        found.update(r[0] for r in conn.execute("SELECT session_id FROM session_pr_said WHERE session_id IN (%s)"
                                                % ",".join("?" * len(chunk)), chunk))
    return found


def _pr_number(pr: str) -> Optional[str]:
    """PR の URL（/pull/<番号> か、末尾の番号）か「#番号」の番号。"""
    m = _PULL_NUMBER.search(pr) or re.fullmatch(r"#([0-9]+)", pr) or _PR_NUMBER.search(pr)
    return m.group(1) if m else None


def _pr_numbers(prs: Sequence[str]) -> List[str]:
    out: List[str] = []
    for pr in sorted(set(prs)):
        n = _pr_number(pr)
        if n and n not in out:
            out.append(n)
    return out


def _md_prs(r: sqlite3.Row) -> List[str]:
    try:
        found = json.loads(r["prs"] or "[]")
    except ValueError:
        return []
    return [p for p in found if isinstance(p, str)] if isinstance(found, list) else []


def merged_prs(urls: Sequence[str], md_prs: Sequence[str], *, repo: Optional[str]) -> List[str]:
    """記録の PR の URL と task.md の PR を、番号で1つにまとめる（URL を先に）。「#番号」は、リポジトリの origin
    から GitHub の PR の URL を作れればそれに、作れなければ「#番号」のまま。"""
    by_number: Dict[str, str] = {}
    others: List[str] = []
    for pr in list(urls) + [p for p in md_prs if not p.startswith("#")] + [p for p in md_prs if p.startswith("#")]:
        n = _pr_number(pr)
        if n is None:
            if pr not in others:
                others.append(pr)
        elif n not in by_number:
            by_number[n] = pr
    base, out = None, []
    for n, pr in sorted(by_number.items(), key=lambda x: int(x[0])):
        if pr.startswith("#") and repo:
            base = base or origin_web_base(repo)
            pr = "%s/pull/%s" % (base, n) if base else pr
        out.append(pr)
    return out + others


def _first_line(text: Optional[str], *, strip_bullet: bool) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if strip_bullet:
            line = _BULLET_PREFIX.sub("", line).strip()
        if line:
            return line
    return ""


def _task_row(r: sqlite3.Row, sessions: List[sqlite3.Row], prs: List[str], place: Optional[Tuple[int, str]],
              labels: Dict[int, str], live: Dict[str, LiveSession], said: bool = False,
              after_handoff: int = 0, current: bool = False) -> TaskRow:
    """prs は記録の PR の URL と task.md の PR、said は本人の入力で PR を作ったと言った会話があるか。どれかが
    あれば PR がある（段階が PR より手前なら、PR と出す）。current は今のタスクか。"""
    stage = r["stage"]
    from_pr = (bool(prs) or said) and stage in T.STAGES and T.STAGES.index(stage) < T.STAGES.index("PR")
    if from_pr:
        stage = "PR"
    status = "done" if r["stage"] == "完了" else ("waiting" if r["waiting"] else "active")
    ordered = _newest(sessions)
    candidates = [r["md_mtime"], r["files_mtime"]] + [_epoch(s["ended_at"]) for s in ordered]
    last = max((c for c in candidates if c), default=0.0)
    sections = json.loads(r["sections"] or "{}")
    if status == "waiting" and not T.no_waiting(sections.get("待っていること")):
        label, line2 = "待っていること", _first_line(sections["待っていること"], strip_bullet=False)
    elif status != "waiting" and sections.get("次の一手", "").strip():
        label, line2 = "次の一手", _first_line(sections["次の一手"], strip_bullet=True)
    else:
        label, line2 = "", ""
    if not line2:
        recap = next((s["recap"].strip() for s in ordered if s["recap"] and s["recap"].strip()), "")
        label, line2 = ("要約", recap) if recap else ("", "")
    task_md = os.path.join(r["path"], T.TASK_MD)
    subs, sub_mtime, sub_size = _read_subtasks(task_md)
    done, total = ST.progress(subs)
    return TaskRow(
        name=r["name"], title=r["title"], ticket=r["ticket"], stage=stage, stage_label=T.stage_label(stage),
        stage_from_pr=from_pr, status=status, place_id=place[0] if place else None,
        place_label=labels.get(place[0], NO_PLACE) if place else NO_PLACE, last_at=_iso(last) if last else None,
        n_sessions=sum(1 for s in sessions if s["kind"] == "interactive"),
        live=any(s["id"] in live for s in sessions), pr_numbers=_pr_numbers(prs), line2_label=label, line2=line2,
        live_label=most_urgent(live.get(s["id"]) for s in sessions), after_handoff=after_handoff,
        purpose=_BULLET_PREFIX.sub("", " ".join((sections.get("目的") or "").split())), sub_done=done, sub_total=total,
        subtasks=subs, sub_mtime=sub_mtime, sub_size=sub_size, task_md=task_md, md_mtime=r["md_mtime"] or 0.0,
        md_size=r["md_size"] or 0, current=current)


def read_subtasks(task_md: str) -> List[ST.Subtask]:
    """task.md の「## サブタスク」の節（台帳には持たず、画面を出すたびに読む）。読めなければ空。"""
    return _read_subtasks(task_md)[0]


def _read_subtasks(task_md: str) -> Tuple[List[ST.Subtask], float, int]:
    """（サブタスク、読む前に見た更新時刻、大きさ）。更新時刻（ns）と大きさが前に読んだときと同じなら、覚えた結果を
    使う（返す物は書き換えない）。読めなければ（空、0、0）。"""
    try:
        st = os.stat(task_md)
    except OSError:
        return [], 0.0, 0
    hit = _subtask_cache.get(task_md)
    if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2], st.st_mtime, st.st_size
    try:
        with open(task_md, "rb") as f:
            found = ST.parse_subtasks(f.read().decode("utf-8", errors="replace"))
    except OSError:
        return [], 0.0, 0
    if len(_subtask_cache) >= SUBTASK_CACHE_MAX:
        _subtask_cache.clear()
    _subtask_cache[task_md] = (st.st_mtime_ns, st.st_size, found)
    return found, st.st_mtime, st.st_size


def _handoff_reference(r: sqlite3.Row) -> Optional[float]:
    """引き継ぎを書いた時刻：task.md の updated の分の終わり（＋60秒）。updated がなければ task.md の更新時刻。"""
    updated = _local_epoch(r["updated"])
    return updated + UPDATED_PRECISION if updated is not None else (r["md_mtime"] or None)


def _prompts_after_handoff(conn: sqlite3.Connection, r: sqlite3.Row, sessions: Sequence[sqlite3.Row]) -> int:
    """確定・推定（強）で結び付いた会話の本人の入力のうち、引き継ぎを書いた時刻より後のものの数。"""
    reference = _handoff_reference(r)
    if reference is None or not sessions:
        return 0
    after, n = _iso(reference), 0  # 台帳の時刻（…:SS.sssZ）と文字で比べる
    # 引き継ぎより前に終わった会話には、後の入力がない（その会話の入力を数えに行かない）
    ids = [s["id"] for s in sessions if not s["ended_at"] or s["ended_at"] > after]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        n += conn.execute("SELECT COUNT(*) FROM messages WHERE role = 'user' AND ts > ? AND session_id IN (%s)"
                          % ",".join("?" * len(chunk)), [after] + chunk).fetchone()[0]
    return n


def _places_by_path(conn: sqlite3.Connection, paths: Sequence[str]) -> Dict[str, Tuple[int, str]]:
    found: Dict[str, Tuple[int, str]] = {}
    for i in range(0, len(paths), 500):
        chunk = list(paths[i:i + 500])
        for pid, path in conn.execute("SELECT id, path FROM places WHERE path IN (%s)" % ",".join("?" * len(chunk)),
                                      chunk):
            found[path] = (pid, path)
    return found


def _task_rows(conn: sqlite3.Connection, live: Dict[str, LiveSession],
               only: Optional[str] = None) -> List[TaskRow]:
    where, params = (" WHERE name = ?", (only,)) if only else ("", ())
    tasks = conn.execute("SELECT * FROM tasks" + where, params).fetchall()
    linked = _trusted_sessions(conn, only)
    ids = [s["id"] for ss in linked.values() for s in ss]
    prs, said = _pr_urls(conn, ids), _said_sessions(conn, ids)
    repos = {r["name"]: r["repo_resolved"] or r["repo"] for r in tasks}
    places = _places_by_path(conn, sorted({p for p in repos.values() if p}))
    labels = place_labels(conn, [pid for pid, _ in places.values()])
    current = current_task(conn)
    rows = [_task_row(r, linked.get(r["name"], []),
                      [u for s in linked.get(r["name"], []) for u in prs.get(s["id"], [])] + _md_prs(r),
                      places.get(repos[r["name"]] or ""), labels, live,
                      said=any(s["id"] in said for s in linked.get(r["name"], [])),
                      after_handoff=_prompts_after_handoff(conn, r, linked.get(r["name"], [])),
                      current=r["name"] == current) for r in tasks]
    rows.sort(key=lambda r: (r.last_at or "", r.name), reverse=True)
    return rows


# チケットとリポジトリ

def ticket_links(ticket: Optional[str], *, repo: Optional[str], template: Optional[str]) -> List[Tuple[str, Optional[str]]]:
    """チケットの断片ごとの（表示, リンク先）。URL はそのまま、番号は設定の型か origin から作り、
    それ以外は文字だけ（リンク先なし）。"""
    out = []  # type: List[Tuple[str, Optional[str]]]
    base = None
    base_known = False
    for piece in T.ticket_pieces(ticket):
        m = re.fullmatch(r"#?([0-9]+)", piece)
        if "://" in piece:
            out.append((piece, piece))
        elif m:
            n = m.group(1)
            if template:
                url = template.replace("{n}", n)  # type: Optional[str]
            else:
                if not base_known:
                    base, base_known = (origin_web_base(repo) if repo else None), True
                url = "%s/issues/%s" % (base, n) if base else None
            out.append(("#" + n, url))
        else:
            out.append((piece, None))
    return out


def _git_config_path(repo: str) -> Optional[str]:
    dot_git = os.path.join(repo, ".git")
    if os.path.isdir(dot_git):
        return os.path.join(dot_git, "config")
    try:
        with open(dot_git, encoding="utf-8", errors="replace") as f:
            first = f.readline().strip()
    except OSError:
        return None
    if not first.startswith("gitdir:"):
        return None
    gitdir = os.path.normpath(os.path.join(repo, first[len("gitdir:"):].strip()))
    return os.path.join(os.path.dirname(os.path.dirname(gitdir)), "config")  # <本体>/.git/worktrees/<名前> の2つ上


def _origin_url(config_path: str) -> Optional[str]:
    try:
        with open(config_path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    in_origin = False
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            in_origin = re.fullmatch(r'\[remote\s+"origin"\]', line) is not None
        elif in_origin and re.match(r"url\s*=", line):
            return line.partition("=")[2].strip() or None
    return None


def origin_web_base(repo: str) -> Optional[str]:
    config_path = _git_config_path(repo)
    url = _origin_url(config_path) if config_path else None
    if not url:
        return None
    m = re.fullmatch(r"[\w.-]+@([^:/]+):(.+)", url)
    if m:
        host, path = m.group(1), m.group(2)
    else:
        parsed = urlparse(url)
        if parsed.scheme not in ("https", "http", "ssh", "git") or not parsed.hostname:
            return None
        host = parsed.netloc.rpartition("@")[2] if parsed.scheme in ("https", "http") else parsed.hostname
        path = parsed.path
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return "https://%s/%s" % (host, path) if path else None


# カード

def _docs_by_path(conn: sqlite3.Connection, paths: Sequence[str]) -> Dict[str, sqlite3.Row]:
    found: Dict[str, sqlite3.Row] = {}
    for i in range(0, len(paths), 500):
        chunk = list(paths[i:i + 500])
        for r in conn.execute("SELECT id, path, kind, title, body, mtime FROM documents WHERE path IN (%s)"
                              % ",".join("?" * len(chunk)), chunk):
            found[r["path"]] = r
    return found


def _excerpt(body: Optional[str]) -> str:
    lines = (body or "").splitlines()
    i = 0
    if lines and lines[0].strip() == "---":  # 先頭の見出し情報（front matter）は読み飛ばす
        end = next((n for n in range(1, len(lines)) if lines[n].strip() == "---"), None)
        if end is not None:
            i = end + 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines) and lines[i].lstrip().startswith("#"):
        i += 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    para: List[str] = []
    while i < len(lines) and lines[i].strip():
        para.append(lines[i].strip())
        i += 1
    return " ".join(para)[:EXCERPT_CHARS]


def _file_item(path: str, rel_path: str, doc: Optional[sqlite3.Row], kind: Optional[str], relation: Optional[str],
               missing: bool) -> TaskFileItem:
    kind = kind or (doc["kind"] if doc else None) or "other"
    title = (doc["title"] if doc else None) or os.path.basename(path)
    try:
        st = os.stat(path)
        mtime, size = st.st_mtime, st.st_size  # type: Optional[float], Optional[int]
    except OSError:
        mtime, size = None, None
    return TaskFileItem(path=path, rel_path=rel_path, kind=kind, kind_label=KIND_LABELS.get(kind, kind),
                        title=title, excerpt=_excerpt(doc["body"]) if doc else "", relation=relation,
                        doc_id=doc["id"] if doc else None, missing=missing, mtime=mtime, size=size,
                        ext=os.path.splitext(path)[1].lower())


def is_work_file(path: str, kind: str, doc_extensions: Sequence[str]) -> bool:
    """作業用のファイルか：拡張子が資料のものでないか、WORK_DOC_EXTS の拡張子で種類が「その他」のもの。"""
    ext = os.path.splitext(path)[1].lower()
    if ext not in [e.lower() for e in doc_extensions]:
        return True
    return ext in WORK_DOC_EXTS and kind == "other"


def _doc_relations(conn: sqlite3.Connection, ids: Sequence[str]) -> Dict[str, Tuple[str, str]]:
    """パスごとの（最も強い関わり、最も新しい時刻）。task_file（資料でないファイルへの書き込み）は最も弱い。"""
    found: Dict[str, Tuple[str, str]] = {}
    for i in range(0, len(ids), 500):
        chunk = list(ids[i:i + 500])
        for path, rel, ts in conn.execute(
                "SELECT path, rel, COALESCE(ts, '') FROM doc_links "
                "WHERE rel IN ('created', 'edited', 'named', 'read', 'task_file') "
                "AND session_id IN (%s)" % ",".join("?" * len(chunk)), chunk):
            old = found.get(path)
            found[path] = (rel if old is None or _REL_RANK[rel] < _REL_RANK[old[0]] else old[0],
                           max(ts, old[1]) if old else ts)
    return found


class _FolderFiles(NamedTuple):
    documents: List[TaskFileItem]  # 資料（表紙が最初、種類の順、新しい順）
    work: List[TaskFileItem]  # 作業用のファイルの全部（新しい順。カードに並べる上限で切る前）
    cut: bool  # フォルダーを読む上限で切った


def _dir_stats(items: Sequence[TaskFileItem]) -> Dict[str, DirStat]:
    """rel_path のフォルダー（とその上のフォルダー）ごとの、中のファイルの数と一番新しい更新時刻。"""
    counts: Dict[str, int] = {}
    newest: Dict[str, Optional[float]] = {}
    for item in items:
        parts = item.rel_path.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            key = "/".join(parts[:i])
            counts[key] = counts.get(key, 0) + 1
            old = newest.get(key)
            newest[key] = item.mtime if old is None else (old if item.mtime is None else max(old, item.mtime))
    return {key: DirStat(n, newest.get(key)) for key, n in counts.items()}


def _folder_files(conn: sqlite3.Connection, task_dir: str, root: str, home: str, exclude_dirs: Sequence[str],
                  max_depth: int, max_files: int, doc_extensions: Sequence[str],
                  relations: Dict[str, Tuple[str, str]], named: Set[str]) -> _FolderFiles:
    """タスクのフォルダーのファイルを、資料と作業用のファイルに分ける。作業用のファイルが多くても資料を切らない
    よう、フォルダーは max_files まで読み、並べる数の上限は作業用のファイルにだけ当てる。"""
    paths, cut = T.list_task_files(task_dir, exclude_dirs=exclude_dirs, max_depth=max_depth, max_files=max_files)
    docs = _docs_by_path(conn, paths)
    documents: List[Tuple[Tuple, TaskFileItem]] = []
    work: List[TaskFileItem] = []
    for p in paths:
        kind = T.task_doc_kind(p, root) or (docs[p]["kind"] if p in docs else classify_kind(p, home, root))
        rel = relations.get(p, ("named", "") if p in named else (None, ""))[0]
        item = _file_item(p, os.path.relpath(p, task_dir), docs.get(p), kind, _REL_LABELS.get(rel) if rel else None,
                          False)
        if is_work_file(p, kind, doc_extensions):
            work.append(item)
            continue
        order = (0 if os.path.basename(p) == T.TASK_MD and os.path.dirname(p) == task_dir else 1,
                 _KIND_ORDER.index(kind) if kind in _KIND_ORDER else len(_KIND_ORDER), -(item.mtime or 0.0), p)
        documents.append((order, item))
    documents.sort(key=lambda x: x[0])
    work.sort(key=lambda i: (-(i.mtime or 0.0), i.rel_path))
    return _FolderFiles([item for _, item in documents], work, cut)


def _shown_work(work: List[TaskFileItem]) -> List[TaskFileItem]:
    """カードに並べる作業用のファイル：新しい順の work から WORK_FILES_LIMIT まで取り、直下のファイル、フォルダーの
    名前の順に並べ直す（フォルダーの中は新しい順）。"""
    shown = work[:WORK_FILES_LIMIT]
    shown.sort(key=lambda i: (os.path.dirname(i.rel_path) != "", os.path.dirname(i.rel_path), -(i.mtime or 0.0),
                              i.rel_path))
    return shown


def _copied(path: str, task_dir: str) -> bool:
    """タスクのフォルダーの直下に、同じ名前で同じ大きさの普通のファイルがあるか（コピー済みの目安）。"""
    mine = os.path.join(task_dir, os.path.basename(path))
    try:
        return os.path.isfile(mine) and os.path.getsize(mine) == os.path.getsize(path)
    except OSError:
        return False


def _doc_bundles(conn: sqlite3.Connection, task_dir: str, root: str, relations: Dict[str, Tuple[str, str]],
                 named: Set[str]) -> Tuple[List[TaskFileItem], List[TaskFileItem]]:
    """共通の資料とほかの場所の資料。どちらも新しい順で、全部を返す（カードに並べるのは呼ぶ側が切る）。"""
    shared_dir = os.path.join(root, T.SHARED_DIR)
    candidates = {p for p in list(relations) + sorted(named) if not T.within(p, task_dir)}
    docs = _docs_by_path(conn, sorted(candidates))
    shared: List[Tuple[str, TaskFileItem]] = []
    other: List[Tuple[str, TaskFileItem]] = []
    for p in candidates:
        rel, ts = relations.get(p, ("named", ""))
        if p not in docs and p not in named:
            continue  # ほかの場所の資料は、資料とみなされたものだけ（名指しは別）
        missing = p not in docs and not os.path.exists(p)
        item = _file_item(p, p, docs.get(p), None, _REL_LABELS[rel], missing)
        if T.within(p, shared_dir):
            shared.append((ts, item))
        else:
            item.copied = _copied(p, task_dir)
            other.append((ts, item))
    for bundle in (shared, other):
        bundle.sort(key=lambda x: x[1].path)
        bundle.sort(key=lambda x: x[0], reverse=True)
    return [i for _, i in shared], [i for _, i in other]


def _after(conn: sqlite3.Connection, newest: Optional[sqlite3.Row], *, no_here: bool,
           reference: Optional[float]) -> Optional[Tuple[str, str]]:
    """「その後の会話の要約」：最新の対話セッションの（要約か最後の依頼、終わりの時刻）。
    現在地がなければ、時刻によらず最新の要約（なければ最後の依頼）。あれば、本人の最後の入力が reference
    （task.md を書いた時刻）より後のときだけ出し、要約はそれも reference より後のときだけ使う（前なら最後の依頼）。
    引き継ぎを書いたセッションはその後も応答するので、終わりの時刻では比べない。"""
    if newest is None:
        return None
    recap = (newest["recap"] or "").strip()
    prompt = (newest["last_prompt"] or "").strip()
    if no_here:
        text = recap or prompt
    elif reference is not None and (_epoch(_last_prompt_at(conn, newest)) or 0.0) > reference:
        text = recap if recap and (_epoch(newest["recap_at"]) or 0.0) > reference else prompt
    else:
        text = ""
    return (text, newest["ended_at"]) if text else None


def _last_prompt_at(conn: sqlite3.Connection, session: sqlite3.Row) -> Optional[str]:
    """本人の最後の入力の時刻。入力の記録がなければセッションの始まりの時刻。"""
    found = conn.execute("SELECT MAX(ts) FROM messages WHERE session_id = ? AND role = 'user'",
                         (session["id"],)).fetchone()[0]
    return found or session["started_at"]


def _sessions_list(conn: sqlite3.Connection, task: str, live: Dict[str, LiveSession]) -> List[TaskSessionItem]:
    links = {r["session_id"]: r for r in conn.execute(
        "SELECT ts.session_id, ts.rule, ts.confidence FROM task_sessions ts "
        "JOIN sessions s ON s.id = ts.session_id WHERE ts.task = ? AND s.kind != 'empty'", (task,))}
    rows = session_rows(conn, list(links), live=live)
    parent_of: Dict[str, str] = {}
    for src, dst in conn.execute("SELECT src, dst FROM relations WHERE type = 'child'"):
        if src in links and dst in links:
            parent_of[dst] = src
    n_children: Dict[str, int] = {}
    for child, parent in parent_of.items():
        n_children[parent] = n_children.get(parent, 0) + 1
    items = []
    for sid, link in links.items():
        row = rows.get(sid)
        if row is None or sid in parent_of:
            continue  # 親がこのタスクにあるヘッドレスは、親の行の数に畳む
        items.append(TaskSessionItem(row=row, rule_label=RULE_LABELS.get(link["rule"], link["rule"]),
                                     confidence=link["confidence"],
                                     confidence_label=CONFIDENCE_LABELS.get(link["confidence"], link["confidence"]),
                                     n_children=n_children.get(sid, 0)))
    items.sort(key=lambda i: i.row.id)
    items.sort(key=lambda i: _epoch(i.row.ended_at) or 0.0, reverse=True)
    return items


class _TaskDocs(NamedTuple):
    folder: _FolderFiles
    shared: List[TaskFileItem]  # 共通の資料の全部（新しい順）
    other: List[TaskFileItem]  # ほかの場所の資料の全部（新しい順）


def _task_docs(conn: sqlite3.Connection, r: sqlite3.Row, trusted_ids: Sequence[str], *, home: str,
               exclude_dirs: Sequence[str], max_depth: int, max_files: int,
               doc_extensions: Sequence[str]) -> _TaskDocs:
    """タスクの資料の3つの束と作業用のファイル（カードに並べる上限で切る前）。r は台帳の tasks の行。"""
    task_dir, root = r["path"], os.path.dirname(r["path"])
    relations = _doc_relations(conn, list(trusted_ids))
    named = set(json.loads(r["refs"] or "[]"))
    folder = _folder_files(conn, task_dir, root, home, exclude_dirs, max_depth, max_files, doc_extensions, relations,
                           named)
    shared, other = _doc_bundles(conn, task_dir, root, relations, named)
    return _TaskDocs(folder, shared, other)


def _pinned_item(conn: sqlite3.Connection, path: str, task_dir: str, root: str, home: str) -> TaskFileItem:
    """印を付けたが、今はタスクの資料の一覧にない資料の行（会話を外したときなど）。ファイルがなければ見つからない
    行にする。種類の決め方は、タスクのフォルダーの資料と同じ。"""
    doc = _docs_by_path(conn, [path]).get(path)
    kind = T.task_doc_kind(path, root) or (doc["kind"] if doc else None) or classify_kind(path, home, root)
    inside = T.within(path, task_dir)
    item = _file_item(path, os.path.relpath(path, task_dir) if inside else path, doc, kind, None,
                      not os.path.isfile(path))
    if not inside and not T.within(path, os.path.join(root, T.SHARED_DIR)):
        item.copied = _copied(path, task_dir)
    return item


def _take_pins(conn: sqlite3.Connection, name: str, task_dir: str, home: str, docs: _TaskDocs,
               doc_extensions: Sequence[str]) -> Tuple[List[TaskFileItem], List[TaskFileItem], _TaskDocs]:
    """印を付けた資料と、印を付けた作業用のファイル（どちらも付けた順）と、それを除いた束。一覧にあるファイルは、
    その行（関わりなど）をそのまま使う。一覧にないファイルは、タスクのフォルダーの中で作業用のファイルに当たる物
    （消えたファイルも、拡張子と種類で決める）を作業用のファイルの印にし、ほかは資料の印にする。"""
    pins = task_pins(conn, name, task_dir)
    if not pins:
        return [], [], docs
    work = {item.path: item for item in docs.folder.work}
    listed = {item.path: item for item in docs.folder.documents + docs.shared + docs.other}
    root = os.path.dirname(task_dir)
    pinned: List[TaskFileItem] = []
    work_pinned: List[TaskFileItem] = []
    for p in pins:
        if p in work:
            work_pinned.append(work[p])
        elif p in listed:
            pinned.append(listed[p])
        else:
            item = _pinned_item(conn, p, task_dir, root, home)
            outside = p == task_dir or not T.within(p, task_dir)
            (pinned if outside or not is_work_file(p, item.kind, doc_extensions) else work_pinned).append(item)
    taken = set(pins)

    def rest(items: List[TaskFileItem]) -> List[TaskFileItem]:
        return [item for item in items if item.path not in taken]

    folder = docs.folder._replace(documents=rest(docs.folder.documents), work=rest(docs.folder.work))
    return pinned, work_pinned, _TaskDocs(folder, rest(docs.shared), rest(docs.other))


def task_doc_paths(conn: sqlite3.Connection, name: str, *, home: str, exclude_dirs: Sequence[str],
                   max_depth: int = 6, doc_extensions: Sequence[str] = tuple(DEFAULT_DOC_EXTENSIONS),
                   max_files: int = 3000) -> Set[str]:
    """タスクの資料（このタスクのフォルダー・共通の資料・ほかの場所の資料）の全部の絶対パス。印の有無を問わず、
    カードに並べる上限で切る前。作業用のファイルは入れない。台帳にないタスクなら空。"""
    r = conn.execute("SELECT * FROM tasks WHERE name = ?", (name,)).fetchone()
    if r is None:
        return set()
    trusted = _trusted_sessions(conn, name).get(name, [])
    docs = _task_docs(conn, r, [s["id"] for s in trusted], home=home, exclude_dirs=exclude_dirs, max_depth=max_depth,
                      max_files=max_files, doc_extensions=doc_extensions)
    return {item.path for item in docs.folder.documents + docs.shared + docs.other}


def task_work_paths(conn: sqlite3.Connection, name: str, *, home: str, exclude_dirs: Sequence[str],
                    max_depth: int = 6, doc_extensions: Sequence[str] = tuple(DEFAULT_DOC_EXTENSIONS),
                    max_files: int = 3000) -> Set[str]:
    """タスクの作業用のファイルの全部の絶対パス（カードに並べる上限で切る前。読み方はカードと同じ）。
    台帳にないタスクなら空。"""
    r = conn.execute("SELECT * FROM tasks WHERE name = ?", (name,)).fetchone()
    if r is None:
        return set()
    docs = _task_docs(conn, r, [], home=home, exclude_dirs=exclude_dirs, max_depth=max_depth, max_files=max_files,
                      doc_extensions=doc_extensions)
    return {item.path for item in docs.folder.work}


def is_cleanup_candidate(path: str, task_dir: str, patterns: Sequence[str]) -> bool:
    """片付け候補の名前か：タスクのフォルダーの中の task.md 以外のファイルで、名前が patterns のどれかに合う
    （fnmatch の形。大文字と小文字は区別する）。"""
    name = os.path.basename(path)
    if not T.within(path, task_dir) or path == task_dir or name.lower() == T.TASK_MD.lower():
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def task_cleanup_paths(conn: sqlite3.Connection, name: str, *, home: str, exclude_dirs: Sequence[str],
                       patterns: Sequence[str], max_depth: int = 6,
                       doc_extensions: Sequence[str] = tuple(DEFAULT_DOC_EXTENSIONS),
                       max_files: int = 3000) -> Set[str]:
    """カードに片付け候補の印が付くファイルの絶対パス（このタスクのフォルダーの資料と作業用のファイルのうち、
    印（★）のないもの。カードに並べる上限で切る前。読み方はカードと同じ）。台帳にないタスクなら空。"""
    r = conn.execute("SELECT * FROM tasks WHERE name = ?", (name,)).fetchone()
    if r is None:
        return set()
    docs = _task_docs(conn, r, [], home=home, exclude_dirs=exclude_dirs, max_depth=max_depth, max_files=max_files,
                      doc_extensions=doc_extensions)
    pins = set(task_pins(conn, name, r["path"]))
    return {item.path for item in docs.folder.documents + docs.folder.work
            if item.path not in pins and is_cleanup_candidate(item.path, r["path"], patterns)}


def task_detail(conn: sqlite3.Connection, name: str, *, live: Dict[str, LiveSession], home: str,
                exclude_dirs: Sequence[str], ticket_template: Optional[str],
                default_branches: Sequence[str] = ("main", "master", "develop"),
                max_depth: int = 6, doc_extensions: Sequence[str] = tuple(DEFAULT_DOC_EXTENSIONS),
                max_files: int = 3000, cleanup_patterns: Sequence[str] = ()) -> Optional[TaskDetail]:
    found = _task_rows(conn, live, only=name)
    if not found:
        return None
    row = found[0]
    r = conn.execute("SELECT * FROM tasks WHERE name = ?", (name,)).fetchone()
    task_dir = r["path"]
    sections = json.loads(r["sections"] or "{}")
    trusted = _newest(_trusted_sessions(conn, name).get(name, []))
    interactive = [s for s in trusted if s["kind"] == "interactive"]
    task_md = os.path.join(task_dir, T.TASK_MD)

    updated = _local_epoch(r["updated"])
    after = _after(conn, interactive[0] if interactive else None, no_here=not sections.get("現在地", "").strip(),
                   reference=_handoff_reference(r))

    warnings = []
    if not r["frontmatter_ok"]:
        warnings.append("task.md の見出し情報を読めません")
    alias = r["stage_raw"] if r["stage_raw"] is not None and r["stage_raw"].strip().lower() in T.STAGE_ALIASES else None
    if r["stage_raw"] is not None and r["stage_raw"] not in T.STAGES and alias is None:
        warnings.append("段階の値を読めません: %s" % r["stage_raw"])
    if not sections.get("現在地", "").strip():
        warnings.append("task.md に現在地がありません")

    repo = r["repo_resolved"] or r["repo"]
    skip = set(default_branches) | {"HEAD"}
    branch = r["branch"] or next((s["branch"] for s in interactive if s["branch"] and s["branch"] not in skip), None)
    urls = _pr_urls(conn, [s["id"] for s in trusted])
    prs = merged_prs(sorted({u for s in trusted for u in urls.get(s["id"], [])}), _md_prs(r), repo=repo)
    pr_said = bool(_said_sessions(conn, [s["id"] for s in trusted]))

    docs = _task_docs(conn, r, [s["id"] for s in trusted], home=home, exclude_dirs=exclude_dirs, max_depth=max_depth,
                      max_files=max_files, doc_extensions=doc_extensions)
    pinned, work_pinned, docs = _take_pins(conn, name, task_dir, home, docs, doc_extensions)
    folder, shared, other = docs
    for item in folder.documents + folder.work:
        item.cleanup = is_cleanup_candidate(item.path, task_dir, cleanup_patterns)
    md_doc = _docs_by_path(conn, [task_md]).get(task_md)
    shown_work = _shown_work(folder.work)
    subtasks = link_subtasks(read_subtasks(task_md),
                             pinned + folder.documents + shared[:DOC_BUNDLE_LIMIT] + other[:DOC_BUNDLE_LIMIT]
                             + work_pinned + shown_work, task_dir=task_dir, home=home)
    return TaskDetail(
        row=row, path=task_dir, task_md=task_md, md_mtime=r["md_mtime"], md_size=r["md_size"],
        task_md_doc_id=md_doc["id"] if md_doc else None, created=r["created"],
        updated_at=_iso(updated) if updated is not None else (_iso(r["md_mtime"]) if r["md_mtime"] else None),
        sections=sections, after=after, warnings=warnings, ticket_links=ticket_links(r["ticket"], repo=repo,
                                                                                    template=ticket_template),
        branch=branch, prs=prs, folder_files=folder.documents, folder_cut=folder.cut,
        shared_docs=shared[:DOC_BUNDLE_LIMIT],
        other_docs=other[:DOC_BUNDLE_LIMIT], sessions=_sessions_list(conn, name, live),
        repo=repo, shared_total=len(shared), other_total=len(other), work_files=shown_work,
        work_total=len(folder.work) + len(work_pinned), pinned=pinned, work_pinned=work_pinned, doc_dirs=_dir_stats(folder.documents),
        work_dirs=_dir_stats(folder.work), pr_said=pr_said, stage_alias=alias, versions=list_versions(conn, name),
        version_diff=version_diff(conn, name), long_sections=long_sections(sections), subtasks=subtasks,
        current=row.current)


def link_subtasks(subs: Sequence[ST.Subtask], items: Sequence[TaskFileItem], *, task_dir: str,
                  home: str) -> List[SubtaskView]:
    """サブタスクの行と補足に書かれた、カードに並ぶファイル（items）を結ぶ。書き方は、リンク（[名前](パス)）・
    @パス・ファイルの名前（タスクのフォルダーか置き場所からの相対パス、~ か / で始まるパス、ほかのファイルと重ならない
    拡張子付きのファイル名）。結んだファイルの行の subtasks に、そのサブタスクの文を足す。"""
    root = os.path.dirname(task_dir)
    by_path: Dict[str, TaskFileItem] = {}
    for item in items:
        by_path.setdefault(item.path, item)
    owners: Dict[str, Set[str]] = {}  # 書かれうる名前 → パス
    for path in by_path:
        for name in _written_names(path, task_dir, root, home):
            owners.setdefault(name, set()).add(path)
    names = sorted(((name, next(iter(paths))) for name, paths in owners.items() if len(paths) == 1),
                   key=lambda x: -len(x[0]))  # 長い名前から（design-plan.md を plan.md より先に）
    base_counts: Dict[str, int] = {}
    for path in by_path:
        base_counts[os.path.basename(path)] = base_counts.get(os.path.basename(path), 0) + 1
    views: List[SubtaskView] = []
    for sub in subs:
        found: Dict[str, Tuple[int, int]] = {}  # パス → (何行目の文か, 位置)
        for k, text in enumerate([sub.text] + [t for _, t in sub.notes]):
            for at, ref in ST.references(text):
                path = _ref_path(ref, task_dir, home)
                if path in by_path and path not in found:
                    found[path] = (k, at)
            for name, path in names:
                if path not in found:
                    at = ST.mention_at(text, name)
                    if at >= 0:
                        found[path] = (k, at)
        docs = []
        for path, _ in sorted(found.items(), key=lambda x: x[1]):
            item = by_path[path]
            if sub.text not in item.subtasks:
                item.subtasks.append(sub.text)
            label = os.path.basename(path)
            if base_counts.get(label, 0) > 1 and T.within(path, task_dir):
                label = os.path.relpath(path, task_dir)
            docs.append(SubtaskDoc(label=label, item=item))
        views.append(SubtaskView(sub=sub, docs=docs))
    return views


def _written_names(path: str, task_dir: str, root: str, home: str) -> List[str]:
    """サブタスクの行に書かれうる、そのファイルの名前：タスクのフォルダーの中なら相対パス、置き場所の中（共通の資料）
    なら置き場所からの相対パス、~ の形と絶対パス、拡張子付きで4字以上のファイル名。"""
    names = [path]
    if home and T.within(path, home):
        names.append("~" + path[len(home.rstrip("/")):])
    for base in (task_dir, root):
        if path != base and T.within(path, base):
            names.append(os.path.relpath(path, base))
            break
    name = os.path.basename(path)
    if os.path.splitext(name)[1] and len(name) >= 4:
        names.append(name)
    return names


def _ref_path(ref: str, task_dir: str, home: str) -> str:
    """リンクと @ のパスの絶対パス（~ はホーム、相対はタスクのフォルダーから。%XX は戻す）。"""
    ref = unquote(ref.strip())
    if ref == "~" or ref.startswith("~/"):
        ref = home.rstrip("/") + ref[1:]
    return os.path.normpath(ref if os.path.isabs(ref) else os.path.join(task_dir, ref))


# tsuzuki task list（台帳を使わない）

def task_lines(tasks_root: str, *, include_done: bool) -> List[str]:
    found: List[Tuple[float, str]] = []
    for task_dir in T.discover_tasks(tasks_root):
        md = os.path.join(task_dir, T.TASK_MD)
        try:
            mtime = os.stat(md).st_mtime
            with open(md, encoding="utf-8", errors="replace") as f:
                tf = T.parse_task_md(f.read())
        except OSError:
            continue
        status = "done" if tf.stage == "完了" else ("waiting" if tf.waiting else "active")
        if status == "done" and not include_done:
            continue
        title = T.task_title(tf, os.path.basename(task_dir))
        found.append((mtime, "\t".join((STATUS_LABELS[status], T.stage_label(tf.stage), title, task_dir))))
    found.sort(key=lambda x: (-x[0], x[1]))
    return [line for _, line in found]
