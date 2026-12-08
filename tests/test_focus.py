"""「窓へ移る」（focus.py）のテスト。ps の表と外のコマンドは偽物にする。"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tsuzuki import focus as F
from tsuzuki.config import Config
from tsuzuki.sources.live import LiveSession
from tsuzuki.vscode_ext import EXTENSION_ID, Editor, VSCodeTerminal
from tests.fixtures import sid

CODE = "/Applications/Visual Studio Code.app"
HELPER = CODE + "/Contents/Frameworks/Code Helper.app/Contents/MacOS/Code Helper"
TERMINAL = "/System/Applications/Utilities/Terminal.app"
PS = """\
    1     0 ??       /sbin/launchd
 1634     1 ??       /Applications/Visual Studio Code.app/Contents/MacOS/Code
 2410  1634 ??       {helper}
 2500  1634 ??       {plugin}
50649  2410 ttys005  /bin/zsh
51160 50649 ttys005  claude
52000  2500 ??       claude
  800     1 ??       /System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal
  801   800 ttys002  login
  802   801 ttys002  -zsh
  803   802 ttys002  claude
  900     1 ??       tmux
  901   900 ttys009  /bin/zsh
  902   901 ttys009  claude
  950     1 ??       /Applications/Ghostty.app/Contents/MacOS/ghostty
  951   950 ttys011  /bin/zsh
  952   951 ttys011  claude
not a row
""".format(helper=HELPER, plugin=CODE + "/Contents/Frameworks/Code Helper (Plugin).app/Contents/MacOS/Code Helper (Plugin)")


class Proc:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.returncode, self.stderr = stdout.encode("utf-8"), returncode, b""


def session(pid, cwd="/w/app", entrypoint="cli"):
    return LiveSession(pid, sid(1), cwd, "idle", entrypoint=entrypoint)


class HostTest(unittest.TestCase):

    def setUp(self):
        self.table = F.process_table(lambda args, **kw: Proc(PS))

    def test_table(self):
        self.assertEqual(self.table[51160], (50649, "ttys005", "claude"))
        self.assertEqual(self.table[2410][2], HELPER)  # 空白を含む実行ファイルもそのまま
        self.assertNotIn("not", str(self.table.keys()))

    def test_vscode_integrated_terminal(self):
        self.assertEqual(F.find_host(51160, self.table), F.Host(CODE, 50649, "ttys005"))

    def test_vscode_panel(self):
        host = F.find_host(52000, self.table)
        self.assertEqual((host.app, host.tty), (CODE, None))

    def test_terminal_app(self):
        self.assertEqual(F.find_host(803, self.table), F.Host(TERMINAL, 801, "ttys002"))

    def test_other_app_and_unknown(self):
        self.assertEqual(F.find_host(952, self.table).app, "/Applications/Ghostty.app")
        self.assertEqual(F.find_host(902, self.table), F.Host(None, None, "ttys009"))  # tmux の中
        self.assertEqual(F.find_host(4242, self.table), F.Host(None, None, None))
        loop = {10: (11, "??", "a"), 11: (10, "??", "b")}
        self.assertEqual(F.find_host(10, loop), F.Host(None, None, None))

    def test_app_bundle(self):
        self.assertEqual(F.app_bundle(HELPER), CODE)
        self.assertIsNone(F.app_bundle("claude"))
        self.assertIsNone(F.app_bundle("/usr/bin/login"))


class FocusCase(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.calls, self.slept = [], []
        self.cfg = Config()

    terminal_answer = "found"

    def runner(self, args, **kw):
        self.calls.append(args)
        if args[0] == "ps":
            return Proc(PS)
        return Proc(self.terminal_answer + "\n" if args[0] == "osascript" else "")

    def terminal(self, version="0.2.0", bundle=CODE):
        home = self.d / "home"
        ext = home / ".vscode" / "extensions" / ("%s-%s" % (EXTENSION_ID, version))
        ext.mkdir(parents=True)
        (ext / "package.json").write_text(json.dumps({"version": version}))
        return VSCodeTerminal(self.d / "requests", str(home), token=lambda n: "a" * 32,
                              editor=Editor("Visual Studio Code", bundle=bundle))

    def focus(self, s, terminal=None, workspace=None, editor=lambda b: b == CODE, exists=lambda p: True):
        table = F.process_table(self.runner)
        self.calls.clear()
        return F.focus_window(s, F.find_host(s.pid, table), cfg=self.cfg, terminal=terminal, workspace=workspace,
                              runner=self.runner, sleep=self.slept.append, exists=exists, editor=editor)


class FocusTest(FocusCase):

    def test_terminal_selects_the_tab_of_the_tty(self):
        out = self.focus(session(803))
        self.assertEqual((out.ok, out.message), (True, F.TERMINAL_DONE))
        (args,) = self.calls
        self.assertEqual(args[0], "osascript")
        self.assertEqual(args[-1], "ttys002")  # tty は引数で渡す（スクリプトの文に入れない）
        self.assertNotIn("ttys002", " ".join(args[:-1]))

    def test_terminal_without_the_tab_is_not_a_success(self):
        # タブが見つからなければ（スクリプトが missing を返す）、成功にしない（返事待ちを見たことにしない）
        self.terminal_answer = "missing"
        out = self.focus(session(803))
        self.assertEqual((out.ok, out.message), (False, F.TERMINAL_MISSING))

    def test_terminal_steps_refuse_odd_tty(self):
        with self.assertRaises(ValueError):
            F.terminal_steps('ttys1" & do shell script "x')

    def test_vscode_terminal_with_a_new_extension(self):
        terminal = self.terminal()
        out = self.focus(session(51160), terminal=terminal)
        self.assertEqual((out.ok, out.message), (True, "Visual Studio Code の窓を前に出しました"))
        self.assertEqual(self.calls, [["open", "-a", CODE, "/w/app"],
                                      ["open", "vscode://tsuzuki-local.terminal/focus?id=" + "a" * 32]])
        self.assertEqual(self.slept, [1.5])  # 窓が前に出てから URI を開く
        request = json.loads((self.d / "requests" / ("a" * 32 + ".json")).read_text())
        self.assertEqual(request, {"focus": [50649]})  # シェルの PID

    def test_vscode_without_the_new_extension_only_shows_the_window(self):
        for terminal in (None, self.terminal(version="0.1.2")):
            with self.subTest(terminal=terminal):
                out = self.focus(session(51160), terminal=terminal)
                self.assertTrue(out.ok)
                self.assertEqual(self.calls, [["open", "-a", CODE, "/w/app"]])

    def test_vscode_panel_does_not_pick_a_terminal(self):
        out = self.focus(session(52000, entrypoint="claude-vscode"), terminal=self.terminal())
        self.assertTrue(out.ok)
        self.assertEqual(self.calls, [["open", "-a", CODE, "/w/app"]])
        self.assertFalse((self.d / "requests").exists() and os.listdir(str(self.d / "requests")))

    def test_vscode_opens_the_task_workspace_when_inside_it(self):
        ws = self.d / "ws" / "bar.code-workspace"
        ws.parent.mkdir()
        ws.write_text("{}")
        out = self.focus(session(52000, cwd=str(self.d / "ws"), entrypoint="claude-vscode"), workspace=str(ws))
        self.assertTrue(out.ok)
        self.assertEqual(self.calls, [["open", "-a", CODE, str(ws)]])
        # ワークスペースの外で動いている会話は、その作業ディレクトリ
        self.focus(session(52000, cwd="/w/other", entrypoint="claude-vscode"), workspace=str(ws))
        self.assertEqual(self.calls, [["open", "-a", CODE, "/w/other"]])

    def test_vscode_missing_folder(self):
        out = self.focus(session(51160, cwd="/gone"), exists=lambda p: False)
        self.assertEqual((out.ok, out.message), (False, F.NO_FOLDER % "/gone"))
        self.assertEqual(self.calls, [])
        # 絶対パスでない作業ディレクトリ（「-」で始まる値など）は、open に渡さない
        out = self.focus(session(51160, cwd="-n"))
        self.assertEqual((out.ok, out.message), (False, F.NO_FOLDER % "-n"))
        self.assertEqual(self.calls, [])

    def test_failed_open_discards_the_request(self):
        terminal = self.terminal()

        def failing(args, **kw):
            self.calls.append(args)
            if args[0] == "ps":
                return Proc(PS)
            return Proc("", returncode=1 if args[1] != "-a" else 0)
        table = F.process_table(failing)
        out = F.focus_window(session(51160), F.find_host(51160, table), cfg=self.cfg, terminal=terminal,
                             runner=failing, sleep=lambda s: None, exists=lambda p: True,
                             editor=lambda b: b == CODE)
        self.assertFalse(out.ok)
        self.assertEqual(os.listdir(str(self.d / "requests")), [])

    def test_other_app_and_unknown(self):
        out = self.focus(session(952))
        self.assertEqual((out.ok, out.message), (True, "Ghostty を前に出しました（窓までは選べません）"))
        self.assertEqual(self.calls, [["open", "-a", "/Applications/Ghostty.app"]])
        out = self.focus(session(902))
        self.assertEqual((out.ok, out.message), (False, F.NO_APP))
        self.assertEqual(self.calls, [])


class FocusEntryTest(FocusCase):

    def test_not_live(self):
        out = F.focus(None, cfg=self.cfg, terminal=None, runner=self.runner)
        self.assertEqual((out.ok, out.message), (False, F.NOT_LIVE))
        out = F.focus(session(4242), cfg=self.cfg, terminal=None, runner=self.runner)  # ps にない
        self.assertEqual((out.ok, out.message), (False, F.NOT_LIVE))

    def test_ps_fails(self):
        def broken(args, **kw):
            raise subprocess.TimeoutExpired(args, 10)
        out = F.focus(session(803), cfg=self.cfg, terminal=None, runner=broken)
        self.assertFalse(out.ok)
        self.assertTrue(out.message.startswith("プロセスの一覧を読めませんでした"))

    def test_goes_through(self):
        out = F.focus(session(803), cfg=self.cfg, terminal=None, runner=self.runner)
        self.assertTrue(out.ok)
        self.assertEqual([c[0] for c in self.calls], ["ps", "osascript"])


if __name__ == "__main__":
    unittest.main()
