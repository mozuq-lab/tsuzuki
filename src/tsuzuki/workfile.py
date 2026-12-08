"""タスクのフォルダーの作業用のファイルを、カードと同じ読み方で引き、テキストとして読む。

画面から受け取るのは、タスクの名前とタスクのフォルダーからの相対パスだけ。パスはそのまま開かず、カードと同じ
読み方（tasks.list_task_files。隠しファイル・除外のフォルダー・シンボリックリンクを除く）でフォルダーを読み直し、
その一覧にあるときだけ使う。読むときもリンクをたどらず、普通のファイルでないもの（FIFO など）は開いて待たない。
"""
import codecs
import os
import stat
from typing import NamedTuple, Optional, Sequence

from tsuzuki.tasks import list_task_files

TEXT_LIMIT = 1024 * 1024  # 画面に出す中身の上限（バイト）
REL_PATH_MAX = 1000  # 相対パスの長さの上限（字）
_BOM = b"\xef\xbb\xbf"


class FileText(NamedTuple):
    text: Optional[str]  # None ならテキストでない（NUL を含むか、UTF-8 で読めない）
    cut: bool  # limit で切った
    size: int
    mtime: float


def is_rel_path(rel: str) -> bool:
    """タスクのフォルダーからの相対パスの形か：空でない・長すぎない・NUL を含まない・/ で始まらない、
    / で区切ったどの部分も空でなく . で始まらない（.. と隠しファイルを含めない）。"""
    if not rel or len(rel) > REL_PATH_MAX or "\x00" in rel or rel.startswith("/"):
        return False
    return all(part and not part.startswith(".") for part in rel.split("/"))


def find_task_file(task_dir: str, rel: str, *, exclude_dirs: Sequence[str], max_depth: int,
                   max_files: int) -> Optional[str]:
    """タスクのカードに並ぶファイルのうち、task_dir からの相対パスが rel のものの絶対パス。なければ None。"""
    if not is_rel_path(rel):
        return None
    target = os.path.normpath(os.path.join(task_dir, rel))
    paths, _ = list_task_files(task_dir, exclude_dirs=exclude_dirs, max_depth=max_depth, max_files=max_files)
    return target if target in set(paths) else None


def read_text(path: str, limit: int = TEXT_LIMIT) -> FileText:
    """先頭の limit バイトまで読む。NUL を含まず UTF-8（BOM は外す）で読めればテキスト。limit で切ったときは、
    末尾の欠けた1文字を捨てる。リンク・普通のファイルでないもの・開けないものは OSError。"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("普通のファイルではありません: %s" % path)
        chunks, left = [], limit
        while left > 0:
            chunk = os.read(fd, min(left, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    cut = st.st_size > len(data)
    text = None  # type: Optional[str]
    if b"\x00" not in data:
        if data.startswith(_BOM):
            data = data[len(_BOM):]
        try:
            text = codecs.getincrementaldecoder("utf-8")().decode(data, final=not cut)
        except UnicodeDecodeError:
            text = None
    return FileText(text, cut, st.st_size, st.st_mtime)
