"""今動いている会話の状態を分け、一覧の行とカードの印にする。

状態は Claude Code が ~/.claude/sessions/<pid>.json に書く status・waitingFor・statusUpdatedAt から決める
（sources/live.py）。分け方は Claude Code 自身の分け方（許可・質問・なし）に合わせる。値は Claude Code の内部の
ものなので、知らない値は「実行中」（状態が分からない）に倒し、本人を待っている印にはしない。

返事待ち（Claude の応答が終わって、本人の番になっている）は、その状態になってから REPLY_HOURS までで、過ぎたら
「開いたまま」にする。読むだけで、台帳には書かない。
"""
import hashlib
import json
import sqlite3
from typing import Dict, Iterable, Optional, Sequence, Set

from tsuzuki.sources.live import LiveSession

PERMISSION, QUESTION, REPLY, BUSY, IDLE, UNKNOWN = "permission", "question", "reply", "busy", "idle", "unknown"
# 状態ごとの印。並びは急ぐ順（タスクの印は、結び付いた会話のうち一番急ぐもの）
STATES = {PERMISSION: "許可待ち", QUESTION: "答え待ち", REPLY: "返事待ち", BUSY: "動作中", IDLE: "開いたまま",
          UNKNOWN: "実行中"}
URGENCY = tuple(STATES)
TURN = (PERMISSION, QUESTION, REPLY)  # 本人を待っている状態
TURN_LABELS = frozenset(STATES[state] for state in TURN)  # 目立たせる印
REPLY_HOURS = 24
QUESTION_REASONS = ("input needed",)  # waitingFor のうち、質問（ほかの理由は許可とみなす）
NOT_BLOCKING = ("dialog open",)  # 本人が画面のダイアログを開いているだけ（応答の終わった会話と同じに扱う）


def classify(s: LiveSession, *, now: float, talked: Optional[Set[str]] = None) -> str:
    """状態の鍵（STATES）。返事待ちは REPLY_HOURS を過ぎたら IDLE。時刻のない返事待ちは、いつからか分からないので
    IDLE に倒す。talked（台帳で入力が1回以上ある会話）を渡せば、そこにない会話（起動しただけで、まだ何も送って
    いない）の返事待ちも IDLE にする。claude -p（entrypoint が sdk で始まる）の会話は、本人が答える物ではないので、
    本人を待っている状態にはしない（UNKNOWN）。"""
    state = _classify(s, now=now, talked=talked)
    return UNKNOWN if _is_sdk(s) and state in TURN else state


def _classify(s: LiveSession, *, now: float, talked: Optional[Set[str]]) -> str:
    if s.status == "busy":
        return BUSY
    if s.status == "waiting" and s.waiting_for not in NOT_BLOCKING:
        return QUESTION if s.waiting_for in QUESTION_REASONS else PERMISSION
    if s.status in ("idle", "waiting"):
        if s.status_at is None or now - s.status_at > REPLY_HOURS * 3600:
            return IDLE
        return REPLY if talked is None or s.session_id in talked else IDLE
    return UNKNOWN


def _is_sdk(s: LiveSession) -> bool:
    return s.entrypoint.startswith("sdk")


def annotate(live: Dict[str, LiveSession], *, now: float, talked: Optional[Set[str]] = None) -> Dict[str, LiveSession]:
    """live のそれぞれに state（classify の鍵）を付けて、そのまま返す（一覧の印に使う）。"""
    for s in live.values():
        s.state = classify(s, now=now, talked=talked)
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
    return "" if s is None else STATES[_state(s)]


def most_urgent(sessions: Iterable[Optional[LiveSession]]) -> str:
    """いくつかの会話のうち、一番急ぐものの印（タスクの印）。動いているものがなければ空。"""
    states = [_state(s) for s in sessions if s is not None]
    return STATES[min(states, key=URGENCY.index)] if states else ""


def signature(live: Dict[str, LiveSession]) -> str:
    """動いている会話の状態の印（画面は、これが変わったら一覧を取り直す）。会話と状態だけで決まる。claude -p は、
    始まりと終わりのたびに取り直さないよう除く。"""
    states = sorted((s.session_id, _state(s)) for s in live.values() if not _is_sdk(s))
    return hashlib.sha1(json.dumps(states).encode("utf-8")).hexdigest()[:16]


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
