---
name: task-start
description: 新しいタスクを始める依頼（「タスクを始めて」「チケット123でタスクを作って」「チケットを作るところから」など）で使う。タスクのフォルダーと task.md を作り、目的を書く。
---

# タスクを始める

決まりは ~/tasks/README.md にある。まだ読んでいなければ先に読む。

1. 下の「この会話のタスクを引く」で、この会話がもうタスクに結び付いていないか確かめる。結び付いていれば、そのタスク（`task_md`）を本人に示し、新しく作るかを聞く
2. 題・短い名前・チケット番号・リポジトリを会話から決める。足りないものは本人に聞く。リポジトリは、作業ディレクトリが Git のリポジトリならそれにする
3. `tsuzuki task new <短い名前> --title <題> --ticket <番号> --repo <リポジトリの絶対パス>` で、フォルダーと task.md を作る（決まっていないものは付けない）。tsuzuki が使えなければ、README の形で自分で作る
4. チケットを作るところから始めるときは、文案を作り、本人に確かめてから作る（`gh` が使えれば `gh issue create`、使えなければ本人に作ってもらう）。番号を task.md の `ticket` に書く
5. task.md の `目的` に、やることと完了の条件を書く。チケットがあれば読んで、その要点を書く（`gh` が使えれば `gh issue view <番号>`、使えなければ本人に内容を聞く）
6. task.md の `サブタスク` に、目的を果たすまでのやることを `- [ ] やること` の形で1行ずつ書く（README の「サブタスクの書き方」）。まだ分からないところは、分かっている分だけでよい。見出しがなければ `目的` の後ろに足す
7. 最後に、次の会話に貼れるように `@<task.md の絶対パス>` を本人に示す（tsuzuki の出力の2行目）。パスに空白があれば `@"<絶対パス>"` と書く

## この会話のタスクを引く

Tsuzuki は、会話ごとのタスクを `~/.tsuzuki/session-tasks.json` に書き出している（会話の ID → `task`・`task_md`・`ticket`・`stage`・`updated`）。この会話の ID は `${CLAUDE_SESSION_ID}` で、次の1行でこの会話の項目を出せる。`""` と出たら、まだどのタスクにも結び付いていない。

```sh
python3 -c 'import json,os,sys; p=os.path.expanduser("~/.tsuzuki/session-tasks.json"); d=json.load(open(p)) if os.path.isfile(p) else {}; print(json.dumps(d.get(sys.argv[1], ""), ensure_ascii=False))' "${CLAUDE_SESSION_ID}"
```
