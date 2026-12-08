"""「窓へ移る」：動いている会話の窓を前に出す。

会話の PID から `ps` の表（1回だけ呼ぶ）で親をたどり、最初に .app の中の実行ファイルに当たったら、そのアプリ
（入れ子のアプリ、たとえば VS Code の Code Helper なら外側の .app）を、その会話の窓のアプリとする。

- Terminal：tty が同じタブを選んで、その窓を前に出す（AppleScript。tty は引数で渡す）
- VS Code とその派生：そのフォルダー（結び付いたタスクのワークスペースの中で動いていればワークスペース）を
  開いて窓を出す。端末の会話で、拡張 Tsuzuki Terminal の新しい版が入っていれば、続けてシェルの PID が合う
  ターミナルを選ばせる（vscode_ext。依頼のファイルに PID だけを書き、URI には乱数の ID だけを載せる）
- ほかのアプリ：アプリを前に出すだけ

外のコマンドはシェルを通さずに実行する。どのコマンドの引数も、ps の出力・台帳・Claude Code の
sessions/<pid>.json・結び付いたタスクの task.md（ワークスペース）から来たもので、画面から受け取ったものではない。
"""
import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from tsuzuki.config import Config
from tsuzuki.resume import STEP_TIMEOUT, ActionOutcome, _execute, _fail, _first_line, _run
from tsuzuki.sources.live import LiveSession
from tsuzuki.tasks import within
from tsuzuki.vscode_ext import VSCodeTerminal

PS_ARGS = ["ps", "-axo", "pid=,ppid=,tty=,comm="]
MAX_DEPTH = 24  # 親をたどる段の上限
NO_APP = "どのアプリで動いているか分かりませんでした（tmux や ssh の中など）"
NO_PS = "プロセスの一覧を読めませんでした: %s"
NOT_LIVE = "この会話は、もう動いていません"
NO_FOLDER = "作業ディレクトリが見つかりません: %s"
TERMINAL_DONE = "Terminal の窓を前に出しました"
TERMINAL_MISSING = "Terminal を前に出しましたが、この会話のタブは見つかりませんでした"
EDITOR_DONE = "%s の窓を前に出しました"
APP_DONE = "%s を前に出しました（窓までは選べません）"
_TTY = re.compile(r"ttys[0-9]{1,4}")
# tty（item 1 of argv）が同じタブを選び、その窓を一番前にする。見つからなくても Terminal は前に出す
TERMINAL_SCRIPT = (
    "on run argv",
    'set wanted to "/dev/" & item 1 of argv',
    'tell application "Terminal"',
    "repeat with w in windows",
    "repeat with t in tabs of w",
    "if tty of t is wanted then",
    "set selected tab of w to t",
    "set index of w to 1",
    "activate",
    'return "found"',
    "end if",
    "end repeat",
    "end repeat",
    "activate",
    "end tell",
    'return "missing"',
    "end run",
)


@dataclass
class Host:
    """会話の窓のアプリ。app はアプリ（.app）のパス、shell_pid はアプリのすぐ下のプロセス（VS Code の統合
    ターミナルならシェル）、tty は会話の端末（ttys000 の形。なければ None）。"""
    app: Optional[str]
    shell_pid: Optional[int]
    tty: Optional[str]


Table = Dict[int, Tuple[int, str, str]]  # PID → (親の PID, tty, 実行ファイル)


def process_table(runner: Callable[..., object] = _run) -> Table:
    """ps を1回だけ呼んで表にする。読めない行は飛ばす。呼べなければ OSError か SubprocessError。"""
    proc = runner(PS_ARGS, check=False, capture_output=True, timeout=STEP_TIMEOUT)
    out = getattr(proc, "stdout", b"")
    text = out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out or "")
    table = {}  # type: Table
    for line in text.splitlines():
        parts = line.split(None, 3)
        if len(parts) != 4:
            continue
        try:
            table[int(parts[0])] = (int(parts[1]), parts[2], parts[3].strip())
        except ValueError:
            continue
    return table


def app_bundle(command: str) -> Optional[str]:
    """実行ファイルのパスが入っている、一番外側のアプリ（.app）のパス。アプリの中でなければ None。"""
    if not command.startswith("/"):
        return None
    i = command.find(".app/")
    return command[:i + 4] if i > 0 else None


def find_host(pid: int, table: Table) -> Host:
    entry = table.get(pid)
    if entry is None:
        return Host(None, None, None)
    tty = entry[1] if _TTY.fullmatch(entry[1]) else None
    previous = None  # type: Optional[int]
    current = pid
    for _ in range(MAX_DEPTH):
        row = table.get(current)
        if row is None:
            break
        bundle = app_bundle(row[2])
        if bundle is not None:
            return Host(bundle, previous, tty)
        if row[0] == current or row[0] <= 0:
            break
        previous, current = current, row[0]
    return Host(None, None, tty)


def app_name(bundle: str) -> str:
    name = os.path.basename(bundle.rstrip("/"))
    return name[:-4] if name.endswith(".app") else name


def is_terminal(bundle: str) -> bool:
    return os.path.basename(bundle.rstrip("/")) == "Terminal.app"


def is_editor(bundle: str) -> bool:
    """VS Code とその派生（アプリの中に product.json がある）。"""
    return os.path.isfile(os.path.join(bundle, "Contents", "Resources", "app", "product.json"))


def terminal_steps(tty: str) -> List[List[str]]:
    if not _TTY.fullmatch(tty):
        raise ValueError("tty の形ではありません: %r" % (tty,))
    args = ["osascript"]
    for line in TERMINAL_SCRIPT:
        args += ["-e", line]
    return [args + [tty]]


def editor_target(s: LiveSession, workspace: Optional[str], *, isfile: Callable[[str], bool] = os.path.isfile) -> str:
    """VS Code で開いて窓を出す物。結び付いたタスクのワークスペースがあり、会話がそのワークスペースのファイルの
    あるフォルダーの中で動いていればワークスペース、ほかは会話の作業ディレクトリ。"""
    if not os.path.isabs(s.cwd):  # 「-」で始まる値などを open の引数にしない
        return ""
    if workspace and os.path.isabs(workspace) and workspace.endswith(".code-workspace") and isfile(workspace) \
            and within(s.cwd, os.path.dirname(workspace)):
        return workspace
    return s.cwd


def focus_window(s: LiveSession, host: Host, *, cfg: Config, terminal: Optional[VSCodeTerminal],
                 workspace: Optional[str] = None, runner: Callable[..., object] = _run,
                 sleep: Callable[[float], None] = time.sleep, exists: Callable[[str], bool] = os.path.exists,
                 editor: Callable[[str], bool] = is_editor) -> ActionOutcome:
    if host.app is None:
        return ActionOutcome(False, False, NO_APP)
    if is_terminal(host.app):
        if not host.tty:
            return _execute([["open", "-a", host.app]], TERMINAL_DONE, runner=runner)
        return _select_terminal_tab(host.tty, runner)
    name = app_name(host.app)
    if not editor(host.app):
        return _execute([["open", "-a", host.app]], APP_DONE % name, runner=runner)
    target = editor_target(s, workspace)
    if not target or not exists(target):
        return ActionOutcome(False, False, NO_FOLDER % (target or s.cwd))
    steps = [["open", "-a", host.app, target]]
    request = None  # type: Optional[str]
    if s.entrypoint == "cli" and host.shell_pid and terminal is not None and terminal.can_focus(host.app):
        try:
            request = terminal.write_focus([host.shell_pid])
        except (OSError, ValueError):
            request = None  # ターミナルは選べないが、窓は出す
        if request is not None:
            steps.append(["open", terminal.focus_uri(request)])
    out = _execute(steps, EDITOR_DONE % name, runner=runner, sleep=sleep, delay_ms=cfg.vscode_uri_delay_ms)
    if not out.ok and request is not None and terminal is not None:
        terminal.discard(request)
    return out


def _select_terminal_tab(tty: str, runner: Callable[..., object]) -> ActionOutcome:
    """Terminal のタブを選ぶ。スクリプトが found を返したときだけ成功にする（missing なら、Terminal は前に出して
    いるが、タブは選べていない。返事待ちを見たことにしないため、失敗として返す）。"""
    try:
        proc = runner(terminal_steps(tty)[0], check=False, capture_output=True, timeout=STEP_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        return _fail(e)
    code = getattr(proc, "returncode", 1)
    if code != 0:
        reason = _first_line(getattr(proc, "stderr", None))
        return _fail(RuntimeError("%s（終了コード %s）" % (reason, code) if reason else "終了コード %s" % code))
    if _first_line(getattr(proc, "stdout", None)) != "found":
        return ActionOutcome(False, False, TERMINAL_MISSING)
    return ActionOutcome(True, False, TERMINAL_DONE)


def focus(s: Optional[LiveSession], *, cfg: Config, terminal: Optional[VSCodeTerminal],
          workspace: Optional[str] = None, runner: Callable[..., object] = _run,
          sleep: Callable[[float], None] = time.sleep) -> ActionOutcome:
    """動いている会話 s の窓を前に出す。"""
    if s is None:
        return ActionOutcome(False, False, NOT_LIVE)
    try:
        table = process_table(runner)
    except (OSError, subprocess.SubprocessError) as e:
        return ActionOutcome(False, False, NO_PS % (str(e) or e.__class__.__name__))
    if s.pid not in table:
        return ActionOutcome(False, False, NOT_LIVE)
    return focus_window(s, find_host(s.pid, table), cfg=cfg, terminal=terminal, workspace=workspace,
                        runner=runner, sleep=sleep)
