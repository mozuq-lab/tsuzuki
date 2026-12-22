---
name: session-recall
description: 過去の会話を思い出す依頼（「前にやった〇〇の会話は？」「あのとき何て決めた？」「〇〇を話した会話を探して」など）で使う。Tsuzuki の台帳を読むだけで探し、会話・ターン・タスクを示す。
allowed-tools: Bash(sqlite3 -readonly:*)
---

# 過去の会話を探す

Tsuzuki の台帳（`~/.tsuzuki/ledger.db`。環境変数 `TSUZUKI_HOME` があれば、その下の `ledger.db`）を、`sqlite3 -readonly` で読むだけで探す。台帳には書かない。ほかの道具（python や tsuzuki のコマンド）は使わない。SQL は必ず `<<'SQL'` のヒアドキュメントで渡す（語をシェルに解釈させない）。

1. 台帳に読むためのビュー（`recall_turns`・`recall_sessions`・`recall_tasks`）があるか確かめる。3 と出なければ「Tsuzuki を一度開いてください（台帳が古いか、まだありません）」とだけ伝えて、ここでやめる
2. 本人の言葉から、探す語を1〜3個選ぶ。3文字以上の語は全文検索（`messages_fts MATCH`）、2文字以下の語は `LIKE` で探す。全文検索の索引（`messages_fts`）がない台帳では、すべて `LIKE` で探す
3. 下の「探す」の形で、新しい順に20件まで出す（本文は1件200字まで）
4. 見つかった会話を、題・場所・日時・一致した文の要点で短く示す。タスクに結び付いていれば、そのタスクも示す。続きをしたいと言われたら、`cd <cwd> && claude --resume <会話の ID>` を示す
5. 見つからなければ、語を変えて1回だけ探し直す。それでもなければ、そう伝える

## ビューを確かめる

```sh
sqlite3 -readonly ~/.tsuzuki/ledger.db <<'SQL'
SELECT count(*) FROM sqlite_master WHERE type = 'view' AND name IN ('recall_turns', 'recall_sessions', 'recall_tasks');
SELECT count(*) FROM sqlite_master WHERE name = 'messages_fts';
SQL
```

1行目がビューの数（3 なら使える）、2行目が全文検索の索引の有無（1 ならある）。

台帳を開けないときに、エラーが `-wal`・`-shm` のファイルや「unable to open database file」を言っているときだけ、`file:` の形で `immutable=1` を付けて1回だけ開き直す（このときは、最後の更新の分が見えないことがある）。ほかのエラーでは開き直さない。

```sh
sqlite3 -readonly "file:$HOME/.tsuzuki/ledger.db?immutable=1" <<'SQL'
SELECT count(*) FROM sqlite_master WHERE type = 'view' AND name IN ('recall_turns', 'recall_sessions', 'recall_tasks');
SQL
```

## 探す

例は「引き継ぎ」（3文字以上なので全文検索）と「UI」（2文字なので LIKE）の両方を含むターン。語を入れ替えて使う。

- 全文検索の語は `"語"` の形で並べる（並べると両方を含む）。語の中の `"` は `""` に、`'` は `''` にする
- LIKE の語は `'%語%'` の形で、語の中の `%`・`_`・`\` の前に `\` を置き、`'` は `''` にする。語ごとに `AND t.text LIKE … ESCAPE '\'` を足す
- 発言者で絞るときは `AND t.role = 'user'`（本人）か `AND t.role = 'assistant'`（Claude）を足す

```sh
sqlite3 -readonly ~/.tsuzuki/ledger.db <<'SQL'
.headers on
.mode tabs
SELECT t.session_id, s.title, s.place, s.cwd, s.tasks, t.turn, t.ts, t.role,
       substr(replace(replace(t.text, char(13), ' '), char(10), ' '), 1, 200) AS text
FROM recall_turns t JOIN recall_sessions s ON s.id = t.session_id
WHERE t.id IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH '"引き継ぎ"')
  AND t.text LIKE '%UI%' ESCAPE '\'
ORDER BY t.ts DESC LIMIT 20;
SQL
```

全文検索の索引がないときは、`WHERE t.id IN (…)` の行を `WHERE t.text LIKE '%引き継ぎ%' ESCAPE '\'` にする。

## 会話とタスクを見る

会話の ID が分かったら、その会話の要約と最初と最後の依頼、結び付いたタスクを出す。

```sh
sqlite3 -readonly ~/.tsuzuki/ledger.db <<'SQL'
.headers on
.mode line
SELECT id, title, place, cwd, branch, started_at, ended_at, n_prompts, tasks,
       substr(recap, 1, 200) AS recap, substr(first_prompt, 1, 200) AS first_prompt,
       substr(last_prompt, 1, 200) AS last_prompt
FROM recall_sessions WHERE id = '00000000-0000-0000-0000-000000000000';
SQL
```

タスクの名前が分かったら（`tasks` の列。いくつかあれば `,` で区切ってある）、その現在地と次の一手を出す。

```sh
sqlite3 -readonly ~/.tsuzuki/ledger.db <<'SQL'
.headers on
.mode line
SELECT name, title, stage, ticket, task_md, updated, substr(now, 1, 200) AS now, substr(next, 1, 200) AS next
FROM recall_tasks WHERE name = '2026-01-01-example';
SQL
```
