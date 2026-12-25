"""task.md の「## サブタスク」の節の読み書き（ファイルは使わない）と、行に書かれた資料の見つけ方。"""
import unittest

from tsuzuki import subtasks as ST
from tsuzuki.tasks import parse_task_md

TEXT = """---
title: 検索の画面
stage: 実装
---
# 検索の画面

## 目的
材料で探せるようにする。

## サブタスク
- [x] 候補を比べる（research-search.md）
- [/] 画面の作りを決める
  - [x] 一覧の形
  - [ ] 並べ替え
  - [-] 絞り込みの保存
  design-search.md を見る
- [ ] 件数をそろえる
- [-] 古い画面を直す
- 箱のない行
* [X] 星の印
1. [ ] 番号の印

ここは文（どのサブタスクにも入れない）
  字下げしていても、文の後ろは入れない

## 現在地
- [ ] 現在地の箇条書きは、サブタスクではない
"""


class ParseTest(unittest.TestCase):
    def test_reads_states_texts_and_notes(self):
        subs = ST.parse_subtasks(TEXT)
        self.assertEqual([(s.index, s.state, s.text, s.boxed) for s in subs], [
            (0, "done", "候補を比べる（research-search.md）", True),
            (1, "doing", "画面の作りを決める", True),
            (2, "todo", "件数をそろえる", True),
            (3, "dropped", "古い画面を直す", True),
            (4, "todo", "箱のない行", False),
            (5, "done", "星の印", True),
            (6, "todo", "番号の印", True)])
        doing = subs[1]
        self.assertEqual(doing.notes, [("done", "一覧の形"), ("todo", "並べ替え"), ("dropped", "絞り込みの保存"),
                                       (None, "design-search.md を見る")])
        self.assertEqual(doing.steps, (1, 2))  # やめた手順は数えない
        self.assertEqual(subs[0].steps, (0, 0))
        self.assertEqual(TEXT.splitlines()[subs[2].line], "- [ ] 件数をそろえる")
        self.assertEqual(ST.progress(subs), (2, 6))  # やめたものは全部にも数えない

    def test_no_section_and_empty_section(self):
        self.assertEqual(ST.parse_subtasks("# 題\n\n## 目的\nx\n"), [])
        self.assertEqual(ST.parse_subtasks("## サブタスク\n\n## 現在地\n- [ ] x\n"), [])
        self.assertEqual(ST.parse_subtasks(""), [])
        self.assertEqual(ST.progress([]), (0, 0))

    def test_fences_frontmatter_and_bom(self):
        text = ("\ufeff---\ntitle: x\n---\n## サブタスク\n- [ ] 1つ目\n```\n## 現在地\n- [ ] 囲みの中\n```\n"
                "- [x] 2つ目\n")
        self.assertEqual([(s.text, s.state) for s in ST.parse_subtasks(text)], [("1つ目", "todo"), ("2つ目", "done")])
        # 見出し情報の中の「## サブタスク」は見出しではない
        self.assertEqual(ST.parse_subtasks("---\nnote: x\n## サブタスク\n- [ ] y\n---\n本文\n"), [])
        # 閉じていない見出し情報は、全体を本文として読む（parse_task_md と同じ）
        self.assertEqual(len(ST.parse_subtasks("---\ntitle: x\n## サブタスク\n- [ ] y\n")), 1)

    def test_nested_first_level_and_odd_marks(self):
        text = "## サブタスク\n  - [ ] 字下げした1段目\n   - [x] 1字の違いは同じ段\n      - [ ] 手順\n- [a] 知らない印\n- [ ]\n"
        subs = ST.parse_subtasks(text)
        self.assertEqual([(s.text, s.state) for s in subs], [("字下げした1段目", "todo"), ("1字の違いは同じ段", "done"),
                                                             ("知らない印", "todo")])
        self.assertEqual(subs[1].notes, [("todo", "手順")])
        # 箱は1文字だけ。リンクの [ ] は箱ではない
        link = ST.parse_subtasks("## サブタスク\n- [設計](design.md) を書く\n")[0]
        self.assertEqual((link.text, link.boxed), ("[設計](design.md) を書く", False))

    def test_section_ends_the_purpose_for_parse_task_md(self):
        # 台帳の欄（parse_task_md）には入れない。目的の節は、サブタスクの見出しで終わる
        sections = parse_task_md(TEXT).sections
        self.assertNotIn("サブタスク", sections)
        self.assertEqual(sections["目的"], "材料で探せるようにする。")


class SetStateTest(unittest.TestCase):
    def test_changes_only_the_box_of_that_line(self):
        out = ST.set_state(TEXT, 2, "doing", "件数をそろえる")
        self.assertEqual(out, TEXT.replace("- [ ] 件数をそろえる\n", "- [/] 件数をそろえる\n"))
        out = ST.set_state(TEXT, 1, "done", "画面の作りを決める")
        self.assertEqual(out, TEXT.replace("- [/] 画面の作りを決める\n", "- [x] 画面の作りを決める\n"))
        self.assertEqual(ST.set_state(TEXT, 3, "todo", "古い画面を直す"),
                         TEXT.replace("- [-] 古い画面を直す\n", "- [ ] 古い画面を直す\n"))
        self.assertEqual(ST.set_state(TEXT, 5, "dropped", "星の印"), TEXT.replace("* [X] 星の印\n", "* [-] 星の印\n"))
        self.assertEqual(ST.set_state(TEXT, 6, "done", "番号の印"), TEXT.replace("1. [ ] 番号の印\n", "1. [x] 番号の印\n"))

    def test_adds_a_box_to_a_plain_item(self):
        self.assertEqual(ST.set_state(TEXT, 4, "done", "箱のない行"),
                         TEXT.replace("- 箱のない行\n", "- [x] 箱のない行\n"))

    def test_keeps_bom_line_endings_and_trailing_spaces(self):
        text = "\ufeff# 題\r\n\r\n## サブタスク\r\n-  [ ]  二つの空白  \r\n- [x] 最後の行"
        self.assertEqual(ST.set_state(text, 0, "doing", "二つの空白"),
                         "\ufeff# 題\r\n\r\n## サブタスク\r\n-  [/]  二つの空白  \r\n- [x] 最後の行")
        self.assertEqual(ST.set_state(text, 1, "todo", "最後の行"),
                         "\ufeff# 題\r\n\r\n## サブタスク\r\n-  [ ]  二つの空白  \r\n- [ ] 最後の行")

    def test_refuses_a_changed_or_missing_line(self):
        for index, expect in ((2, "件数をそろえる（書き換えた）"), (9, "件数をそろえる"), (-1, "番号の印")):
            with self.subTest(index=index), self.assertRaises(ST.SubtaskMismatch):
                ST.set_state(TEXT, index, "done", expect)
        with self.assertRaises(ValueError):
            ST.set_state(TEXT, 2, "finished", "件数をそろえる")


class SetTextTest(unittest.TestCase):
    def test_changes_only_the_words_of_that_line(self):
        self.assertEqual(ST.set_text(TEXT, 1, "作りを決める", "画面の作りを決める"),
                         TEXT.replace("- [/] 画面の作りを決める\n", "- [/] 作りを決める\n"))
        self.assertEqual(ST.set_text(TEXT, 4, "箱はないまま", "箱のない行"), TEXT.replace("- 箱のない行\n", "- 箱はないまま\n"))
        self.assertEqual(ST.set_text(TEXT, 6, "番号", "番号の印"), TEXT.replace("1. [ ] 番号の印\n", "1. [ ] 番号\n"))
        text = "\ufeff## サブタスク\r\n-  [ ]  二つの空白  \r\n- [x] 最後"
        self.assertEqual(ST.set_text(text, 0, "空白", "二つの空白"), "\ufeff## サブタスク\r\n-  [ ]  空白  \r\n- [x] 最後")
        self.assertEqual(ST.set_text(text, 1, "[x] から始まる文", "最後"),
                         "\ufeff## サブタスク\r\n-  [ ]  二つの空白  \r\n- [x] [x] から始まる文")

    def test_refuses_a_changed_line_and_words_that_read_differently(self):
        with self.assertRaises(ST.SubtaskMismatch):
            ST.set_text(TEXT, 2, "x", "件数")
        for title in ("[x] 済みになってしまう", "[ ] 箱ができてしまう", "", "一行目\n- [ ] 二行目"):
            with self.subTest(title=title), self.assertRaises(ST.BadSubtaskText):
                ST.set_text(TEXT, 4, title, "箱のない行")


class RemoveTest(unittest.TestCase):
    def test_removes_only_that_line(self):
        self.assertEqual(ST.remove_subtask(TEXT, 2, "件数をそろえる"), TEXT.replace("- [ ] 件数をそろえる\n", ""))
        self.assertEqual(ST.remove_subtask("\ufeff## サブタスク\r\n- [ ] a\r\n- [ ] b", 1, "b"),
                         "\ufeff## サブタスク\r\n- [ ] a\r\n")
        self.assertEqual(ST.remove_subtask("## サブタスク\n- [ ] a\n\n## 現在地\n", 0, "a"), "## サブタスク\n\n## 現在地\n")

    def test_refuses_when_following_lines_would_be_left_behind(self):
        # 補足は、消した行の前のサブタスクの物に変わってしまう
        for index, expect in ((1, "画面の作りを決める"), (6, "番号の印")):
            with self.subTest(expect=expect), self.assertRaises(ST.SubtaskHasNotes):
                ST.remove_subtask(TEXT, index, expect)
        for rest in ("続きの行\n", "\n  ```\n  code\n  ```\n", "\t補足\n"):
            with self.subTest(rest=rest), self.assertRaises(ST.SubtaskHasNotes):
                ST.remove_subtask("## サブタスク\n- [ ] a\n- [ ] b\n" + rest, 1, "b")
        with self.assertRaises(ST.SubtaskMismatch):
            ST.remove_subtask(TEXT, 2, "件数")


class AddTest(unittest.TestCase):
    def test_appends_after_the_last_line_of_the_section(self):
        out = ST.add_subtask(TEXT, "新しいこと")
        self.assertIn("  字下げしていても、文の後ろは入れない\n- [ ] 新しいこと\n\n## 現在地\n", out)
        self.assertEqual([s.text for s in ST.parse_subtasks(out)][-2:], ["番号の印", "新しいこと"])
        simple = "## 目的\nx\n\n## サブタスク\n- [ ] 1つ目\n\n## 現在地\n"
        self.assertEqual(ST.add_subtask(simple, "2つ目"),
                         "## 目的\nx\n\n## サブタスク\n- [ ] 1つ目\n- [ ] 2つ目\n\n## 現在地\n")
        self.assertEqual([s.text for s in ST.parse_subtasks(ST.add_subtask(simple, "2つ目"))], ["1つ目", "2つ目"])

    def test_keeps_a_blank_line_before_the_next_heading(self):
        self.assertEqual(ST.add_subtask("## サブタスク\n- [ ] a\n## 現在地\n", "b"),
                         "## サブタスク\n- [ ] a\n- [ ] b\n\n## 現在地\n")
        self.assertEqual(ST.add_subtask("## サブタスク\n## 現在地\n", "b"), "## サブタスク\n- [ ] b\n\n## 現在地\n")
        self.assertEqual(ST.add_subtask("## サブタスク\n- [ ] a", "b"), "## サブタスク\n- [ ] a\n- [ ] b\n")

    def test_makes_the_section_after_the_purpose(self):
        text = "---\ntitle: x\n---\n# x\n\n## 目的\nやること\n\n## 現在地\nここ\n"
        self.assertEqual(ST.add_subtask(text, "a"),
                         "---\ntitle: x\n---\n# x\n\n## 目的\nやること\n\n## サブタスク\n- [ ] a\n\n## 現在地\nここ\n")
        # 目的がなければ現在地の前、それもなければ最初の ## の前、見出しがなければ終わり
        self.assertEqual(ST.add_subtask("# x\n\n## 現在地\nここ\n", "a"),
                         "# x\n\n## サブタスク\n- [ ] a\n\n## 現在地\nここ\n")
        self.assertEqual(ST.add_subtask("# x\n## 資料\n", "a"), "# x\n\n## サブタスク\n- [ ] a\n\n## 資料\n")
        self.assertEqual(ST.add_subtask("# x\n本文", "a"), "# x\n本文\n\n## サブタスク\n- [ ] a\n")
        self.assertEqual(ST.add_subtask("", "a"), "## サブタスク\n- [ ] a\n")
        # 目的が最後の節なら、終わりに足す
        self.assertEqual(ST.add_subtask("## 目的\nx\n", "a"), "## 目的\nx\n\n## サブタスク\n- [ ] a\n")

    def test_follows_crlf_and_keeps_bom(self):
        self.assertEqual(ST.add_subtask("\ufeff## 目的\r\nx\r\n\r\n## 現在地\r\n", "a"),
                         "\ufeff## 目的\r\nx\r\n\r\n## サブタスク\r\n- [ ] a\r\n\r\n## 現在地\r\n")


class ReferenceTest(unittest.TestCase):
    def test_links_and_at_paths(self):
        text = '[設計](design.md) と @research.md と @"a b.md" と [外](https://example.com/x.md) と [ ](#top)'
        self.assertEqual(ST.references(text), [(0, "design.md"), (18, "research.md"), (33, "a b.md")])
        self.assertEqual(ST.references("[山括弧](<docs/x.md>)"), [(0, "docs/x.md")])
        self.assertEqual(ST.references("[空白](<docs/x y.md>)"), [])  # 空白のあるパスは @"…" で書く
        self.assertEqual(ST.references("なし"), [])

    def test_mention_needs_a_boundary(self):
        for text, at in (("plan.md を読む", 0), ("（plan.md）", 1), ("plan.mdを読む", 0), ("最後に plan.md.", 4),
                         ("design-plan.md", -1), ("docs/plan.md", -1), ("plan.md.bak", -1), ("myplan.md", -1),
                         ("plan.md_old", -1), ("design-plan.md と plan.md", 17)):
            with self.subTest(text=text):
                self.assertEqual(ST.mention_at(text, "plan.md"), at)


if __name__ == "__main__":
    unittest.main()
