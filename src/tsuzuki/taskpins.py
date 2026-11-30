"""タスクの資料の印（台帳の task_pins）。

印はカードの「印を付けた資料」の束に、付けた順に並ぶ。~/tasks には書かない。タスクのフォルダーの中の資料は
フォルダーからの相対パスで持つ（短い名前を変えてフォルダーが動いても切れない）。外の資料は絶対パスで持つ。
"""
import os
import sqlite3
from typing import List

from tsuzuki.tasks import within


def pin_key(task_dir: str, path: str) -> str:
    """台帳に持つ形：タスクのフォルダーの中なら相対パス、外なら絶対パスのまま。"""
    if path != task_dir and within(path, task_dir):
        return os.path.relpath(path, task_dir)
    return path


def add_pin(conn: sqlite3.Connection, task: str, task_dir: str, path: str, *, now_iso: str) -> None:
    """印を付ける。もう付いていれば、付けた時刻は最初のまま。"""
    with conn:
        conn.execute("INSERT OR IGNORE INTO task_pins(task, path, at) VALUES (?, ?, ?)",
                     (task, pin_key(task_dir, path), now_iso))


def remove_pin(conn: sqlite3.Connection, task: str, task_dir: str, path: str) -> None:
    with conn:
        conn.execute("DELETE FROM task_pins WHERE task = ? AND path = ?", (task, pin_key(task_dir, path)))


def task_pins(conn: sqlite3.Connection, task: str, task_dir: str) -> List[str]:
    """印を付けた資料の絶対パス。付けた順（同じ時刻なら台帳に持つ形の順）。"""
    rows = conn.execute("SELECT path FROM task_pins WHERE task = ? ORDER BY at, path", (task,)).fetchall()
    return [key if os.path.isabs(key) else os.path.join(task_dir, key) for (key,) in rows]
