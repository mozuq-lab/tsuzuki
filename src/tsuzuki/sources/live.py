"""実行中のセッション（~/.claude/sessions/<pid>.json）を読む。読むだけで書かない。

Claude Code はこのファイルに、会話の状態（status：busy・idle・waiting）と、待っている理由（waitingFor）、
状態が変わった時刻（statusUpdatedAt。UNIX ミリ秒）も書く。値の意味の分け方は now.py にある。
spare が true のものは、先に起こしておいた予備のプロセスで、会話ではないので読まない。
"""
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional


@dataclass
class LiveSession:
    pid: int
    session_id: str
    cwd: str
    status: str
    waiting_for: str = ""
    status_at: Optional[float] = None  # 状態が変わった時刻（UNIX 秒）。分からなければ None
    entrypoint: str = ""
    kind: str = ""
    name: str = ""
    state: str = ""  # now.annotate が付ける状態の鍵（now.STATES）。付けていなければ空


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _seconds(value: object) -> Optional[float]:
    """UNIX ミリ秒を秒に。数でなければ（bool も）、また有限の正の数でなければ None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value) / 1000.0
    except OverflowError:  # float にならない大きな整数
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def live_sessions(claude_dir: Path, *, alive: Callable[[int], bool] = pid_alive) -> Dict[str, LiveSession]:
    result = {}  # type: Dict[str, LiveSession]
    d = Path(claude_dir) / "sessions"
    try:
        files = sorted(d.glob("*.json"))
    except OSError:
        return result
    for p in files:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        pid, session = rec.get("pid"), rec.get("sessionId")
        if isinstance(pid, bool) or not isinstance(pid, int) or not isinstance(session, str):
            continue
        if rec.get("spare") is True or session in result or not alive(pid):
            continue
        result[session] = LiveSession(pid, session, _text(rec.get("cwd")), _text(rec.get("status")),
                                      waiting_for=_text(rec.get("waitingFor")),
                                      status_at=_seconds(rec.get("statusUpdatedAt")),
                                      entrypoint=_text(rec.get("entrypoint")), kind=_text(rec.get("kind")),
                                      name=_text(rec.get("name")))
    return result
