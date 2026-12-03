# pdm-orchestration-sample

AIエージェント（Claude Code / Codex 等）に開発チケットの進行を任せるときに、プロダクト側のリポジトリとは分離して持つ **PdMリポジトリ** の公開サンプルです。

Zenn連載の[第1回記事（1プロジェクトならSubagentでいい。複数チケットをPRの先まで回す「PdMリポジトリ」分離と暴走防止｜AI開発自動化実践 第1回）](https://zenn.dev/shotaw/articles/pdm-repo-separation-guardrails)と連動して、PdMリポジトリの分離構成・ワーカーの報告スキーマ・AIの暴走を防ぐガードレールスクリプト・ローカル質問受信箱（qinbox）を、外部アカウント（Jira / Slack 等）なしで手元で試せる構成に絞っています。Jiraのカンバン連動やSlackの承認通知といった会社固有の運用ルールは環境ごとに異なるため、「AIエージェントの暴走・空回りを止める仕組み」と「人の確認を捌く仕組み」を中心に抜き出しました。

実際の導入時は、自社で動いているワークフロー・承認フロー・利用ツール・組織体制に合わせてルールを洗い出し、最適化したうえで組み込むことを前提としています。

## ディレクトリ構成

```text
.
├── AGENTS.md                       # PdM役の共通指示（コードを書かず進行と停止判断に徹する）
├── CLAUDE.md                       # Claude Code 向けエントリ（AGENTS.md を参照）
├── rules/
│   ├── base.md                     # 基本原則（チケット同期・既定ゴール・ガードレール優先）
│   ├── guardrails.md               # 規模の予算、同一ステップ上限、全体ブレーカー、STOPスイッチ
│   ├── flow.md                     # ステップ1〜7の進行フローと機械的QA/人力QAの境界
│   └── escalation.md               # 人に上げる基準と質問JSONの形式
├── worker/
│   ├── CLAUDE.worker.md            # 1ステップ使い捨てワーカーへの共通指示
│   └── report.schema.json          # ワーカー終了時の報告形式（.pdm/result.json）
├── projects/
│   └── sample-app/
│       └── project.yaml            # 対象プロダクトの設定例（UIパス・テストパス・QA方針）
├── scripts/
│   ├── pdm-guard.py                # 停止条件・再試行上限・全体ブレーカーの確認
│   ├── pdm-queue.py                # プロジェクトのやることキュー管理 CLI（queue.json）
│   ├── scope_check.py              # git diff から製品/テスト/文書の変更行数を実測
│   ├── scope-check.sh              # scope_check.py のラッパー
│   ├── qinbox.py                   # 質問受信箱 CLI（画像必須チェック・回答記録・通知）
│   ├── qinbox-server.py            # ローカルWeb受信箱サーバ（127.0.0.1:8787、Python標準ライブラリのみ）
│   └── tests/
│       ├── test_guardrails.py      # pdm-guard.py / scope-check.sh の単体テスト
│       ├── test_pdm_queue.py       # pdm-queue.py の単体テスト
│       └── test_qinbox_sample.py   # qinbox の単体テスト
└── examples/
    ├── state/                      # 架空チケットの state 例（正常・上限停止・STOP）
    ├── worker-reports/             # report.schema.json 準拠の報告例
    ├── escalation/                 # 人へ判断を求めるときの質問JSON例
    └── qinbox/                     # qinbox デモ用の質問JSON・ダミー画面画像
```

## 5分で手元で試す（Python 3 + git + bash のみ）

外部パッケージは不要です。リポジトリのルートで以下を実行してください。

### 1. ガードレールの挙動を試す（`scripts/pdm-guard.py`）

正常進行中のチケット（`DEMO-101`・ステップ4）では `ok`（exit 0）を返します。

```bash
PDM_STATE_DIR=examples/state python3 scripts/pdm-guard.py sample-app DEMO-101 4
```

同一ステップで3回 dispatch 済みのチケット（`DEMO-102`・ステップ4）では、4回目に入る前に停止（exit 1）します。

```bash
PDM_STATE_DIR=examples/state python3 scripts/pdm-guard.py sample-app DEMO-102 4
```

`STOP` ファイルが置かれているプロジェクト（`sample-app-stopped`）では、ただちに停止（exit 1）します。

```bash
PDM_STATE_DIR=examples/state python3 scripts/pdm-guard.py sample-app-stopped
```

### 2. git 差分の実測を試す（`scripts/scope-check.sh`）

任意の git worktree（またはこのリポジトリ自身）に対して、`origin/main...HEAD` の変更を「製品コード / テスト / CI・スクリプト・文書」に分けて実測します。

```bash
bash scripts/scope-check.sh . origin/main --project sample-app
```

### 3. 質問受信箱（`qinbox`）をローカルブラウザで試す

Python 標準ライブラリだけで動くローカルWeb受信箱です。デモ用の質問カード（`DEMO-Q1`・ダミー画面スクショ付き）を登録してブラウザから回答できます。

```bash
# 1. デモ質問を登録（ダミー画像パスを絶対パスへ置換して流し込む）
sed "s|__SAMPLE_IMAGE_PATH__|$PWD/examples/qinbox/demo-filter-bar.png|" examples/qinbox/demo-ui-qa.json \
  | python3 scripts/qinbox.py add sample-app -

# 2. ローカル受信箱サーバを起動（別ターミナルで http://127.0.0.1:8787 を開く）
python3 scripts/qinbox-server.py
```

`herdr` が未導入の環境ではデモ通知モードとして動作し、ブラウザから回答すると `state/sample-app/questions/open/DEMO-Q1.json` へ保存されたうえで標準エラーへ通知メッセージが出力されます。

### 4. やることキュー（`scripts/pdm-queue.py`）を試す

PdM の「次にやること」を `state/<project>/queue.json` で管理する CLI です（優先度・期限・`ready` / `waiting_human` / `waiting_external` / `scheduled` 状態・声かけ上限を制御します）。

```bash
python3 scripts/pdm-queue.py sample-app add --title "DEMO-105 の QA 確認" --next "ステージング確認を依頼" --ticket DEMO-105 --priority 2
python3 scripts/pdm-queue.py sample-app list
python3 scripts/pdm-queue.py sample-app next
```

### 5. 単体テストを実行する

```bash
python3 -m unittest discover -s scripts/tests -v
```

## この公開サンプルに含めていないもの

実運用ではチケット管理ツール（Jira / Linear）、ワーカーのペイン起動基盤、Slack承認ボット、セッション自動リセットスクリプトと連携していますが、この公開サンプルでは外部アカウントなしで手元で試せる「ルール・契約・ガードレール・ローカル質問受信箱（qinbox）」に絞っています。

## AI開発の自動化・体制構築のご相談

自社の開発ワークフローに合わせたPdMリポジトリ・ガードレール・テスト多重化・体制構築のご相談や壁打ちは、以下からお気軽にご連絡ください。

- 問い合わせフォーム: [こちら](https://docs.google.com/forms/d/e/1FAIpQLSdjKL-i29G-DaH5lhqDbgqFEnKt2eoAxbvC5BbyjJm82ci66Q/viewform)
- X (旧Twitter): [@shotaw](https://x.com/shotaw)
