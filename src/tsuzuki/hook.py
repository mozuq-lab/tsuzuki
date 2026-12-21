"""SessionStart フック。親のセッションを lineage.jsonl に1行足す。--task-context のときは、再開・圧縮・分岐の後に、
この会話のタスクを1行だけ標準出力に出す（Claude の文脈に足される）。

全セッションの開始で走るので、速く・必ず 0 で終わる。標準出力に書くのは、そのタスクの1行だけ。
起動を軽くするため sqlite3 を読み込む module（store・retention・sources.lineage）は import しない。
"""
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

# tsuzuki.sources.lineage.LINEAGE_FIELDS と同じ（そちらは sqlite3 を読むので写して持ち、テストで揃いを確かめる）
LINEAGE_FIELDS = ("ts", "session_id", "parent_id", "parent_pid", "source", "cwd", "entrypoint")
LINEAGE_FILENAME = "lineage.jsonl"
SESSION_TASKS_FILENAME = "session-tasks.json"  # 台帳の更新が書く、会話ごとのタスク（sessiontasks）
STDIN_LIMIT = 1024 * 1024
SESSION_TASKS_LIMIT = 8 * 1024 * 1024  # これより大きい session-tasks.json は読まない
TASK_CONTEXT_SOURCES = ("resume", "compact", "fork")  # この起動の種類のときだけ、タスクの1行を出す
FORK_HEAD_LINES = 20  # 分岐元の ID（forkedFrom）を探す、記録の先頭の行数


def iso_utc(ts: float) -> str:
    """tsuzuki.retention.iso_utc と同じ形（UTC の ISO、ミリ秒と Z 付き）。"""
    d = datetime.fromtimestamp(ts, tz=timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (d.microsecond // 1000)


def ppid_table(runner=subprocess.run) -> Dict[int, int]:
    """ps を1回だけ呼んで {pid: ppid} の表にする。失敗したら空。"""
    try:
        out = runner(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=2).stdout
        table = {}  # type: Dict[int, int]
        for line in out.splitlines():
            parts = line.split()
            if len(parts) != 2:
                continue
            try:
                table[int(parts[0])] = int(parts[1])
            except ValueError:
                continue
        return table
    except Exception:
        return {}


def _session_id_of(sessions_dir: Path, pid: int) -> Optional[str]:
    try:
        data = json.loads((sessions_dir / ("%d.json" % pid)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sid = data.get("sessionId") if isinstance(data, dict) else None
    return sid if isinstance(sid, str) else None


def find_parent_session(start_pid: int, own_session_id: str, *, table: Dict[int, int], sessions_dir: Path,
                        max_depth: int = 12) -> Tuple[Optional[str], Optional[int]]:
    """start_pid から親プロセスをたどり、自分とは別のセッションを持つ最初の claude を探す。"""
    pid = start_pid
    seen = set()
    for _ in range(max_depth):
        if pid <= 1 or pid in seen:
            break
        seen.add(pid)
        found = _session_id_of(sessions_dir, pid)
        if found is not None and found != own_session_id:
            return found, pid
        parent = table.get(pid)
        if parent is None:
            break
        pid = parent
    return None, None


def _forked_from(transcript_path: object) -> Optional[str]:
    """記録の先頭 FORK_HEAD_LINES 行の forkedFrom にある、分岐元の会話の ID。"""
    if not isinstance(transcript_path, str) or not transcript_path:
        return None
    try:
        with open(transcript_path, encoding="utf-8", errors="replace") as f:
            for _ in range(FORK_HEAD_LINES):
                line = f.readline(STDIN_LIMIT)
                if not line:
                    break
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                fk = record.get("forkedFrom") if isinstance(record, dict) else None
                sid = fk.get("sessionId") if isinstance(fk, dict) else None
                if isinstance(sid, str) and sid:
                    return sid
    except OSError:
        return None
    return None


def task_context_line(data: dict, ledger_dir: Path) -> Optional[str]:
    """再開・圧縮・分岐で始まった会話に、そのタスクを知らせる1行。分からなければ None。分岐は、分岐元の会話の
    タスクを使う（分岐した会話はまだ台帳にない）。"""
    if data.get("source") not in TASK_CONTEXT_SOURCES:
        return None
    path = ledger_dir / SESSION_TASKS_FILENAME
    if path.stat().st_size > SESSION_TASKS_LIMIT:
        return None
    tasks = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(tasks, dict):
        return None
    entry = tasks.get(data.get("session_id"))
    if not isinstance(entry, dict) and data.get("source") == "fork":
        entry = tasks.get(_forked_from(data.get("transcript_path")))
    if not isinstance(entry, dict) or not isinstance(entry.get("task_md"), str):
        return None
    parts = []
    for key in ("ticket", "stage"):
        if isinstance(entry.get(key), str) and entry[key].strip():
            parts.append(" ".join(entry[key].split()))
    if isinstance(entry.get("updated"), str) and entry["updated"].strip():
        parts.append("引き継ぎ " + entry["updated"].strip().replace("T", " "))
    shown = " ".join(entry["task_md"].split("\n"))
    # tasks.at_reference と同じ形（空白を含み " を含まないパスは @"…"）
    ref = '@"%s"' % shown if '"' not in shown and any(c.isspace() for c in shown) else "@" + shown
    # @ のパスは空白で終わるので、後ろに空白を置く
    return "Tsuzuki: この会話のタスクは %s %sです。区切りでは task.md を書き直してください。" % (
        ref, "（%s）" % "・".join(parts) if parts else "")


def run_session_start(stdin_text: str, *, claude_dir: Path, ledger_dir: Path, start_pid: int,
                      env: Mapping[str, str], table_fn=ppid_table, now=time.time, task_context: bool = False,
                      out=None) -> int:
    """常に 0 を返す。標準出力（out）には、task_context のときのタスクの1行のほかは何も書かない。"""
    try:
        data = json.loads(stdin_text)
        session_id = data.get("session_id") if isinstance(data, dict) else None
        if not isinstance(session_id, str) or not session_id:
            return 0
        if task_context:
            try:
                line = task_context_line(data, ledger_dir)
                if line is not None and out is not None:
                    out.write(line + "\n")
                    out.flush()
            except Exception:
                pass  # タスクが分からなくても、親の行は残す
        try:
            parent_id, parent_pid = find_parent_session(
                start_pid, session_id, table=table_fn(), sessions_dir=claude_dir / "sessions")
        except Exception:
            parent_id, parent_pid = None, None  # 親が分からなくても、自分の行は残す
        values = {"ts": iso_utc(now()), "session_id": session_id, "parent_id": parent_id,
                  "parent_pid": parent_pid, "source": data.get("source"), "cwd": data.get("cwd"),
                  "entrypoint": env.get("CLAUDE_CODE_ENTRYPOINT")}
        line = json.dumps({k: values[k] for k in LINEAGE_FIELDS}, ensure_ascii=False) + "\n"
        ledger_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(str(ledger_dir / LINEAGE_FILENAME), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except BaseException:
        pass
    return 0
