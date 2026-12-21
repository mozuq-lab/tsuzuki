"""会話ごとのタスクを ~/.tsuzuki/session-tasks.json に書き出す（Claude のスキルとフックが読む）。

中身は「会話の ID → task・task_md・ticket・stage・updated」。確定と推定（強）の結び付きだけを入れ、1つの会話が
複数のタスクに当たれば、結び付けの規則の上のもの（tasklinks.RULES の順）を選ぶ。台帳を更新するたびに作り直し、
中身が変わったときだけ、権限 0600 の一時ファイルに書いてから os.replace で置き換える。
"""
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Dict, Optional

from tsuzuki.hook import SESSION_TASKS_FILENAME
from tsuzuki.tasklinks import RULES
from tsuzuki.tasks import TASK_MD

_RANK = {rule: i for i, (rule, _, _) in enumerate(RULES)}


def session_tasks_map(conn: sqlite3.Connection) -> Dict[str, Dict[str, Optional[str]]]:
    found = {}  # type: Dict[str, tuple]
    for sid, rule, name, path, ticket, stage, updated in conn.execute(
            "SELECT ts.session_id, ts.rule, t.name, t.path, t.ticket, t.stage, t.updated FROM task_sessions ts "
            "JOIN tasks t ON t.name = ts.task WHERE ts.confidence IN ('confirmed', 'strong')"):
        key = (_RANK.get(rule, len(_RANK)), name)
        if sid not in found or key < found[sid][0]:
            found[sid] = (key, {"task": name, "task_md": os.path.join(path, TASK_MD), "ticket": ticket,
                                "stage": stage, "updated": updated})
    return {sid: value for sid, (_, value) in found.items()}


def write_session_tasks(conn: sqlite3.Connection, ledger_dir: Path) -> bool:
    """session-tasks.json を書き出す。中身が同じなら書かない。書いたら True。"""
    data = (json.dumps(session_tasks_map(conn), ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")
    path = os.path.join(str(ledger_dir), SESSION_TASKS_FILENAME)
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return False
    except OSError:
        pass
    os.makedirs(str(ledger_dir), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".session-tasks.", suffix=".tmp", dir=str(ledger_dir))  # 権限は 0600
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True
