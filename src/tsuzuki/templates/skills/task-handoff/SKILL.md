---
name: task-handoff
description: 作業を区切る依頼（「引き継ぎを書いて」「今日はここまで」など）で使う。そのタスクの task.md の現在地・次の一手などを、この会話の内容で書き直す。
---

# 引き継ぐ

決まりは ~/tasks/README.md にある。まだ読んでいなければ先に読む。

1. この会話のタスクの task.md を読み直す。タスクは、下の「この会話のタスクを引く」の `task_md` で分かる。出てこなければ、`tsuzuki task list` の結果（tsuzuki が使えなければ ~/tasks の直下のフォルダー）を示して、本人に選んでもらう
2. `現在地`・`次の一手`・`待っていること` を、この会話の内容で書き直す。`決めたこと` は、新しく決めたことを足し、今も効いている決めごとだけにする（1行1件、目安7行。終わった作業の決めごとは消してよい）
3. 見出し情報の `stage` と `waiting` を今の状態に直し、`updated` を `date '+%Y-%m-%dT%H:%M'` の結果にする
4. この会話で作った、タスクのフォルダーの外の資料を `資料` に足す（`- <絶対パス> <説明>` の形で1行ずつ）
5. 書き換えた欄を、本人に短く示す

## 書き方

- 書き直す欄は、箇条書きで3〜7行にする。待っていることがなければ「なし」とだけ書く
- 現在地には、何が終わり、何が途中かを書く
- 次の一手の1行目には、次の会話の最初にすることを書く

## この会話のタスクを引く

Tsuzuki は、会話ごとのタスクを `~/.tsuzuki/session-tasks.json` に書き出している（会話の ID → `task`・`task_md`・`ticket`・`stage`・`updated`）。この会話の ID は `${CLAUDE_SESSION_ID}` で、次の1行でこの会話の項目を出せる。`""` と出たら、まだどのタスクにも結び付いていない。

```sh
python3 -c 'import json,os,sys; p=os.path.expanduser("~/.tsuzuki/session-tasks.json"); d=json.load(open(p)) if os.path.isfile(p) else {}; print(json.dumps(d.get(sys.argv[1], ""), ensure_ascii=False))' "${CLAUDE_SESSION_ID}"
```
