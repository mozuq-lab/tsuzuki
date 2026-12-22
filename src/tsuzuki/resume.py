"""セッションの再開。ID は UUID の形のものだけを使い、パスはシェルの規則で引用する。"""
import os
import re
import shlex
import sqlite3
import subprocess
import time
import urllib.parse
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from tsuzuki.config import Config
from tsuzuki.sources.live import LiveSession
from tsuzuki.taskrename import current_path, former_folders
from tsuzuki.taskstart import start_dir
from tsuzuki.tasks import TASK_MD, at_reference, within
from tsuzuki.vscode_ext import NOT_INSTALLED, VSCodeTerminal

VSCODE_URI = "vscode://anthropic.claude-code/open?session={session_id}"
VSCODE_PROMPT_URI = "vscode://anthropic.claude-code/open?prompt={prompt}"
NO_WORKSPACE = "ワークスペースが見つかりません: %s"
PANEL_MOVED = ("名前を変える前のフォルダーで始めた会話は、VS Code のパネルでは再開できません。"
               "Terminal か VS Code のターミナルで開いてください")
STEP_TIMEOUT = 10  # 外のコマンド1つあたりの待ち秒数
REASON_CHARS = 200  # 失敗の理由として出す、外のコマンドの stderr の1行の長さの上限

_SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TASK_MD_MARK = re.compile(r"@?\{task_md\}")  # 新しい会話の依頼の雛形の、task.md の入る所
_DOC_MARK = re.compile(r"@?\{doc\}")  # 資料から始める会話の依頼の雛形の、資料の入る所
MODELS = ("sonnet", "opus", "haiku")  # 新しい会話で選べるモデル（claude --model に渡す名前）
NO_MODEL_IN_PANEL = "（VS Code のパネルでは、モデルを選べません）"


def is_session_id(s: str) -> bool:
    """小文字の16進の 8-4-4-4-12 の形か。"""
    return isinstance(s, str) and _SESSION_ID.fullmatch(s) is not None


def claude_resume(session_id: str) -> str:
    """セッションを再開する claude のコマンド（フォルダーの移動を含まない）。ID の形でなければ ValueError
    （実行される文字列に、台帳の外から来た文字を混ぜないため）。"""
    if not is_session_id(session_id):
        raise ValueError("セッションの ID の形ではありません: %r" % (session_id,))
    return "claude --resume " + session_id


def resume_command(cwd: str, session_id: str) -> str:
    """そのフォルダーでセッションを再開するコマンド。ID の形でなければ ValueError。"""
    return "cd " + shlex.quote(cwd) + " && " + claude_resume(session_id)


def resume_cwd(conn: sqlite3.Connection, cwd: str, *, isdir=os.path.isdir) -> str:
    """再開するフォルダー。台帳の cwd は始めたときのままなので、そこがなく、名前を変えたタスクの前の
    フォルダーの中なら、今のパスに読み替える（今のパスがあるときだけ）。それ以外は cwd のまま返す。"""
    if not cwd or isdir(cwd):
        return cwd
    moved = current_path(cwd, former_folders(conn))
    return moved if moved and isdir(moved) else cwd


def _run(*args, **kwargs):
    """subprocess.run の呼び出しを実行時に引く（テストで差し替えられるように既定の runner にする）。"""
    return subprocess.run(*args, **kwargs)


def applescript_quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def vscode_steps(cwd: str, session_id: str, app: str) -> List[List[str]]:
    """先にそのフォルダーの窓を前に出し、そのあとで URI を開く（順番が逆だと別の窓で新しい会話が始まる）。"""
    if not is_session_id(session_id):
        raise ValueError("セッションの ID の形ではありません: %r" % (session_id,))
    return [["open", "-a", app, cwd], ["open", VSCODE_URI.format(session_id=session_id)]]


def terminal_steps(cwd: str, session_id: str) -> List[List[str]]:
    return [["osascript",
             "-e", 'tell application "Terminal" to do script ' + applescript_quote(resume_command(cwd, session_id)),
             "-e", 'tell application "Terminal" to activate']]


@dataclass
class ActionOutcome:
    ok: bool
    needs_confirm: bool
    message: str
    command: Optional[str] = None  # copy のとき、貼り付けて実行するコマンド


def run_steps(steps: List[List[str]], *, runner=_run, sleep=time.sleep, delay_ms: int = 0) -> None:
    """手順を順に実行し、手順の間に delay_ms 待つ。失敗は OSError・TimeoutExpired・RuntimeError で伝える
    （RuntimeError の文は、コマンドの stderr の最初の行と終了コード）。"""
    for i, step in enumerate(steps):
        if i > 0 and delay_ms > 0:
            sleep(delay_ms / 1000)
        proc = runner(step, check=False, capture_output=True, timeout=STEP_TIMEOUT)
        if proc.returncode != 0:
            code = "終了コード %s" % proc.returncode
            reason = _first_line(getattr(proc, "stderr", None))
            raise RuntimeError("%s（%s）" % (reason, code) if reason else code)


def _first_line(output: object) -> str:
    """外のコマンドの出力の、空でない最初の行（「Unable to find application named …」など）。長ければ切る。"""
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    if not isinstance(output, str):
        return ""
    for line in output.splitlines():
        if line.strip():
            return line.strip()[:REASON_CHARS]
    return ""


def _fail(e: BaseException) -> ActionOutcome:
    if isinstance(e, subprocess.TimeoutExpired):
        reason = "時間切れ"
    else:
        reason = str(e) or e.__class__.__name__
    return ActionOutcome(False, False, "開けませんでした: " + reason)


def _execute(steps: List[List[str]], ok_message: str, *, runner, sleep=time.sleep, delay_ms: int = 0) -> ActionOutcome:
    try:
        run_steps(steps, runner=runner, sleep=sleep, delay_ms=delay_ms)
    except (OSError, subprocess.SubprocessError, RuntimeError) as e:
        return _fail(e)
    return ActionOutcome(True, False, ok_message)


def _in_vscode_terminal(terminal: Optional[VSCodeTerminal], cwd: str, command: str, ok_message: str, *, cfg: Config,
                        runner, sleep, window: Optional[str] = None) -> ActionOutcome:
    """依頼を書いてから、そのフォルダー（window があればそのワークスペース）の窓を出して拡張の URI を開く
    （vscode_ext の説明）。依頼の作業ディレクトリは cwd。"""
    if terminal is None:
        return ActionOutcome(False, False, "VS Code のターミナルでは開けません")
    if not terminal.installed():
        return ActionOutcome(False, False, NOT_INSTALLED % terminal.app)
    try:
        request_id = terminal.write(cwd, command)
    except (OSError, ValueError) as e:
        return ActionOutcome(False, False, "開けませんでした: 依頼を書けません（%s）" % e)
    out = _execute(terminal.steps(window or cwd, request_id), ok_message, runner=runner, sleep=sleep,
                   delay_ms=cfg.vscode_uri_delay_ms)
    if not out.ok:
        terminal.discard(request_id)
    return out


def _missing_workspace(workspace: Optional[str]) -> Optional[ActionOutcome]:
    """ワークスペースが絶対パスの .code-workspace の普通のファイルでなければ、何も開かずに断る答え
    （task.md に手で書かれた値が open の引数に届かないようにする）。"""
    if workspace is not None and not (os.path.isabs(workspace) and workspace.endswith(".code-workspace")
                                      and os.path.isfile(workspace)):
        return ActionOutcome(False, False, NO_WORKSPACE % workspace)
    return None


def workspace_window(cwd: str, workspace: Optional[str], *, isfile=os.path.isfile) -> Optional[str]:
    """会話の窓にする、結び付いたタスクのワークスペース。絶対パスの .code-workspace の普通のファイルで、cwd がその
    ファイルのあるフォルダーの中にあるときだけそれを返し、ほかは None（会話のフォルダーの窓にする）。"""
    if workspace and os.path.isabs(workspace) and workspace.endswith(".code-workspace") and isfile(workspace) \
            and within(cwd, os.path.dirname(workspace)):
        return workspace
    return None


def resume(conn: sqlite3.Connection, session_id: str, how: str, *, cfg: Config, live: Dict[str, LiveSession],
           confirm: bool, runner=_run, sleep=time.sleep, isdir=os.path.isdir,
           terminal: Optional[VSCodeTerminal] = None, workspace: Optional[str] = None) -> ActionOutcome:
    """how は vscode・vscode-terminal・terminal。vscode-terminal は terminal（依頼の書き先）が要る。
    workspace（会話が結び付いたタスクのワークスペース）は vscode-terminal だけが使い、会話がそのファイルのある
    フォルダーの中にあれば、その窓で開く（claude --resume は会話のフォルダーで実行する）。vscode のパネルは、
    窓の最初のフォルダーの記録しか探さないので、使わない。"""
    if how not in ("vscode", "vscode-terminal", "terminal"):
        return ActionOutcome(False, False, "再開の方法が正しくありません")
    row = conn.execute("SELECT cwd, transcript_exists FROM sessions WHERE id = ?", (session_id,)).fetchone() \
        if is_session_id(session_id) else None
    if row is None:
        return ActionOutcome(False, False, "台帳にないセッションです")
    cwd = row[0] or ""
    if not row[1]:
        return ActionOutcome(False, False, "記録は削除済みのため再開できません")
    target = resume_cwd(conn, cwd, isdir=isdir)
    if not target or not isdir(target):
        return ActionOutcome(False, False, "作業ディレクトリが見つかりません: %s" % cwd)
    if target != cwd:  # 名前を変えたフォルダーで始めた会話
        if how == "vscode":
            # パネルは窓のフォルダーの中しか探さず、なければ黙って新しい会話を始めてしまう
            return ActionOutcome(False, False, PANEL_MOVED)
        cwd = target
    if session_id in live and not confirm:
        return ActionOutcome(False, True, "このセッションは今開いています。続けますか？")
    if how == "vscode":
        return _execute(vscode_steps(cwd, session_id, cfg.vscode_app), "VS Code で開きました",
                        runner=runner, sleep=sleep, delay_ms=cfg.vscode_uri_delay_ms)
    if how == "vscode-terminal":
        return _in_vscode_terminal(terminal, cwd, claude_resume(session_id), "VS Code のターミナルで開きました",
                                   cfg=cfg, runner=runner, sleep=sleep, window=workspace_window(cwd, workspace))
    return _execute(terminal_steps(cwd, session_id), "Terminal で開きました", runner=runner, sleep=sleep)


def open_document(conn: sqlite3.Connection, doc_id: int, how: str, *, cfg: Config, runner=_run) -> ActionOutcome:
    row = conn.execute("SELECT path, ext FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if row is None:
        return ActionOutcome(False, False, "台帳にない資料です")
    path, ext = row[0], (row[1] or "").lower().lstrip(".")
    if how != "browser":
        return open_file(path, how, cfg=cfg, runner=runner)
    if not os.path.isfile(path):
        return ActionOutcome(False, False, "ファイルが見つかりません: %s" % path)
    if ext not in ("html", "htm"):
        return ActionOutcome(False, False, "この資料はブラウザで開けません")
    return _execute([["open", path]], "開きました", runner=runner)


def open_file(path: str, how: str, *, cfg: Config, runner=_run) -> ActionOutcome:
    """ファイルを VS Code で開くか、Finder で選ぶ。既定のアプリ（open <パス>）では開かない（.command などは
    既定のアプリで開くと実行される）。path はサーバーが台帳から引いたもので、画面から受け取ったものではない。"""
    if how not in ("vscode", "finder"):
        return ActionOutcome(False, False, "開き方が正しくありません")
    if not os.path.isfile(path):
        return ActionOutcome(False, False, "ファイルが見つかりません: %s" % path)
    steps = [["open", "-a", cfg.vscode_app, path]] if how == "vscode" else [["open", "-R", path]]
    return _execute(steps, "開きました", runner=runner)


def open_folder(path: str, *, runner=_run) -> ActionOutcome:
    """フォルダーを Finder で開く。path は台帳から引いたもの（タスクのフォルダー）で、画面から受け取ったものではない。"""
    if not os.path.isdir(path):
        return ActionOutcome(False, False, "フォルダーが見つかりません: %s" % path)
    return _execute([["open", path]], "開きました", runner=runner)


def open_place(conn: sqlite3.Connection, place_id: int, how: str, *, cfg: Config, runner=_run) -> ActionOutcome:
    row = conn.execute("SELECT path FROM places WHERE id = ?", (place_id,)).fetchone()
    if row is None:
        return ActionOutcome(False, False, "台帳にない場所です")
    path = row[0]
    if not os.path.isdir(path):
        return ActionOutcome(False, False, "フォルダーが見つかりません: %s" % path)
    if how == "vscode":
        steps = [["open", "-a", cfg.vscode_app, path]]
    elif how == "finder":
        steps = [["open", path]]
    else:
        return ActionOutcome(False, False, "開き方が正しくありません")
    return _execute(steps, "開きました", runner=runner)


def conversation_prompt(template: str, task_md: str) -> str:
    """設定の雛形の @{task_md} を task.md の @ の形（at_reference。空白を含むパスは @"…"）に、@ のない {task_md} を
    絶対パスに置き換える（他の波括弧には触れない）。"""
    return _TASK_MD_MARK.sub(lambda m: at_reference(task_md) if m.group(0).startswith("@") else task_md, template)


def doc_prompt(template: str, path: str) -> str:
    """資料から始める会話の依頼。雛形の @{doc} を資料の @ の形に、@ のない {doc} を絶対パスに置き換える。"""
    return _DOC_MARK.sub(lambda m: at_reference(path) if m.group(0).startswith("@") else path, template)


def claude_new(prompt: str, model: Optional[str] = None) -> str:
    """依頼を渡して新しい会話を始める claude のコマンド（フォルダーの移動を含まない）。model は MODELS のどれかか
    None（ほかは ValueError。実行される文字列に、画面から来た文字を引用せずに混ぜないため）。"""
    if model is not None and model not in MODELS:
        raise ValueError("モデルの名前が正しくありません: %r" % (model,))
    return "claude " + ("--model %s " % model if model else "") + shlex.quote(prompt)


def new_conversation_command(cwd: str, prompt: str, model: Optional[str] = None) -> str:
    return "cd " + shlex.quote(cwd) + " && " + claude_new(prompt, model)


def vscode_new_steps(cwd: str, prompt: str, app: str, window: Optional[str] = None) -> List[List[str]]:
    """先にそのフォルダー（window があればそのワークスペース）の窓を前に出し、そのあとで依頼つきの URI を開く
    （順番が逆だと別の窓で始まる）。"""
    return [["open", "-a", app, window or cwd],
            ["open", VSCODE_PROMPT_URI.format(prompt=urllib.parse.quote(prompt, safe=""))]]


def terminal_new_steps(cwd: str, prompt: str, model: Optional[str] = None) -> List[List[str]]:
    return [["osascript",
             "-e", 'tell application "Terminal" to do script '
                   + applescript_quote(new_conversation_command(cwd, prompt, model)),
             "-e", 'tell application "Terminal" to activate']]


def start_conversation(conn: sqlite3.Connection, task: str, how: str, *, cfg: Config, runner=_run,
                       sleep=time.sleep, isdir=os.path.isdir, terminal: Optional[VSCodeTerminal] = None,
                       workspace: Optional[str] = None, prompt: Optional[str] = None,
                       model: Optional[str] = None) -> ActionOutcome:
    """workspace（タスクのワークスペース）があれば、vscode・vscode-terminal はその窓で開く。vscode-terminal・
    terminal・copy は、.code-workspace のあるフォルダーから始める（vscode のパネルは、VS Code が窓の最初の
    フォルダーで始める）。prompt を渡せば、設定の雛形の代わりにその依頼で始める（資料から始める会話）。
    model（MODELS のどれか）は claude --model に渡す。VS Code のパネルは使わない（URI でモデルを渡せない）。"""
    if how not in ("vscode", "vscode-terminal", "terminal", "copy"):
        return ActionOutcome(False, False, "開き方が正しくありません")
    if model is not None and model not in MODELS:
        return ActionOutcome(False, False, "モデルが正しくありません")
    row = conn.execute("SELECT path, repo_resolved FROM tasks WHERE name = ?", (task,)).fetchone()
    if row is None:
        return ActionOutcome(False, False, "台帳にないタスクです")
    task_dir, repo = row[0] or "", row[1]
    cwd = start_dir(task_dir, repo, None, isdir=isdir)
    if not cwd or not isdir(cwd):
        return ActionOutcome(False, False, "作業ディレクトリが見つかりません: %s" % cwd)
    if prompt is None:
        prompt = conversation_prompt(cfg.new_conversation_prompt, os.path.join(task_dir, TASK_MD))
    window = None
    if workspace is not None:
        missing = _missing_workspace(workspace)
        if missing:
            return missing
        window = workspace
        if how != "vscode":
            cwd = start_dir(task_dir, repo, workspace, isdir=isdir)
    if how == "copy":
        return ActionOutcome(True, False, "コマンドをコピーしました", new_conversation_command(cwd, prompt, model))
    if how == "vscode":
        done = "VS Code で新しい会話を開きました" + (NO_MODEL_IN_PANEL if model else "")
        return _execute(vscode_new_steps(cwd, prompt, cfg.vscode_app, window), done,
                        runner=runner, sleep=sleep, delay_ms=cfg.vscode_uri_delay_ms)
    if how == "vscode-terminal":
        return _in_vscode_terminal(terminal, cwd, claude_new(prompt, model),
                                   "VS Code のターミナルで新しい会話を始めました", cfg=cfg, runner=runner, sleep=sleep,
                                   window=window)
    return _execute(terminal_new_steps(cwd, prompt, model), "Terminal で新しい会話を始めました", runner=runner)
