"""task.md の「## サブタスク」の節：チェックリストを読み、1行だけを書き換えた・消した全文と、1行を足した全文を作る。

ファイルは読み書きしない（読むのは taskviews、書くのは taskwrite）。tsuzuki パッケージのほかのモジュールは、
見出しとコードの囲みの決まりを合わせるために tasks だけを import する。

書き方（決まりの README の「サブタスクの書き方」と同じ）：

- 1段目の箇条書きの1行が、サブタスク1つ。`- [ ]` は未着手、`- [/]` は進行中、`- [x]` は済み、`- [-]` はやめた。
  箱のない箇条書きも未着手として読む（書き換えるときに箱を足す）
- 字下げした続きの行は、そのサブタスクの補足。字下げしたチェックリストは、小さな手順として数える
- 字下げのない箇条書きでない文と、コードの囲みの中は、どのサブタスクにも入れない
"""
import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from tsuzuki.tasks import _FENCE, _H1, _H2

SECTION = "サブタスク"
STATES: Tuple[str, ...] = ("todo", "doing", "done", "dropped")
STATE_LABELS = {"todo": "未着手", "doing": "進行中", "done": "済み", "dropped": "やめた"}
MARKS = {"todo": " ", "doing": "/", "done": "x", "dropped": "-"}  # 書くときの箱の中の文字
MAX_TEXT = 300  # 画面から足すサブタスクの字数の上限

_MARK_STATES = {" ": "todo", "/": "doing", "x": "done", "X": "done", "-": "dropped"}  # ほかの文字は未着手と読む
_BOM = "\ufeff"
# 箇条書きの1行：字下げ・印（- * + か 1. 1)）・空白・（[ ] の箱。中は1文字）・文
_ITEM = re.compile(r"^(?P<indent>[ \t]*)(?P<bullet>[-*+]|[0-9]{1,9}[.)])(?P<gap>[ \t]+)"
                   r"(?:\[(?P<mark>[^\]])\](?=[ \t]|$)[ \t]*)?(?P<text>.*?)[ \t]*$")


class SubtaskMismatch(ValueError):
    """書き換えるサブタスクが見つからないか、その文が画面に出したときと違う。"""


class SubtaskHasNotes(ValueError):
    """消すサブタスクに、続きの行（補足）がある。"""


class BadSubtaskText(ValueError):
    """書くと、1つのサブタスクとして読めなくなる文。"""


@dataclass
class Subtask:
    index: int  # 節の中の何番目か（0 から）
    line: int  # 全文（BOM を除く）の何行目か（0 から。splitlines の行）
    state: str  # STATES のどれか
    text: str  # 箱の後の文（前後の空白を除く）
    boxed: bool  # [ ] の箱で書かれているか
    notes: List[Tuple[Optional[str], str]] = field(default_factory=list)  # 補足の行：(手順の状態か None, 文)

    @property
    def steps(self) -> Tuple[int, int]:
        """補足のチェックリスト（小さな手順）の（済み、やめたを除く全部）。"""
        states = [s for s, _ in self.notes if s is not None and s != "dropped"]
        return sum(1 for s in states if s == "done"), len(states)


def parse_subtasks(text: str) -> List[Subtask]:
    """全文の「## サブタスク」の節のサブタスク（書いた順）。節がなければ空。"""
    return _parse(_split(text)[1])


def progress(subtasks: Sequence[Subtask]) -> Tuple[int, int]:
    """（済みの数、やめたを除く全部の数）。"""
    counted = [s for s in subtasks if s.state != "dropped"]
    return sum(1 for s in counted if s.state == "done"), len(counted)


def set_state(text: str, index: int, state: str, expect: str) -> str:
    """index 番目のサブタスクの箱を state にした全文。箱がなければ足す。ほかの行と行末はそのまま。
    そのサブタスクがないか、文が expect と違えば SubtaskMismatch。"""
    if state not in STATES:
        raise ValueError("サブタスクの状態が正しくありません: %s" % state)
    bom, lines = _split(text)
    sub = _find(_parse(lines), index, expect)
    raw = lines[sub.line]
    body = _bare(raw)
    m = _ITEM.match(body)
    if m is None:  # _parse が読めた行なので起きない
        raise SubtaskMismatch()
    head = m.group("indent") + m.group("bullet") + m.group("gap")
    rest = body[len(head):]
    box = "[%s]" % MARKS[state]
    lines[sub.line] = head + (box + rest[3:] if sub.boxed else box + " " + rest) + raw[len(body):]
    return bom + "".join(lines)


def set_text(text: str, index: int, title: str, expect: str) -> str:
    """index 番目のサブタスクの文を title にした全文。箱・字下げ・行末の空白と、ほかの行はそのまま。そのサブタスクが
    ないか、文が expect と違えば SubtaskMismatch。書くと読み方が変わる文（箱のない行を [x] で始めるなど）なら
    BadSubtaskText。"""
    bom, lines = _split(text)
    before = _parse(lines)
    sub = _find(before, index, expect)
    raw = lines[sub.line]
    m = _ITEM.match(_bare(raw))
    if m is None:  # _parse が読めた行なので起きない
        raise SubtaskMismatch()
    lines[sub.line] = raw[:m.start("text")] + title + raw[m.end("text"):]
    after = _parse(lines)
    if len(after) != len(before) or (after[index].text, after[index].state, after[index].boxed) != (
            title, sub.state, sub.boxed):
        raise BadSubtaskText()
    return bom + "".join(lines)


def remove_subtask(text: str, index: int, expect: str) -> str:
    """index 番目のサブタスクの行を消した全文（ほかの行はそのまま）。そのサブタスクがないか、文が expect と違えば
    SubtaskMismatch。続きの行（字下げした行か、すぐ下の行）があれば、それだけが残って前のサブタスクの物になるので
    SubtaskHasNotes。"""
    bom, lines = _split(text)
    found = _parse(lines)
    sub = _find(found, index, expect)
    bounds = _section(lines)
    end = found[index + 1].line if index + 1 < len(found) else bounds[1] if bounds else len(lines)
    rest = [_bare(line) for line in lines[sub.line + 1:end]]
    if (rest and rest[0].strip()) or any(line.strip() and line[0] in " \t" for line in rest):
        raise SubtaskHasNotes()
    del lines[sub.line]
    return bom + "".join(lines)


def _find(found: Sequence[Subtask], index: int, expect: str) -> Subtask:
    if not 0 <= index < len(found) or found[index].text != expect:
        raise SubtaskMismatch()
    return found[index]


def add_subtask(text: str, title: str) -> str:
    """節の最後の行の次に「- [ ] title」を足した全文。節がなければ「## 目的」の節の次（なければ「## 現在地」の前、
    それもなければ最初の ## の見出しの前、見出しがなければ終わり）に節を作る。改行は全文の最初の行に合わせる。"""
    bom, lines = _split(text)
    nl = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    item = "- [ ] %s%s" % (title, nl)
    bounds = _section(lines)
    if bounds is not None:
        head, end = bounds
        last = max([head] + [i for i in range(head + 1, end) if lines[i].strip()])
        if not _ended(lines[last]):
            lines[last] += nl
        block = [item] + ([nl] if last + 1 == end < len(lines) else [])  # 次の見出しとの間を1行空ける
        lines[last + 1:last + 1] = block
        return bom + "".join(lines)
    at = _new_section_at(lines)
    block = ["## %s%s" % (SECTION, nl), item]
    if at < len(lines):
        if at > 0 and _bare(lines[at - 1]).strip():
            block.insert(0, nl)
        lines[at:at] = block + [nl]
    else:
        if lines and not _ended(lines[-1]):
            lines[-1] += nl
        if lines and lines[-1].strip():
            block.insert(0, nl)
        lines += block
    return bom + "".join(lines)


def _split(text: str) -> Tuple[str, List[str]]:
    """(BOM, 行末を残した行)。行の切り方は parse_task_md と同じ（splitlines）。"""
    bom = _BOM if text.startswith(_BOM) else ""
    return bom, text[len(bom):].splitlines(True)


def _bare(line: str) -> str:
    """行末を除いた行。"""
    return line.splitlines()[0] if line else ""


def _ended(line: str) -> bool:
    return _bare(line) != line


def _body_start(lines: Sequence[str]) -> int:
    """本文の最初の行。見出し情報（先頭の --- で囲んだ所）が閉じていなければ、全体を本文とする（parse_task_md と同じ）。"""
    if not lines or lines[0].strip() != "---":
        return 0
    close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    return 0 if close is None else close + 1


def _headings(lines: Sequence[str]) -> List[Tuple[int, Optional[str]]]:
    """コードの囲みの外の # と ## の見出しの行：(行の番号, ## の名前か、# なら None)。"""
    out: List[Tuple[int, Optional[str]]] = []
    fence: Optional[str] = None
    for i in range(_body_start(lines), len(lines)):
        line = _bare(lines[i])
        if fence is not None:
            s = line.strip()
            if len(s) >= len(fence) and s == fence[0] * len(s):
                fence = None
            continue
        opened = _FENCE.match(line)
        if opened:
            fence = opened.group(1)
            continue
        m2, m1 = _H2.match(line), _H1.match(line)
        if m1 or m2:
            out.append((i, m2.group(1) if m2 else None))
    return out


def _section(lines: Sequence[str]) -> Optional[Tuple[int, int]]:
    """最初の「## サブタスク」の見出しの行と、節の終わり（次の見出しの行。なければ行の数）。"""
    headings = _headings(lines)
    for k, (i, name) in enumerate(headings):
        if name == SECTION:
            return i, headings[k + 1][0] if k + 1 < len(headings) else len(lines)
    return None


def _new_section_at(lines: Sequence[str]) -> int:
    """節を作る所（その行の前に入れる）。"""
    headings = _headings(lines)
    names = [name for _, name in headings]
    if "目的" in names:
        k = names.index("目的")
        return headings[k + 1][0] if k + 1 < len(headings) else len(lines)
    if "現在地" in names:
        return headings[names.index("現在地")][0]
    return next((i for i, name in headings if name is not None), len(lines))


def _width(indent: str) -> int:
    return len(indent.expandtabs(4))


def _parse(lines: List[str]) -> List[Subtask]:
    bounds = _section(lines)
    if bounds is None:
        return []
    head, end = bounds
    out: List[Subtask] = []
    base: Optional[int] = None  # 1段目の字下げの幅（節の最初の箇条書きの幅）
    current: Optional[Subtask] = None
    fence: Optional[str] = None
    for i in range(head + 1, end):
        line = _bare(lines[i])
        if fence is not None:
            s = line.strip()
            if len(s) >= len(fence) and s == fence[0] * len(s):
                fence = None
            continue
        if _FENCE.match(line):
            fence = _FENCE.match(line).group(1)
            continue
        if not line.strip():
            continue
        m = _ITEM.match(line)
        width = _width(line[:len(line) - len(line.lstrip(" \t"))])
        if m and (base is None or width <= base + 1):
            base = width if base is None else base
            words = m.group("text").strip()
            mark = m.group("mark")
            if not words:
                current = None
                continue
            current = Subtask(index=len(out), line=i, state=_MARK_STATES.get(mark, "todo") if mark else "todo",
                              text=words, boxed=mark is not None)
            out.append(current)
        elif current is not None and base is not None and width > base:
            if m:
                mark = m.group("mark")
                step = (_MARK_STATES.get(mark, "todo") if mark else None)
                if m.group("text").strip():
                    current.notes.append((step, m.group("text").strip()))
            else:
                current.notes.append((None, line.strip()))
        else:
            current = None
    return out


# 資料とのつながり：サブタスクの行に書かれた資料（taskviews が、カードに並ぶファイルと突き合わせる）

_LINK = re.compile(r"\[[^\]\n]*\]\(\s*<?([^)\s>]+)>?\s*\)")  # [名前](パス)
_AT = re.compile(r'@"([^"\n]+)"|@([^\s"]+)')  # @"パス" と @パス（tasks.at_reference の形）
_PATH_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-/~")


def references(text: str) -> List[Tuple[int, str]]:
    """文の中の、リンクの行き先と @ のパス（書かれた位置, パス）。http・https・mailto のリンクは除く。"""
    found: List[Tuple[int, str]] = []
    for m in _LINK.finditer(text):
        target = m.group(1)
        if not target.lower().startswith(("http://", "https://", "mailto:", "#")):
            found.append((m.start(), target))
    for m in _AT.finditer(text):
        found.append((m.start(), m.group(1) or m.group(2)))
    return sorted(found)


def mention_at(text: str, name: str) -> int:
    """文の中で name がファイルの名前として書かれた最初の位置（なければ -1）。前後がパスの文字（英数字・. _ - / ~）
    でない所だけを数える（plan.md は design-plan.md・docs/plan.md・plan.md.bak の中では数えない。日本語の語に
    続けて書いた「plan.mdを読む」は数える）。"""
    start = 0
    while True:
        i = text.find(name, start)
        if i < 0:
            return -1
        before = text[i - 1] if i > 0 else ""
        tail = text[i + len(name):i + len(name) + 2]
        after_ok = not tail or (tail[0] not in _PATH_CHARS or (tail[0] == "." and (len(tail) < 2 or
                                                                                   tail[1] not in _PATH_CHARS)))
        if before not in _PATH_CHARS and after_ok:
            return i
        start = i + 1
