"""task.md の版：変わるたびに全文を台帳（task_md_versions）に残し、前の版との違いを見出しごとに出す。

残すのは1タスクにつき新しい VERSIONS_KEPT 版まで。名前を変えたら版も移し（taskindex.move_task）、ゴミ箱に入れたら
消す（taskindex.forget_task）。作り直し（--full）では消さない（記録から作り直せないため）。
"""
import difflib
import re
import sqlite3
from dataclasses import dataclass
from typing import List, Optional, Tuple

VERSIONS_KEPT = 20
VERSION_MAX_CHARS = 512 * 1024  # これより長い task.md は版に残さない（台帳を膨らませない）
LONG_SECTION_CHARS = 1000  # 「決めたこと」「現在地」がこの字数を超えたら、カードに「長い」と出す
LONG_SECTIONS = ("現在地", "決めたこと")
FRONT = "見出し情報"  # 先頭の --- で囲んだ所
TOP = "（最初の見出しの前）"

_HEADING = re.compile(r"^(#{1,2})\s+(.+?)\s*$")
_FENCE = re.compile(r"^[ \t]*(`{3,}(?=[^`]*$)|~{3,})")


@dataclass
class VersionItem:
    id: int
    saved_at: str  # 台帳に入れた時刻（UTC の ISO）
    md_mtime: float  # その版の task.md の更新時刻
    chars: int


@dataclass
class SectionDiff:
    heading: str
    added: List[str]
    removed: List[str]


def save_version(conn: sqlite3.Connection, task: str, text: str, *, md_mtime: float, now_iso: str) -> bool:
    """最新の版と中身が違えば、新しい版として足し、古い版を VERSIONS_KEPT まで減らす。足したら True。
    VERSION_MAX_CHARS より長い中身は残さない。"""
    if len(text) > VERSION_MAX_CHARS:
        return False
    latest = conn.execute("SELECT text FROM task_md_versions WHERE task = ? ORDER BY id DESC LIMIT 1",
                          (task,)).fetchone()
    if latest is not None and latest[0] == text:
        return False
    with conn:
        conn.execute("INSERT INTO task_md_versions(task, saved_at, md_mtime, text) VALUES (?, ?, ?, ?)",
                     (task, now_iso, md_mtime, text))
        conn.execute("DELETE FROM task_md_versions WHERE task = ? AND id NOT IN "
                     "(SELECT id FROM task_md_versions WHERE task = ? ORDER BY id DESC LIMIT ?)",
                     (task, task, VERSIONS_KEPT))
    return True


def list_versions(conn: sqlite3.Connection, task: str) -> List[VersionItem]:
    """新しい順。"""
    return [VersionItem(r[0], r[1], r[2], r[3]) for r in conn.execute(
        "SELECT id, saved_at, md_mtime, length(text) FROM task_md_versions WHERE task = ? ORDER BY id DESC", (task,))]


def version_diff(conn: sqlite3.Connection, task: str, version_id: Optional[int] = None
                 ) -> Optional[Tuple[VersionItem, Optional[VersionItem], List[SectionDiff]]]:
    """version_id の版（None なら最新）と、その1つ前の版との違い。そのタスクの版でなければ None。
    前の版がなければ、(版, None, [])。"""
    sql = "SELECT id, saved_at, md_mtime, text FROM task_md_versions WHERE task = ?"
    params = [task]  # type: List[object]
    if version_id is not None:
        sql, params = sql + " AND id = ?", params + [version_id]
    row = conn.execute(sql + " ORDER BY id DESC LIMIT 1", params).fetchone()
    if row is None:
        return None
    this = VersionItem(row[0], row[1], row[2], len(row[3]))
    prev = conn.execute("SELECT id, saved_at, md_mtime, text FROM task_md_versions WHERE task = ? AND id < ? "
                        "ORDER BY id DESC LIMIT 1", (task, row[0])).fetchone()
    if prev is None:
        return this, None, []
    return this, VersionItem(prev[0], prev[1], prev[2], len(prev[3])), section_diff(prev[3], row[3])


def split_sections(text: str) -> List[Tuple[str, List[str]]]:
    """（見出し, 行）の並び。見出しは # と ## の行（コードの囲みの中は除く）で、見出しの行そのものは入れない。
    先頭の --- で囲んだ所は FRONT、最初の見出しの前は TOP。"""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    out = []  # type: List[Tuple[str, List[str]]]
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is not None:
            out.append((FRONT, lines[1:end]))
            lines = lines[end + 1:]
    current, buf, fence = TOP, [], None  # type: str, List[str], Optional[str]
    for line in lines:
        if fence is not None:
            s = line.strip()
            if len(s) >= len(fence) and s == fence[0] * len(s):
                fence = None
            buf.append(line)
            continue
        opened = _FENCE.match(line)
        if opened:
            fence = opened.group(1)
        m = _HEADING.match(line)
        if m and not opened:
            out.append((current, buf))
            current, buf = "%s %s" % (m.group(1), m.group(2)), []
            continue
        buf.append(line)
    out.append((current, buf))
    return [(h, ls) for h, ls in out if h != TOP or any(x.strip() for x in ls)]


def section_diff(old: str, new: str) -> List[SectionDiff]:
    """見出しごとの、足した行と消した行（空の行は数えない）。並びは新しい版の見出しの順、消えた見出しはその後。"""
    before, after = split_sections(old), split_sections(new)
    old_map = {}  # type: dict
    for h, ls in before:
        old_map.setdefault(h, []).extend(ls)
    new_map = {}  # type: dict
    for h, ls in after:
        new_map.setdefault(h, []).extend(ls)
    order = [h for h, _ in after]
    order += [h for h, _ in before if h not in new_map]
    out, seen = [], set()
    for h in order:
        if h in seen:
            continue
        seen.add(h)
        a, b = old_map.get(h, []), new_map.get(h, [])
        added, removed = [], []  # type: List[str], List[str]
        # 行ごとに比べるだけ（ndiff は行の中の違いまで探すので、長い欄で遅い）
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag in ("delete", "replace"):
                removed += [line for line in a[i1:i2] if line.strip()]
            if tag in ("insert", "replace"):
                added += [line for line in b[j1:j2] if line.strip()]
        if added or removed:
            out.append(SectionDiff(h, added, removed))
    return out


def long_sections(sections: dict) -> List[Tuple[str, int]]:
    """「現在地」「決めたこと」のうち、LONG_SECTION_CHARS 字を超えるものと、その字数。"""
    out = []
    for name in LONG_SECTIONS:
        n = len((sections.get(name) or "").strip())
        if n > LONG_SECTION_CHARS:
            out.append((name, n))
    return out
