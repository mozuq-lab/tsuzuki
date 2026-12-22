"""今のタスク：本人が「今のタスク」に選んだタスクの名前（台帳の meta の CURRENT_KEY）。選べるのは1つだけ。

一覧の先頭の束・ボードの札の印・上の帯のボタンに出す。~/tasks には書かない。名前を変えたら付け替え
（taskindex.move_task）、ゴミ箱に入れたら外す（taskindex.forget_task）。作り直し（--full）では消さない
（indexer._KEEP_META。記録から作り直せないため）。
"""
import sqlite3
from typing import Optional

from tsuzuki.store import get_meta, set_meta

CURRENT_KEY = "task_current"


def current_task(conn: sqlite3.Connection) -> Optional[str]:
    """今のタスクの名前。選んでいなければ None。"""
    return get_meta(conn, CURRENT_KEY) or None


def set_current_task(conn: sqlite3.Connection, name: Optional[str]) -> None:
    """今のタスクを name にする（None なら外す）。"""
    with conn:
        if name:
            set_meta(conn, CURRENT_KEY, name)
        else:
            conn.execute("DELETE FROM meta WHERE key = ?", (CURRENT_KEY,))


def rename_current_task(conn: sqlite3.Connection, old: str, new: str) -> None:
    """今のタスクが old なら new にする。書き込みの区切り（with conn）は呼び出し側が持つ。"""
    conn.execute("UPDATE meta SET value = ? WHERE key = ? AND value = ?", (new, CURRENT_KEY, old))


def drop_current_task(conn: sqlite3.Connection, name: str) -> None:
    """今のタスクが name なら外す。書き込みの区切り（with conn）は呼び出し側が持つ。"""
    conn.execute("DELETE FROM meta WHERE key = ? AND value = ?", (CURRENT_KEY, name))
