"""今動いている会話の状態を分け、「あなたの番」の束を作る。

状態は Claude Code が ~/.claude/sessions/<pid>.json に書く status・waitingFor・statusUpdatedAt から決める
（sources/live.py）。分け方は Claude Code 自身の分け方（許可・質問・なし）に合わせる。値は Claude Code の内部の
ものなので、知らない値は「実行中」（状態が分からない）に倒し、あなたの番には数えない。

返事待ち（Claude の応答が終わって、本人の番になっている）は、その状態になってから REPLY_HOURS まで数える。
過ぎたものと、本人が「見た」にしたものは「開いたまま」に畳む。見たことは「そのセッションの、その時刻に始まった
返事待ち」に付ける（台帳の meta の SEEN_KEY に {セッション: 時刻（UNIX ミリ秒）} の JSON）。状態が変われば時刻が
変わるので、次の返事待ちはまた数える。読むだけのほかは、この見たことだけを台帳に書く。
"""
import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set

from tsuzuki.sources.live import LiveSession
from tsuzuki.store import get_meta, set_meta

PERMISSION, QUESTION, REPLY, BUSY, IDLE, UNKNOWN = "permission", "question", "reply", "busy", "idle", "unknown"
TURN, WORKING, OPEN = "turn", "working", "open"  # 束：あなたの番・動いている・開いたまま
# 状態ごとの（一覧の印、束）。並びは急ぐ順（タスクの印は、結び付いた会話のうち一番急ぐもの）
STATES = {
    PERMISSION: ("許可待ち", TURN),
    QUESTION: ("答え待ち", TURN),
    REPLY: ("返事待ち", TURN),
    BUSY: ("動作中", WORKING),
    IDLE: ("開いたまま", OPEN),
    UNKNOWN: ("実行中", OPEN),
}
URGENCY = tuple(STATES)
TURN_LABELS = frozenset(label for label, group in STATES.values() if group == TURN)  # 目立たせる印
GROUPS = ((TURN, "あなたの番"), (WORKING, "動いている"), (OPEN, "開いたまま"))
REPLY_HOURS = 24
SEEN_KEY = "now_seen"
QUESTION_REASONS = ("input needed",)  # waitingFor のうち、質問（ほかの理由は許可とみなす）
NOT_BLOCKING = ("dialog open",)  # 本人が画面のダイアログを開いているだけ（応答の終わった会話と同じに扱う）


@dataclass
class NowItem:
    """束の1行。title から後ろは decorate が足す。"""
    session_id: str
    state: str  # STATES の鍵
    since: Optional[float]  # その状態になった時刻（UNIX 秒）
    pid: int
    cwd: str
    entrypoint: str
    name: str
    title: str = ""
    place: str = ""
    task: Optional[str] = None  # 結び付いたタスクのフォルダー名
    task_title: str = ""
    ticket: str = ""

    @property
    def label(self) -> str:
        return STATES[self.state][0]

    @property
    def group(self) -> str:
        return STATES[self.state][1]

    @property
    def at_ms(self) -> Optional[int]:
        return ms(self.since)


def ms(seconds: Optional[float]) -> Optional[int]:
    return None if seconds is None else int(round(seconds * 1000))


def classify(s: LiveSession, *, now: float, seen: Dict[str, int], talked: Optional[Set[str]] = None) -> str:
    """状態の鍵（STATES）。返事待ちは REPLY_HOURS を過ぎたか、見たことになっていれば IDLE。時刻のない返事待ちは、
    いつからか分からないので IDLE に倒す（数に入れ続けないため）。talked（台帳で入力が1回以上ある会話）を渡せば、
    そこにない会話（起動しただけで、まだ何も送っていない）の返事待ちも IDLE にする。claude -p（entrypoint が
    sdk で始まる）の会話は、本人が答える物ではないので、あなたの番にはしない（UNKNOWN）。"""
    state = _classify(s, now=now, seen=seen, talked=talked)
    if s.entrypoint.startswith("sdk") and STATES[state][1] == TURN:
        return UNKNOWN
    return state


def _classify(s: LiveSession, *, now: float, seen: Dict[str, int], talked: Optional[Set[str]]) -> str:
    if s.status == "busy":
        return BUSY
    if s.status == "waiting" and s.waiting_for not in NOT_BLOCKING:
        return QUESTION if s.waiting_for in QUESTION_REASONS else PERMISSION
    if s.status in ("idle", "waiting"):
        if s.status_at is None or now - s.status_at > REPLY_HOURS * 3600:
            return IDLE
        if talked is not None and s.session_id not in talked:
            return IDLE
        return IDLE if seen.get(s.session_id) == ms(s.status_at) else REPLY
    return UNKNOWN


def annotate(live: Dict[str, LiveSession], *, now: float, seen: Dict[str, int],
             talked: Optional[Set[str]] = None) -> Dict[str, LiveSession]:
    """live のそれぞれに state（classify の鍵）を付けて、そのまま返す（一覧の印に使う）。"""
    for s in live.values():
        s.state = classify(s, now=now, seen=seen, talked=talked)
    return live


def talked_ids(conn: sqlite3.Connection, ids: Sequence[str]) -> Set[str]:
    """ids のうち、台帳で入力が1回以上ある会話。"""
    ids = list(ids)
    found = set()  # type: Set[str]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        found.update(r[0] for r in conn.execute(
            "SELECT id FROM sessions WHERE n_prompts > 0 AND id IN (%s)" % ",".join("?" * len(chunk)), chunk))
    return found


def _state(s: LiveSession) -> str:
    """付けた状態の鍵。付けていない（annotate を通していない）か知らない鍵なら UNKNOWN。"""
    return s.state if s.state in STATES else UNKNOWN


def label_of(s: Optional[LiveSession]) -> str:
    """一覧の印。動いていなければ空。状態を付けていなければ「実行中」。"""
    return "" if s is None else STATES[_state(s)][0]


def most_urgent(sessions: Iterable[Optional[LiveSession]]) -> str:
    """いくつかの会話のうち、一番急ぐものの印（タスクの印）。動いているものがなければ空。"""
    states = [_state(s) for s in sessions if s is not None]
    return STATES[min(states, key=URGENCY.index)][0] if states else ""


# 見たこと

def read_seen(conn: sqlite3.Connection) -> Dict[str, int]:
    try:
        data = json.loads(get_meta(conn, SEEN_KEY) or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)}


def mark_seen(conn: sqlite3.Connection, session_id: str, at_ms: int, live_ids: Iterable[str]) -> None:
    """見たことにする。動いていないセッションの分は、ついでに消す。読む前に書き込みの鍵を取る（BEGIN IMMEDIATE）
    ので、ほかの「見た」（同じ台帳のほかの Tsuzuki も）と、読んでから書くまでの間が重ならない。"""
    alive = set(live_ids)
    conn.execute("BEGIN IMMEDIATE")
    try:
        seen = {k: v for k, v in read_seen(conn).items() if k in alive}
        seen[session_id] = at_ms
        set_meta(conn, SEEN_KEY, json.dumps(seen, sort_keys=True))
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


# 束

def collect(conn: sqlite3.Connection, live: Dict[str, LiveSession], *, now: float,
            seen: Dict[str, int]) -> List[NowItem]:
    """束の項目を、急ぐ順・その中で新しい順に。claude -p（entrypoint が sdk で始まる）と、台帳でヘッドレスの
    セッションは除く。台帳で入力のない会話は、返事待ちにしない（classify の talked）。"""
    ids = list(live)
    headless = set()
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        headless.update(r[0] for r in conn.execute(
            "SELECT id FROM sessions WHERE kind = 'headless' AND id IN (%s)" % ",".join("?" * len(chunk)), chunk))
    talked = talked_ids(conn, ids)
    items = [NowItem(s.session_id, classify(s, now=now, seen=seen, talked=talked), s.status_at, s.pid, s.cwd,
                     s.entrypoint, s.name)
             for s in live.values() if not s.entrypoint.startswith("sdk") and s.session_id not in headless]
    items.sort(key=lambda it: (URGENCY.index(it.state), -(it.since or 0.0), it.session_id))
    return items


def signature(items: Sequence[NowItem]) -> str:
    """束の印。状態と、その時刻と、並びだけで決まる（題は台帳の更新の後に取り直して追いつく）。"""
    text = json.dumps([[it.session_id, it.state, it.at_ms] for it in items])
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def turn_count(items: Sequence[NowItem]) -> int:
    return sum(1 for it in items if it.group == TURN)


def linked_tasks(conn: sqlite3.Connection, ids: Sequence[str]) -> Dict[str, sqlite3.Row]:
    """セッションごとに、結び付いたタスクを1つ（確定と推定（強）のうち、確定、次に task.md の新しいもの）。
    行は name・title・ticket を持つ。"""
    ids = list(ids)
    tasks = {}  # type: Dict[str, sqlite3.Row]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for r in conn.execute(
                "SELECT ts.session_id, t.name, t.title, t.ticket FROM task_sessions ts JOIN tasks t ON t.name = ts.task "
                "WHERE ts.confidence IN ('confirmed', 'strong') AND ts.session_id IN (%s) "
                "ORDER BY ts.confidence = 'confirmed' DESC, t.md_mtime DESC, t.name DESC" % ",".join("?" * len(chunk)),
                chunk):
            tasks.setdefault(r["session_id"], r)
    return tasks


def decorate(conn: sqlite3.Connection, items: List[NowItem], *, labels: Dict[str, str],
             titles: Dict[str, str]) -> List[NowItem]:
    """題と場所と、結び付いたタスク（linked_tasks）を足す。titles・labels は台帳のセッションの題と場所の短い名前
    （views.session_rows から）。台帳にない会話の題は、Claude Code の付けた名前か、作業ディレクトリの名前。"""
    tasks = linked_tasks(conn, [it.session_id for it in items])
    for it in items:
        it.title = titles.get(it.session_id) or it.name or _basename(it.cwd) or it.session_id[:8]
        it.place = labels.get(it.session_id, "")
        found = tasks.get(it.session_id)
        if found is not None:
            it.task, it.task_title, it.ticket = found["name"], found["title"], found["ticket"] or ""
    return items


def _basename(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1] if path else ""
