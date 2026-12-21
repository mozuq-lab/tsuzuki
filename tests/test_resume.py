import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tsuzuki import cli
from tsuzuki.config import Config
from tsuzuki.resume import (PANEL_MOVED, ActionOutcome, applescript_quote, is_session_id, open_document, open_file, open_folder, open_place, resume,
                           resume_command, resume_cwd, run_steps, terminal_steps, vscode_steps, conversation_prompt,
                           new_conversation_command, vscode_new_steps, terminal_new_steps, start_conversation,
                           NO_WORKSPACE, NO_MODEL_IN_PANEL, claude_new, doc_prompt)
from tsuzuki.sources.live import LiveSession
from tsuzuki.vscode_ext import EXTENSION_ID, NOT_INSTALLED, Editor, VSCodeTerminal
from tests.fixtures import make_ledger

SID = "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
GONE = "11111111-2222-3333-4444-555555555555"
GONE_SID = "22222222-2222-3333-4444-555555555555"


class Proc:
    def __init__(self, returncode=0, stderr=b""):
        self.returncode, self.stderr = returncode, stderr


class ResumeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = os.path.realpath(self._tmp.name)
        self.ledger = Path(self.d) / "tsuzuki"
        self.conn = make_ledger(self.ledger)
        self.addCleanup(self.conn.close)
        self.cfg = Config()
        for sid, exists in ((SID, 1), (GONE_SID, 0)):
            self.conn.execute("INSERT INTO sessions (id, transcript_path, transcript_exists, cwd) VALUES (?,?,?,?)",
                              (sid, "/t/%s.jsonl" % sid, exists, "/w"))
        self.conn.execute("INSERT INTO places (id, path, display) VALUES (1, ?, 'p')", (self.d,))
        self.md = os.path.join(self.d, "a.md")
        self.html = os.path.join(self.d, "b.html")
        for p in (self.md, self.html):
            Path(p).write_text("x", encoding="utf-8")
        for i, (p, ext) in enumerate(((self.md, "md"), (self.html, "html"), (os.path.join(self.d, "no.md"), "md")), 1):
            self.conn.execute("INSERT INTO documents (id, path, place_id, kind, ext) VALUES (?,?,1,'doc',?)", (i, p, ext))
        self.calls = []

    def runner(self, args, **kw):
        self.calls.append(args)
        return Proc(0)

    def go(self, sid=SID, how="vscode", live=None, confirm=False, isdir=lambda p: True, runner=None, cfg=None,
           sleeps=None):
        return resume(self.conn, sid, how, cfg=cfg or self.cfg, live=live or {}, confirm=confirm,
                      runner=runner or self.runner, sleep=(sleeps.append if sleeps is not None else (lambda s: None)),
                      isdir=isdir)

    def test_command_quoting(self):
        self.assertEqual(resume_command("/Users/u/My Docs/it's 日本語", SID),
                         "cd '/Users/u/My Docs/it'\"'\"'s 日本語' && claude --resume " + SID)

    def test_applescript_quote(self):
        self.assertEqual(applescript_quote('a"b\\c'), '"a\\"b\\\\c"')

    def test_steps(self):
        self.assertEqual(vscode_steps("/w", SID, "Visual Studio Code"),
                         [["open", "-a", "Visual Studio Code", "/w"],
                          ["open", "vscode://anthropic.claude-code/open?session=" + SID]])
        steps = terminal_steps("/w x", SID)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0][0], "osascript")
        self.assertIn('do script "cd \'/w x\' && claude --resume ' + SID + '"', " ".join(steps[0]))

    def test_rejects_non_uuid(self):
        self.assertFalse(is_session_id("x; rm -rf /"))
        with self.assertRaises(ValueError):
            resume_command("/w", "x; rm -rf /")

    def test_resume_flow(self):
        live = {SID: LiveSession(1, SID, "/w", "idle")}
        out = self.go(live=live)
        self.assertTrue(out.needs_confirm)
        self.assertFalse(out.ok)
        self.assertEqual(out.message, "このセッションは今開いています。続けますか？")
        self.assertEqual(self.calls, [])
        out = self.go(live=live, confirm=True)
        self.assertEqual((out.ok, out.message), (True, "VS Code で開きました"))
        self.assertEqual(len(self.calls), 2)

    def _renamed(self):
        """名前を変えたタスクのフォルダー（今の名前だけがある）と、前の名前で始めた会話。"""
        new = os.path.join(self.d, "t", "2026-11-19-search")
        old = os.path.join(self.d, "t", "2026-11-19-serch")
        os.makedirs(new)
        self.conn.execute("INSERT INTO tasks(name, path, title, stage, former) VALUES (?, ?, ?, '調査', ?)",
                          ("2026-11-19-search", new, "x", '["2026-11-19-serch"]'))
        self.conn.execute("UPDATE sessions SET cwd = ? WHERE id = ?", (old, SID))
        return new, old

    def test_resume_in_a_renamed_folder(self):
        new, old = self._renamed()
        isdir = lambda p: p == new
        out = self.go(how="terminal", isdir=isdir)
        self.assertTrue(out.ok)
        self.assertIn("cd %s && claude --resume %s" % (new, SID), self.calls[0][2])
        self.calls.clear()
        out = self.go(how="vscode", isdir=isdir)
        self.assertEqual((out.ok, out.message), (False, PANEL_MOVED))
        self.assertEqual(self.calls, [])

    def test_missing_folder_without_former_name_still_refuses(self):
        new, old = self._renamed()
        self.conn.execute("UPDATE sessions SET cwd = ? WHERE id = ?", (os.path.join(self.d, "t", "other"), SID))
        out = self.go(how="terminal", isdir=lambda p: p == new)
        self.assertEqual((out.ok, out.message), (False, "作業ディレクトリが見つかりません: %s" % os.path.join(self.d, "t", "other")))

    def test_terminal_success(self):
        out = self.go(how="terminal")
        self.assertEqual((out.ok, out.message), (True, "Terminal で開きました"))
        self.assertEqual(len(self.calls), 1)

    def test_delay_between_vscode_steps(self):
        sleeps = []
        self.go(cfg=Config(vscode_uri_delay_ms=1500), sleeps=sleeps)
        self.assertEqual(sleeps, [1.5])

    def test_refusals(self):
        self.assertEqual(self.go(sid=GONE, how="terminal").message, "台帳にないセッションです")
        self.assertEqual(self.go(sid="x; rm -rf /").message, "台帳にないセッションです")
        self.assertEqual(self.go(sid=GONE_SID).message, "記録は削除済みのため再開できません")
        out = self.go(how="terminal", isdir=lambda p: False)
        self.assertEqual((out.ok, out.needs_confirm, out.message), (False, False, "作業ディレクトリが見つかりません: /w"))
        self.assertEqual(self.go(how="copy").message, "再開の方法が正しくありません")
        self.assertEqual(self.calls, [])

    def test_runner_failure(self):
        out = self.go(runner=lambda args, **kw: Proc(1))
        self.assertFalse(out.ok)
        self.assertTrue(out.message.startswith("開けませんでした"))

    def test_failure_says_why(self):
        # 失敗の理由として、外のコマンドの stderr の空でない最初の行を出す（設定 vscode_app の誤りなど）
        missing = b"\n  Unable to find application named 'Visual Studio Codee'\nLSOpenURLsWithRole() failed\n"
        reason = "開けませんでした: Unable to find application named 'Visual Studio Codee'（終了コード 1）"
        failing = lambda args, **kw: Proc(1, stderr=missing)  # noqa: E731
        self.assertEqual(self.go(runner=failing).message, reason)
        self.assertEqual(open_document(self.conn, 1, "vscode", cfg=self.cfg, runner=failing).message, reason)
        self.assertEqual(open_place(self.conn, 1, "vscode", cfg=self.cfg, runner=failing).message, reason)
        denied = b"35:72: execution error: Not authorized to send Apple events to Terminal. (-1743)\n"
        out = self.go(how="terminal", runner=lambda args, **kw: Proc(1, stderr=denied))
        self.assertEqual(out.message, "開けませんでした: 35:72: execution error: Not authorized to send Apple events "
                                      "to Terminal. (-1743)（終了コード 1）")
        # 読めない文字は置き換え、長い行は切る。stderr が空なら、これまでどおり終了コードだけ
        out = self.go(runner=lambda args, **kw: Proc(2, stderr=b"\xff" + b"x" * 500))
        self.assertEqual(out.message, "開けませんでした: �" + "x" * 199 + "（終了コード 2）")
        for empty in (b"", b" \n\n", None, "テキスト\n"):
            with self.subTest(stderr=empty):
                out = self.go(runner=lambda args, **kw: Proc(1, stderr=empty))
                expected = "テキスト（終了コード 1）" if empty == "テキスト\n" else "終了コード 1"
                self.assertEqual(out.message, "開けませんでした: " + expected)

    def test_runner_oserror_and_timeout(self):
        for exc in (OSError("boom"), subprocess.TimeoutExpired("open", 10)):
            calls = []

            def runner(args, **kw):
                calls.append(args)
                raise exc
            out = self.go(runner=runner)
            self.assertFalse(out.ok)
            self.assertTrue(out.message.startswith("開けませんでした"))
            self.assertEqual(len(calls), 1)  # 失敗で止まる

    def test_run_steps_kwargs(self):
        seen = []
        run_steps([["a"], ["b"]], runner=lambda args, **kw: seen.append((args, kw)) or Proc(0),
                  sleep=lambda s: None)
        self.assertEqual(seen[0][1], {"check": False, "capture_output": True, "timeout": 10})

    def test_open_document(self):
        run = lambda doc, how: open_document(self.conn, doc, how, cfg=self.cfg, runner=self.runner)
        self.assertEqual(run(1, "browser").message, "この資料はブラウザで開けません")
        self.assertFalse(run(1, "browser").ok)
        self.assertEqual(self.calls, [])
        self.assertEqual(run(1, "vscode").message, "開きました")
        self.assertEqual(self.calls[-1], ["open", "-a", "Visual Studio Code", self.md])
        run(1, "finder")
        self.assertEqual(self.calls[-1], ["open", "-R", self.md])
        run(2, "browser")
        self.assertEqual(self.calls[-1], ["open", self.html])
        self.assertEqual(run(99, "finder").message, "台帳にない資料です")
        self.assertEqual(run(3, "finder").message, "ファイルが見つかりません: " + os.path.join(self.d, "no.md"))
        self.assertEqual(run(1, "zzz").message, "開き方が正しくありません")

    def test_open_file(self):
        run = lambda path, how: open_file(path, how, cfg=self.cfg, runner=self.runner)
        self.assertEqual(run(self.md, "vscode").message, "開きました")
        self.assertEqual(self.calls[-1], ["open", "-a", "Visual Studio Code", self.md])
        run(self.md, "finder")
        self.assertEqual(self.calls[-1], ["open", "-R", self.md])
        n = len(self.calls)
        for how in ("browser", "default", ""):  # 既定のアプリでは開かない（.command などが実行される）
            self.assertEqual(run(self.html, how).message, "開き方が正しくありません")
        missing = os.path.join(self.d, "no.md")
        self.assertEqual(run(missing, "vscode").message, "ファイルが見つかりません: " + missing)
        self.assertEqual(len(self.calls), n)

    def test_open_folder(self):
        self.assertEqual(open_folder(self.d, runner=self.runner).message, "開きました")
        self.assertEqual(self.calls[-1], ["open", self.d])
        n = len(self.calls)
        self.assertEqual(open_folder("/nonexistent-tsuzuki", runner=self.runner).message,
                         "フォルダーが見つかりません: /nonexistent-tsuzuki")
        self.assertEqual(len(self.calls), n)

    def test_open_place(self):
        run = lambda pid, how: open_place(self.conn, pid, how, cfg=self.cfg, runner=self.runner)
        self.assertEqual(run(1, "vscode").message, "開きました")
        self.assertEqual(self.calls[-1], ["open", "-a", "Visual Studio Code", self.d])
        run(1, "finder")
        self.assertEqual(self.calls[-1], ["open", self.d])
        self.assertEqual(run(9, "finder").message, "台帳にない場所です")
        self.assertEqual(run(1, "zzz").message, "開き方が正しくありません")
        self.conn.execute("UPDATE places SET path = '/nonexistent-tsuzuki' WHERE id = 1")
        self.assertEqual(run(1, "finder").message, "フォルダーが見つかりません: /nonexistent-tsuzuki")

    def cli_run(self, *rest):
        args = ["--claude-dir", os.path.join(self.d, "claude"), "--ledger-dir", str(self.ledger)] + list(rest)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_resume_cli_prefix(self):
        self.conn.commit()
        code, out, _ = self.cli_run("resume", SID[:8])
        self.assertEqual(code, 0)
        self.assertIn("claude --resume " + SID, out)
        code, _, err = self.cli_run("resume", "ffffffff")
        self.assertEqual(code, 1)

    def test_resume_cli_terminal(self):
        self.conn.commit()
        self.conn.execute("UPDATE sessions SET cwd = ? WHERE id = ?", (self.d, SID))
        self.conn.commit()
        with mock.patch("tsuzuki.resume.subprocess.run", side_effect=lambda a, **k: self.calls.append(a) or Proc(0)):
            code, out, _ = self.cli_run("resume", SID[:8], "--terminal")
        self.assertEqual(code, 0)
        self.assertIn("Terminal で開きました", out)
        self.assertEqual(self.calls[0][0], "osascript")
        with mock.patch("tsuzuki.resume.subprocess.run", side_effect=lambda a, **k: Proc(1)):
            code, _, err = self.cli_run("resume", SID, "--terminal")
        self.assertEqual(code, 1)
        self.assertIn("開けませんでした", err)

    def test_resume_cli_in_a_renamed_folder(self):
        # 名前を変えたフォルダーで始めた会話は、出すコマンドも Terminal で走らせるコマンドも今のパスで再開する
        new, old = self._renamed()
        self.conn.commit()
        code, out, _ = self.cli_run("resume", SID[:8])
        self.assertEqual(code, 0)
        self.assertEqual(out, resume_command(new, SID) + "\n")
        with mock.patch("tsuzuki.resume.subprocess.run", side_effect=lambda a, **k: self.calls.append(a) or Proc(0)):
            code, out, _ = self.cli_run("resume", SID[:8], "--terminal")
        self.assertEqual(code, 0)
        self.assertEqual(out, resume_command(new, SID) + "\nTerminal で開きました\n")
        self.assertIn(resume_command(new, SID), self.calls[0][2])

    def test_resume_cwd(self):
        new, old = self._renamed()
        self.assertEqual(resume_cwd(self.conn, old, isdir=lambda p: p == new), new)
        self.assertEqual(resume_cwd(self.conn, old, isdir=lambda p: True), old)  # 前のパスがまたあれば、そのまま
        self.assertEqual(resume_cwd(self.conn, old, isdir=lambda p: False), old)  # 今のパスもなければ、そのまま
        other = os.path.join(self.d, "t", "other")
        self.assertEqual(resume_cwd(self.conn, other, isdir=lambda p: p == new), other)
        self.assertEqual(resume_cwd(self.conn, "", isdir=lambda p: True), "")

    def test_resume_cli_gone(self):
        self.conn.commit()
        code, _, err = self.cli_run("resume", GONE_SID[:8], "--terminal")
        self.assertEqual(code, 1)
        self.assertIn("記録は削除済みのため再開できません", err)


class VSCodeTerminalTest(ResumeTest):
    """VS Code の統合ターミナルで再開する（依頼を書いてから、窓を出して拡張の URI を開く）。"""

    def make_terminal(self, with_extension=True):
        home = Path(self.d) / "home"
        if with_extension:
            ext = home / ".vscode" / "extensions" / (EXTENSION_ID + "-0.1.0")
            ext.mkdir(parents=True)
            (ext / "package.json").write_text("{}")
        return VSCodeTerminal(Path(self.d) / "requests", str(home), token=lambda n: "a" * 32,
                              editor=Editor("Visual Studio Code"))

    def test_resume_in_vscode_terminal(self):
        terminal = self.make_terminal()
        sleeps = []
        out = resume(self.conn, SID, "vscode-terminal", cfg=self.cfg, live={}, confirm=False, runner=self.runner,
                     sleep=sleeps.append, isdir=lambda p: True, terminal=terminal)
        self.assertEqual((out.ok, out.message), (True, "VS Code のターミナルで開きました"))
        self.assertEqual(self.calls, [["open", "-a", "Visual Studio Code", "/w"],
                                      ["open", "vscode://tsuzuki-local.terminal/run?id=" + "a" * 32]])
        self.assertEqual(sleeps, [1.5])
        request = json.loads((terminal.requests / ("a" * 32 + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(request, {"cwd": "/w", "command": "claude --resume " + SID, "name": "Claude Code"})

    def test_refuses_without_extension(self):
        terminal = self.make_terminal(with_extension=False)
        out = resume(self.conn, SID, "vscode-terminal", cfg=self.cfg, live={}, confirm=False, runner=self.runner,
                     isdir=lambda p: True, terminal=terminal)
        self.assertEqual((out.ok, out.message), (False, NOT_INSTALLED % "Visual Studio Code"))
        out = resume(self.conn, SID, "vscode-terminal", cfg=self.cfg, live={}, confirm=False, runner=self.runner,
                     isdir=lambda p: True)
        self.assertFalse(out.ok)
        self.assertEqual(self.calls, [])
        self.assertFalse(terminal.requests.exists())  # 依頼も書かない

    def test_failed_open_discards_request(self):
        # 開けなかった依頼は、拡張が受け取らないので消す
        terminal = self.make_terminal()
        out = resume(self.conn, SID, "vscode-terminal", cfg=self.cfg, live={}, confirm=False,
                     runner=lambda args, **kw: Proc(1, stderr=b"Unable to find application\n"), sleep=lambda s: None,
                     isdir=lambda p: True, terminal=terminal)
        self.assertFalse(out.ok)
        self.assertIn("Unable to find application", out.message)
        self.assertEqual(list(terminal.requests.iterdir()), [])

    def test_live_session_still_asks(self):
        out = resume(self.conn, SID, "vscode-terminal", cfg=self.cfg, live={SID: LiveSession(1, SID, "/w", "idle")},
                     confirm=False, runner=self.runner, isdir=lambda p: True, terminal=self.make_terminal())
        self.assertTrue(out.needs_confirm)
        self.assertEqual(self.calls, [])

    def test_new_conversation_in_vscode_terminal(self):
        task_dir = os.path.join(self.d, "tasks", "2026-11-20-a")
        os.makedirs(task_dir)
        self.conn.execute("INSERT INTO tasks (name, path, title, stage, repo_resolved) VALUES (?,?,?,?,?)",
                          ("2026-11-20-a", task_dir, "a", "調査", None))
        terminal = self.make_terminal()
        out = start_conversation(self.conn, "2026-11-20-a", "vscode-terminal", cfg=self.cfg, runner=self.runner,
                                 sleep=lambda s: None, terminal=terminal)
        self.assertEqual((out.ok, out.message), (True, "VS Code のターミナルで新しい会話を始めました"))
        request = json.loads((terminal.requests / ("a" * 32 + ".json")).read_text(encoding="utf-8"))
        prompt = conversation_prompt(self.cfg.new_conversation_prompt, os.path.join(task_dir, "task.md"))
        self.assertEqual(request["cwd"], task_dir)
        self.assertEqual(request["command"], "claude " + shlex.quote(prompt))
        self.assertEqual(self.calls[-1], ["open", "vscode://tsuzuki-local.terminal/run?id=" + "a" * 32])
        # 依頼の雛形に改行があると、ターミナルに1行で送れないので断る
        cfg = Config(new_conversation_prompt="@{task_md}\nを読んで")
        out = start_conversation(self.conn, "2026-11-20-a", "vscode-terminal", cfg=cfg, runner=self.runner,
                                 terminal=VSCodeTerminal(terminal.requests, terminal.home, token=lambda n: "b" * 32))
        self.assertFalse(out.ok)
        self.assertIn("改行", out.message)


class WorkspaceTest(unittest.TestCase):
    """タスクのワークスペースで新しい会話を始める。窓は .code-workspace、作業ディレクトリはそのフォルダー。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = os.path.realpath(self._tmp.name)
        self.conn = make_ledger(Path(self.d) / "tsuzuki")
        self.addCleanup(self.conn.close)
        self.cfg = Config()
        self.conn.execute("INSERT INTO sessions (id, transcript_path, transcript_exists, cwd) VALUES (?,?,1,'/w')",
                          (SID, "/t/%s.jsonl" % SID))
        self.task_dir = os.path.join(self.d, "tasks", "2026-11-20-a")
        os.makedirs(self.task_dir)
        self.conn.execute("INSERT INTO tasks (name, path, title, stage, repo_resolved) VALUES (?,?,?,?,?)",
                          ("2026-11-20-a", self.task_dir, "a", "調査", None))
        self.ws_dir = os.path.join(self.d, "ws")
        for sub in ("app", "lib"):
            os.makedirs(os.path.join(self.ws_dir, sub))
        self.ws = os.path.join(self.ws_dir, "x.code-workspace")
        Path(self.ws).write_text(json.dumps({"folders": [{"path": "app"}, {"path": "lib"}]}), encoding="utf-8")
        self.calls = []
        self.requests = Path(self.d) / "requests"

    def runner(self, args, **kw):
        self.calls.append(args)
        return Proc(0)

    def terminal(self):
        home = Path(self.d) / "home"
        ext = home / ".vscode" / "extensions" / (EXTENSION_ID + "-0.1.0")
        ext.mkdir(parents=True)
        (ext / "package.json").write_text("{}")
        return VSCodeTerminal(self.requests, str(home), token=lambda n: "a" * 32, editor=Editor("Visual Studio Code"))

    def start(self, how, workspace, terminal=None):
        return start_conversation(self.conn, "2026-11-20-a", how, cfg=self.cfg, runner=self.runner,
                                  sleep=lambda s: None, terminal=terminal, workspace=workspace)

    def request_of(self, terminal):
        return json.loads((terminal.requests / ("a" * 32 + ".json")).read_text(encoding="utf-8"))

    def resume_in(self, how, cwd, workspace, terminal=None):
        """作業ディレクトリが cwd のセッションを、結び付いたタスクのワークスペース workspace で再開する。"""
        self.conn.execute("UPDATE sessions SET cwd = ? WHERE id = ?", (cwd, SID))
        return resume(self.conn, SID, how, cfg=self.cfg, live={}, confirm=False, runner=self.runner,
                      sleep=lambda s: None, terminal=terminal, workspace=workspace)

    def taken_request(self, terminal):
        """書かれた依頼を読んで消す（依頼の ID がいつも同じなので、次の依頼を書けるように）。"""
        request = self.request_of(terminal)
        (terminal.requests / ("a" * 32 + ".json")).unlink()
        return request

    def test_resume_in_vscode_terminal_opens_the_workspace_window(self):
        # 窓はワークスペース、claude --resume は会話を始めたフォルダーで（ワークスペースのフォルダーにしない）
        terminal = self.terminal()
        for cwd in (self.ws_dir, os.path.join(self.ws_dir, "app")):
            with self.subTest(cwd=cwd):
                self.calls.clear()
                out = self.resume_in("vscode-terminal", cwd, self.ws, terminal)
                self.assertEqual((out.ok, out.message), (True, "VS Code のターミナルで開きました"))
                self.assertEqual(self.calls, [["open", "-a", "Visual Studio Code", self.ws],
                                              ["open", "vscode://tsuzuki-local.terminal/run?id=" + "a" * 32]])
                self.assertEqual(self.taken_request(terminal),
                                 {"cwd": cwd, "command": "claude --resume " + SID, "name": "Claude Code"})

    def test_resume_outside_the_workspace_folder_opens_its_own_folder(self):
        # ワークスペースのファイルのあるフォルダーの外で始めた会話は、「窓へ移る」と同じく、そのフォルダーの窓
        terminal = self.terminal()
        for other in (os.path.join(self.d, "other"), self.ws_dir + "2"):
            os.makedirs(other)
            with self.subTest(cwd=other):
                self.calls.clear()
                self.assertTrue(self.resume_in("vscode-terminal", other, self.ws, terminal).ok)
                self.assertEqual(self.calls[0], ["open", "-a", "Visual Studio Code", other])
                self.assertEqual(self.taken_request(terminal)["cwd"], other)

    def test_resume_without_a_usable_workspace_opens_the_folder(self):
        # ワークスペースが使えなくても断らずに、これまでどおりフォルダーの窓で再開する
        plain = os.path.join(self.ws_dir, "plain.txt")
        Path(plain).write_text("{}", encoding="utf-8")
        terminal = self.terminal()
        for bad in (None, os.path.join(self.ws_dir, "gone.code-workspace"), plain, "~/x.code-workspace"):
            with self.subTest(workspace=bad):
                self.calls.clear()
                self.assertTrue(self.resume_in("vscode-terminal", self.ws_dir, bad, terminal).ok)
                self.assertEqual(self.calls[0], ["open", "-a", "Visual Studio Code", self.ws_dir])
                self.taken_request(terminal)

    def test_panel_resume_keeps_the_folder_window(self):
        # パネルは窓の最初のフォルダーの記録しか探さず、なければ黙って新しい会話を始める（2026-11-25 に実機で
        # 確かめた）ので、ワークスペースの窓では開かない
        out = self.resume_in("vscode", self.ws_dir, self.ws)
        self.assertTrue(out.ok)
        self.assertEqual(self.calls[0], ["open", "-a", "Visual Studio Code", self.ws_dir])

    def test_new_conversation_in_a_workspace(self):
        # パネルは窓の最初のフォルダー（VS Code の決まり）なので、今のまま（作業ディレクトリはタスク側）
        out = self.start("vscode", self.ws)
        self.assertTrue(out.ok)
        self.assertEqual(self.calls[0], ["open", "-a", "Visual Studio Code", self.ws])
        self.assertTrue(self.calls[1][1].startswith("vscode://anthropic.claude-code/open?prompt="), self.calls[1])
        self.calls.clear()
        terminal = self.terminal()
        out = self.start("vscode-terminal", self.ws, terminal)
        self.assertTrue(out.ok)
        self.assertEqual(self.calls[0], ["open", "-a", "Visual Studio Code", self.ws])
        request = self.request_of(terminal)
        self.assertEqual(request["cwd"], self.ws_dir)
        self.assertTrue(request["command"].startswith("claude '"), request["command"])
        self.calls.clear()
        out = self.start("copy", self.ws)
        self.assertTrue(out.command.startswith("cd %s && claude '" % shlex.quote(self.ws_dir)), out.command)
        out = self.start("terminal", self.ws)
        self.assertTrue(out.ok)
        self.assertIn("cd %s && claude" % shlex.quote(self.ws_dir), " ".join(self.calls[0]))

    def test_missing_workspace_opens_nothing(self):
        gone = os.path.join(self.d, "gone.code-workspace")
        terminal = self.terminal()
        for how in ("vscode", "vscode-terminal", "terminal", "copy"):
            out = self.start(how, gone, terminal)
            self.assertEqual((out.ok, out.message), (False, NO_WORKSPACE % gone))
        self.assertEqual(self.calls, [])
        self.assertFalse(self.requests.exists())

    def test_misshapen_workspace_opens_nothing(self):
        plain = os.path.join(self.d, "plain.txt")
        Path(plain).write_text("{}", encoding="utf-8")
        terminal = self.terminal()
        for bad in (plain, "w/x.code-workspace", "~/x.code-workspace"):
            for how in ("vscode", "vscode-terminal", "terminal", "copy"):
                out = self.start(how, bad, terminal)
                self.assertEqual((out.ok, out.message), (False, NO_WORKSPACE % bad))
        self.assertEqual(self.calls, [])

    def test_workspace_without_folders_still_starts(self):
        # 最初のフォルダーは読まない（始める場所は .code-workspace のあるフォルダー）
        Path(self.ws).write_text("{}", encoding="utf-8")
        terminal = self.terminal()
        self.assertTrue(self.start("vscode-terminal", self.ws, terminal).ok)
        self.assertTrue(self.start("vscode", self.ws).ok)
        self.assertEqual(self.request_of(terminal)["cwd"], self.ws_dir)


class NewConversationTest(unittest.TestCase):
    def test_prompt_and_command(self):
        # @{task_md} は画面のコピーと同じ @ の形（空白を含むパスは @"…"）、@ のない {task_md} はパスのまま
        prompt = conversation_prompt("@{task_md} を読んで、次の一手から進めてください。", "/Users/me/tasks/a b/task.md")
        self.assertEqual(prompt, '@"/Users/me/tasks/a b/task.md" を読んで、次の一手から進めてください。')
        self.assertEqual(conversation_prompt("@{task_md} を読んで", "/Users/me/tasks/a/task.md"),
                         "@/Users/me/tasks/a/task.md を読んで")
        self.assertEqual(conversation_prompt("{task_md} と @{task_md} と {n}", "/t/a b/task.md"),
                         '/t/a b/task.md と @"/t/a b/task.md" と {n}')
        self.assertEqual(new_conversation_command("/Users/me/dev/web app", "@/x/task.md を読んで"),
                         "cd '/Users/me/dev/web app' && claude '@/x/task.md を読んで'")

    def test_doc_prompt_and_model(self):
        # 資料から始める会話：@{doc} は資料の @ の形、@ のない {doc} はパス。モデルは決まった名前だけを --model に
        self.assertEqual(doc_prompt("@{doc} を読んで、書かれている作業を進めてください。", "/t/a b/plan.md"),
                         '@"/t/a b/plan.md" を読んで、書かれている作業を進めてください。')
        self.assertEqual(doc_prompt("{doc} と @{doc} と {task_md}", "/t/a/x.http"), "/t/a/x.http と @/t/a/x.http と {task_md}")
        self.assertEqual(claude_new("読んで; rm -rf ~", "opus"), "claude --model opus '読んで; rm -rf ~'")
        self.assertEqual(claude_new("読んで"), "claude '読んで'")
        for bad in ("gpt", "opus; rm", ""):
            with self.subTest(model=bad), self.assertRaises(ValueError):
                claude_new("読んで", bad)
        self.assertEqual(new_conversation_command("/r", "x", "haiku"), "cd /r && claude --model haiku x")
        self.assertIn(applescript_quote("cd /r && claude --model sonnet x"), terminal_new_steps("/r", "x", "sonnet")[0][2])

    def test_vscode_steps_encode_prompt(self):
        steps = vscode_new_steps("/r", "@/x y/task.md を読んで", "Visual Studio Code")
        self.assertEqual(steps[0], ["open", "-a", "Visual Studio Code", "/r"])
        self.assertEqual(steps[1], ["open", "vscode://anthropic.claude-code/open?prompt="
                                    + "%40%2Fx%20y%2Ftask.md%20%E3%82%92%E8%AA%AD%E3%82%93%E3%81%A7"])

    def test_terminal_steps_quote(self):
        steps = terminal_new_steps('/r/a"b', "@/x/task.md")
        script = steps[0][2]
        self.assertIn(applescript_quote(new_conversation_command('/r/a"b', "@/x/task.md")), script)

    def test_start_conversation(self):
        with tempfile.TemporaryDirectory() as t:
            d = os.path.realpath(t)
            conn = make_ledger(Path(d) / "tsuzuki")
            self.addCleanup(conn.close)
            task_dir = os.path.join(d, "tasks", "2026-11-20-a")
            repo = os.path.join(d, "r")
            os.makedirs(task_dir)
            os.makedirs(repo)
            task_md = os.path.join(task_dir, "task.md")
            conn.execute("INSERT INTO tasks (name, path, title, stage, repo_resolved) VALUES (?,?,?,?,?)",
                         ("2026-11-20-a", task_dir, "a", "調査", repo))
            calls = []

            def fake_runner(args, **kw):
                calls.append(args)
                return Proc(0)

            cfg = Config()
            out = start_conversation(conn, "2026-11-20-a", "vscode", cfg=cfg, runner=fake_runner, sleep=lambda s: None)
            self.assertTrue(out.ok)
            self.assertEqual(calls[0][:3], ["open", "-a", "Visual Studio Code"])
            out = start_conversation(conn, "2026-11-20-a", "copy", cfg=cfg, runner=fake_runner)
            self.assertEqual(out.command, new_conversation_command(
                repo, conversation_prompt(cfg.new_conversation_prompt, task_md)))
            self.assertEqual(len(calls), 2)
            # 依頼とモデルを渡せば、雛形の代わりにそれで始める。パネル（vscode）はモデルを使わず、そう添える
            out = start_conversation(conn, "2026-11-20-a", "copy", cfg=cfg, prompt="@/x/plan.md を読んで", model="opus")
            self.assertEqual(out.command, new_conversation_command(repo, "@/x/plan.md を読んで", "opus"))
            out = start_conversation(conn, "2026-11-20-a", "vscode", cfg=cfg, runner=fake_runner, sleep=lambda s: None,
                                     prompt="読んで", model="opus")
            self.assertEqual(out.message, "VS Code で新しい会話を開きました" + NO_MODEL_IN_PANEL)
            self.assertNotIn("opus", " ".join(calls[-1]))
            self.assertFalse(start_conversation(conn, "2026-11-20-a", "copy", cfg=cfg, model="gpt").ok)
            del calls[2:]
            shutil.rmtree(repo)
            out = start_conversation(conn, "2026-11-20-a", "copy", cfg=cfg, runner=fake_runner)
            self.assertTrue(out.command.startswith("cd " + shlex.quote(task_dir)))
            self.assertEqual(start_conversation(conn, "nope", "copy", cfg=cfg).message, "台帳にないタスクです")
            self.assertFalse(start_conversation(conn, "2026-11-20-a", "fax", cfg=cfg).ok)
            out = start_conversation(conn, "2026-11-20-a", "terminal", cfg=cfg, runner=fake_runner)
            self.assertEqual(calls[-1][0], "osascript")
            self.assertEqual(out.message, "Terminal で新しい会話を始めました")
            shutil.rmtree(task_dir)
            out = start_conversation(conn, "2026-11-20-a", "copy", cfg=cfg)
            self.assertFalse(out.ok)
            self.assertIn("作業ディレクトリが見つかりません", out.message)


if __name__ == "__main__":
    unittest.main()
