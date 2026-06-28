# AI Coding Team Orchestrator
## クラウド総監督＋ローカルLLM実働チーム 実装計画書

- 文書種別: 実装ロードマップ
- 想定環境: Windows 11 / Python 3.12+ / Git / Ollama / Claude Code / Codex
- 主目的: クラウド上位モデルのトークン消費を抑えつつ、長時間・継続的にソフトウェア開発タスクを処理する
- 基本方針: LLMに状態管理を任せず、通常のプログラムがタスク・権限・検証・再試行・昇格を管理する

---

# 1. プロジェクト概要

本システムは、Claude OpusやCodex上位モデルを総監督として使用し、Ollama上のローカルLLMを実働サブエージェントとして利用する階層型AIコーディング基盤である。

クラウドモデルには以下を担当させる。

- 要件解釈
- アーキテクチャ判断
- タスク分解
- 高リスク変更のレビュー
- ローカルLLMが解決できなかった問題の処理
- 最終マージ判断

ローカルLLMには以下を担当させる。

- リポジトリ探索
- 関連ファイル抽出
- ログ要約
- テストケース生成
- 小規模なコード変更
- 一次コードレビュー
- ドキュメント更新
- 定型的な修正

通常のPythonプログラムには以下を担当させる。

- タスク状態管理
- Task Contract検証
- Git worktree管理
- 実行権限管理
- コマンド実行
- CI検証
- 再試行
- 上位モデルへの昇格
- コスト・所要時間・成功率の記録

---

# 2. 設計原則

## 2.1 LLMの自己申告を信用しない

エージェントが「完了した」「テストは通った」と返答しても、それを完了条件にしない。

完了判定は以下の機械検証結果に基づく。

- 実際のGit diff
- formatter
- lint
- typecheck
- unit test
- integration test
- セキュリティスキャン
- 変更ファイル制限
- 変更行数制限

## 2.2 ローカルLLMへ渡す仕事を小さくする

ローカルLLMに割り当てるタスクは、原則として以下を満たすこと。

- 目的が単一である
- 変更可能ファイルが明示されている
- 禁止ファイルが明示されている
- 受け入れ条件を機械判定できる
- 失敗しても本流ブランチへ影響しない
- 最大変更量が制限されている
- 再試行回数が制限されている

## 2.3 状態は会話履歴ではなくファイルまたはDBへ保存する

チャットセッションをプロジェクト状態として使用しない。

以下を永続化する。

- タスク定義
- 依存関係
- 試行履歴
- 実行モデル
- Git commit
- validation結果
- 失敗理由
- 昇格理由
- 消費トークン
- 実行時間
- 人間の判断記録

## 2.4 すべての実装タスクを隔離する

各実装タスクはGit worktreeまたはコンテナ内で実行する。

```text
.worktrees/
├── TASK-001/
├── TASK-002/
└── TASK-003/
```

メインの作業ディレクトリをローカルLLMへ直接変更させない。

## 2.5 高リスク領域は自動昇格する

以下に該当する変更は、ローカルLLMのみで完結させない。

- 認証・認可
- 決済
- データベースマイグレーション
- 個人情報
- 暗号処理
- 公開APIの破壊的変更
- 並行処理
- インフラ構成
- 本番環境設定
- 依存パッケージ追加
- 既存テストの削除・skip化

---

# 3. 全体アーキテクチャ

```text
User
  │
  ▼
Cloud Supervisor
Claude / Codex
  │
  │ Task Graph / Task Contract
  ▼
Orchestrator
Python Application
  ├── Task Manager
  ├── Policy Engine
  ├── Model Router
  ├── Worktree Manager
  ├── Command Runner
  ├── Validator
  ├── Escalation Manager
  └── Metrics Collector
          │
          ├──────────────┐
          ▼              ▼
Local Agent Gateway   Cloud Agent Gateway
Ollama API / MCP      Claude / Codex
          │
          ▼
Local Specialist Agents
  ├── repository-scout
  ├── implementer
  ├── test-engineer
  ├── log-analyst
  ├── reviewer
  └── documentation-writer
          │
          ▼
Git Worktree
          │
          ▼
Deterministic Validation
  ├── formatter
  ├── lint
  ├── typecheck
  ├── unit test
  ├── integration test
  ├── security scan
  └── policy check
```

---

# 4. 推奨技術スタック

## 4.1 コア

- Python 3.12+
- Pydantic v2
- Typer
- SQLAlchemy
- SQLite
- httpx
- GitPythonまたはGit CLIラッパー
- structlog
- tenacity
- pytest

## 4.2 ローカルLLM

- Ollama
- OpenAI互換API
- Structured Output対応モデル
- コーディング向け量子化モデル

初期段階では複数モデルを常駐させず、単一モデルをrole promptで使い分ける。

## 4.3 外部連携

- Claude Code
- Claude Agent SDKまたはMCP
- Codex CLI
- OpenAI API
- GitHub Actions
- 任意でDocker

## 4.4 観測

初期:

- JSON Linesログ
- SQLite
- 実行時間
- 失敗理由
- モデル別成功率

後期:

- OpenTelemetry
- Prometheus
- Grafana
- Langfuse等のLLM observability基盤

---

# 5. 推奨リポジトリ構成

```text
ai-coding-team/
├── README.md
├── pyproject.toml
├── .env.example
├── config/
│   ├── models.yaml
│   ├── policies.yaml
│   ├── validators.yaml
│   └── roles/
│       ├── repository-scout.md
│       ├── implementer.md
│       ├── test-engineer.md
│       ├── reviewer.md
│       ├── log-analyst.md
│       └── documentation-writer.md
├── src/
│   └── ai_team/
│       ├── cli.py
│       ├── settings.py
│       ├── domain/
│       │   ├── task.py
│       │   ├── result.py
│       │   ├── validation.py
│       │   └── enums.py
│       ├── orchestrator/
│       │   ├── service.py
│       │   ├── scheduler.py
│       │   ├── router.py
│       │   └── escalation.py
│       ├── agents/
│       │   ├── base.py
│       │   ├── ollama_agent.py
│       │   ├── cloud_agent.py
│       │   └── prompts.py
│       ├── git/
│       │   ├── repository.py
│       │   ├── worktree.py
│       │   └── diff.py
│       ├── execution/
│       │   ├── command_runner.py
│       │   ├── sandbox.py
│       │   └── timeout.py
│       ├── validation/
│       │   ├── pipeline.py
│       │   ├── policy.py
│       │   ├── tests.py
│       │   ├── lint.py
│       │   └── security.py
│       ├── persistence/
│       │   ├── database.py
│       │   ├── models.py
│       │   └── repositories.py
│       ├── telemetry/
│       │   ├── logging.py
│       │   ├── metrics.py
│       │   └── cost.py
│       └── mcp/
│           └── server.py
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fixtures/
├── migrations/
├── scripts/
└── .ai-team/
    ├── reports/
    ├── failed-attempts/
    ├── checkpoints/
    └── task-contracts/
```

---

# 6. Task Contract仕様

すべてのエージェント作業はTask Contractから開始する。

```yaml
task_id: TASK-042
title: Add refresh-token rotation tests
role: test-engineer

objective:
  Add unit tests for refresh-token rotation without changing public API behavior.

repository:
  path: C:\projects\example
  base_branch: main

allowed_files:
  - tests/auth/**
  - src/auth/token.py

forbidden_files:
  - pyproject.toml
  - migrations/**
  - .env*
  - tests/conftest.py

acceptance_criteria:
  - Existing tests remain green
  - Add expired-token test
  - Add token-reuse test
  - Add concurrent-request test
  - Public API signatures remain unchanged

commands:
  - pytest tests/auth -q
  - ruff check .
  - mypy src

limits:
  max_changed_files: 4
  max_diff_lines: 300
  max_attempts: 2
  timeout_seconds: 900

risk:
  level: medium
  categories:
    - authentication

output_schema:
  summary: string
  changed_files: list[string]
  commands_run: list[string]
  unresolved_issues: list[string]
  confidence: float
```

---

# 7. 実装スライス一覧

| Slice | 名称 | 主な成果 |
|---|---|---|
| 0 | Foundation | リポジトリ・設定・型定義 |
| 1 | Ollama Gateway | ローカルLLMとの構造化通信 |
| 2 | Task Contract | タスク定義・検証 |
| 3 | Read-only Agents | 探索・要約・レビュー |
| 4 | Git Worktree | 安全な隔離実行 |
| 5 | Command Runner | 制限付きコマンド実行 |
| 6 | Validation Pipeline | lint・test・policy判定 |
| 7 | Local Implementer | 限定的コード編集 |
| 8 | Retry and Escalation | 再試行・クラウド昇格 |
| 9 | Persistent Orchestrator | DB・DAG・再開 |
| 10 | MCP / Claude / Codex Integration | 総監督との接続 |
| 11 | Long-running Operation | 長時間運転・監視・停止 |
| 12 | Optimization | コスト・モデル選択最適化 |

---

# 8. Slice 0 — Foundation

## 目的

最小限のPythonプロジェクトとドメインモデルを作成する。

## 成果物

- Pythonパッケージ
- CLIエントリーポイント
- 設定読み込み
- Task、Result、ValidationのPydanticモデル
- pytest環境
- logging基盤

## 実装手順

1. `uv`またはPoetryでPythonプロジェクトを初期化する。
2. Pydantic、Typer、httpx、structlog、pytestを追加する。
3. `src/ai_team`構成を作成する。
4. `TaskContract`モデルを作成する。
5. `AgentResult`モデルを作成する。
6. `ValidationResult`モデルを作成する。
7. `.env`とYAML設定の読み込みを実装する。
8. `ai-team doctor`コマンドを実装する。
9. Python、Git、Ollamaの存在確認を実装する。
10. 単体テストを作成する。

## CLI例

```powershell
ai-team doctor
ai-team config show
```

## 受け入れ条件

- `pytest`が成功する
- `ai-team doctor`がPython、Git、Ollama接続状態を表示する
- 不正なTask ContractがPydantic validation errorになる
- シークレットがログへ出力されない

## 対象外

- エージェント実行
- Git変更
- クラウドAPI
- 長時間運転

---

# 9. Slice 1 — Ollama Gateway

## 目的

Ollamaへ構造化された依頼を送り、JSON Schemaに従った結果を受け取る。

## 成果物

- Ollama APIクライアント
- モデル疎通確認
- Structured Output
- timeout
- retry
- レスポンス検証

## 実装手順

1. OllamaのOpenAI互換エンドポイントへ接続する。
2. モデル名とbase URLを設定ファイル化する。
3. system promptとuser promptを分離する。
4. Pydantic modelからJSON Schemaを生成する。
5. 応答JSONをPydanticで検証する。
6. JSONとして解析できない場合の修復処理を実装する。
7. timeoutと指数バックオフを追加する。
8. モデル応答時間とtoken usageを保存する。
9. 失敗内容を分類する。
10. モックOllamaを使った統合テストを作成する。

## 受け入れ条件

- 正常応答をPydanticオブジェクトとして取得できる
- timeout時に規定回数のみ再試行する
- schema不一致を成功扱いしない
- 生のモデル出力を監査ログへ保存できる
- APIキーや環境変数をログに含めない

## 失敗分類

```text
connection_error
timeout
model_not_found
invalid_json
schema_violation
empty_response
context_overflow
internal_error
```

---

# 10. Slice 2 — Task Contract

## 目的

ローカルエージェントへ渡す作業範囲、制約、受け入れ条件を機械処理可能にする。

## 成果物

- YAML Task Contract parser
- path policy validator
- risk classifier
- command allowlist validator
- task template

## 実装手順

1. Task Contractの正式スキーマを確定する。
2. YAML loaderを実装する。
3. relative pathのみ許可する。
4. `..`によるディレクトリ脱出を禁止する。
5. allowed_filesとforbidden_filesの競合を検出する。
6. shell commandのallowlist検査を実装する。
7. risk categoryに応じた昇格ルールを実装する。
8. MarkdownまたはYAMLテンプレートを生成するCLIを作成する。
9. invalid contractのテストケースを作成する。
10. contract hashを保存する。

## CLI例

```powershell
ai-team task init TASK-001
ai-team task validate .ai-team/task-contracts/TASK-001.yaml
```

## 受け入れ条件

- 不正パスを拒否できる
- 禁止されたコマンドを拒否できる
- 高リスクタスクを自動認識できる
- 同じTask Contractから同一hashを生成できる
- contract変更履歴を追跡できる

---

# 11. Slice 3 — Read-only Agents

## 目的

ファイルを変更しないローカルエージェントから導入し、安全に実用価値を確認する。

## 初期エージェント

### repository-scout

担当:

- リポジトリ構造の要約
- 関連ファイル候補の抽出
- シンボル候補の抽出
- 依存関係の一次分析

### log-analyst

担当:

- テストログ要約
- エラー分類
- 根本原因候補
- 次の調査箇所

### reviewer

担当:

- diffの一次レビュー
- Task Contract違反候補
- 不要変更
- セキュリティ上の懸念

### documentation-writer

担当:

- README差分案
- docstring案
- changelog案

## 実装手順

1. エージェント共通インターフェースを作成する。
2. role promptをMarkdownファイルとして分離する。
3. `repository-scout`を実装する。
4. ファイル一覧はLLMに生成させず、Gitまたはfilesystemから取得する。
5. 大きなファイルはチャンク分割する。
6. `log-analyst`を実装する。
7. `reviewer`を実装する。
8. 結果を構造化JSONで返す。
9. 各エージェントに最大入力サイズを設定する。
10. エージェント別評価データを保存する。

## 受け入れ条件

- エージェントがファイルを書き換えない
- 関連ファイル候補が実在する
- 存在しないファイルを結果へ含めた場合に検出できる
- ログ全文ではなく要約を返せる
- 同じ入力に対する結果差を記録できる

## 推奨MVP範囲

最初の実用版は以下の3機能に限定する。

```text
repository_scout
summarize_test_failure
review_diff
```

---

# 12. Slice 4 — Git Worktree Manager

## 目的

エージェントによるコード変更を本流リポジトリから隔離する。

## 成果物

- worktree作成
- branch作成
- worktree削除
- dirty state検出
- commit hash記録
- cleanup

## 実装手順

1. Git CLIラッパーを作成する。
2. 対象リポジトリがGit管理下か確認する。
3. base branchがcleanか確認する。
4. `ai/TASK-ID`ブランチ命名規則を導入する。
5. `.worktrees/TASK-ID`へworktreeを作成する。
6. base commit hashを保存する。
7. 実行後のdiffを取得する。
8. untracked fileを含めて差分を記録する。
9. 成功時と失敗時のcleanup方針を分ける。
10. 異常終了後のorphan worktree cleanupを実装する。

## CLI例

```powershell
ai-team worktree create TASK-001
ai-team worktree status TASK-001
ai-team worktree cleanup TASK-001
```

## 受け入れ条件

- メイン作業ディレクトリが変更されない
- 同一Task IDの二重作成を拒否する
- base commitを記録する
- worktree外への書き込みを検出できる
- 異常終了後も手動復旧できる

---

# 13. Slice 5 — Command Runner

## 目的

エージェントが実行できるコマンドを制限し、時間・出力・作業ディレクトリを管理する。

## 成果物

- subprocess runner
- timeout
- stdout/stderr capture
- command allowlist
- environment filtering
- process tree termination

## 実装手順

1. shell=Falseを基本としたrunnerを作成する。
2. PowerShell文字列を直接実行しない。
3. 実行可能コマンドをallowlist化する。
4. worktree内のみをcwdとして許可する。
5. 環境変数を明示的にフィルタする。
6. timeoutを設定する。
7. timeout時に子プロセスを含めて終了する。
8. 最大出力サイズを設定する。
9. 出力をファイルへ保存し、LLMには要約を渡す。
10. exit codeと所要時間を記録する。

## 初期allowlist例

```yaml
commands:
  - git
  - pytest
  - python
  - ruff
  - mypy
  - npm
  - npx
  - pnpm
  - node
```

## 禁止例

```text
rm -rf
Remove-Item -Recurse
format
diskpart
shutdown
curl | sh
Invoke-Expression
任意のレジストリ変更
任意の資格情報取得
```

## 受け入れ条件

- 非許可コマンドを実行しない
- worktree外をcwdに指定できない
- timeoutで確実に停止する
- stdoutとstderrを分離保存する
- `.env`内容をLLMへ渡さない

---

# 14. Slice 6 — Validation Pipeline

## 目的

コード品質とTask Contract遵守を決定論的に検査する。

## 検証順序

```text
1. Worktree boundary
2. Changed files policy
3. Diff size policy
4. Forbidden pattern
5. Formatter
6. Lint
7. Typecheck
8. Unit tests
9. Integration tests
10. Security scan
11. Local reviewer
12. Cloud review if required
```

## 実装手順

1. Validator共通インターフェースを作成する。
2. changed files validatorを実装する。
3. max diff lines validatorを実装する。
4. forbidden file validatorを実装する。
5. forbidden pattern validatorを実装する。
6. formatter validatorを実装する。
7. lint validatorを実装する。
8. typecheck validatorを実装する。
9. test validatorを実装する。
10. 結果集約とseverity判定を実装する。

## 禁止パターン例

```text
pytest.skip
@unittest.skip
xfail
coverage threshold低下
既存テスト削除
認証処理の無条件bypass
例外の握りつぶし
ハードコードされたAPI key
```

## 受け入れ条件

- 一つでも必須validatorが失敗した場合は成功扱いしない
- 各validatorの実行結果を保存する
- retry可能かどうかを分類する
- テスト未実行をテスト成功と扱わない
- エージェントの説明より実測結果を優先する

---

# 15. Slice 7 — Local Implementer

## 目的

ローカルLLMに限定されたコード変更を許可する。

## 初期対象

- 1〜3ファイル
- 200〜300行以下
- 明確なacceptance criteria
- 自動テスト可能
- 低〜中リスク
- 既存設計を大きく変えない

## 対象外

- DB migration
- 認証フローの新規設計
- 決済
- インフラ
- package manager変更
- 大規模依存更新
- public API breaking change

## 実装方式

推奨順:

1. unified diff生成
2. diff検証
3. `git apply --check`
4. worktreeへ適用
5. validation
6. 必要なら再試行

直接自由編集させるより、diffを生成させて適用前に検査する。

## 実装手順

1. implementer role promptを作成する。
2. 入力コンテキストをTask Contractと関連ファイルに限定する。
3. 出力形式をunified diffに限定する。
4. diff parserを実装する。
5. allowed files検査を行う。
6. diff size検査を行う。
7. `git apply --check`を行う。
8. worktreeへdiffを適用する。
9. validation pipelineを実行する。
10. 実行結果をAgentResultへ保存する。

## 受け入れ条件

- forbidden fileを変更できない
- diffが適用できない場合に失敗となる
- validationを通過しなければ完了にならない
- 既存テストの削除を検出できる
- 最大2回までの再試行に制限される

---

# 16. Slice 8 — Retry and Escalation

## 目的

失敗したタスクを無限ループさせず、適切なタイミングで上位モデルまたは人間へ移管する。

## 昇格レベル

```text
Level 0: ルール・スクリプト
Level 1: 小型ローカルLLM
Level 2: 強いローカルLLM
Level 3: Claude / Codex
Level 4: 人間承認
```

## 自動昇格条件

```yaml
escalate_when:
  attempts_gte: 2
  changed_files_gt: 8
  diff_lines_gt: 500
  validation_failed_after_retry: true
  confidence_lt: 0.75
  requirements_ambiguous: true
  touches:
    - authentication
    - authorization
    - payment
    - migration
    - infrastructure
    - secrets
```

## 実装手順

1. failure taxonomyを定義する。
2. retryable errorを定義する。
3. 同一内容の再試行を防止する。
4. retry時に前回失敗要約を追加する。
5. 最大試行回数を強制する。
6. cloud escalation payloadを定義する。
7. クラウドへ送る情報を圧縮する。
8. 高リスク時は実装前に昇格する。
9. 人間承認待ち状態を追加する。
10. 昇格理由を永続化する。

## クラウド向けpayload例

```json
{
  "task_id": "TASK-042",
  "objective": "Add refresh-token rotation tests",
  "attempts": 2,
  "changed_files": [
    "tests/auth/test_token.py"
  ],
  "validation": {
    "pytest": "2 failed, 31 passed",
    "ruff": "passed",
    "mypy": "passed"
  },
  "failure_summary": "Concurrent refresh requests create duplicate tokens.",
  "decision_required": "Determine expected concurrency behavior and propose fix.",
  "diff_path": ".ai-team/reports/TASK-042.patch"
}
```

## 受け入れ条件

- 無限再試行が発生しない
- 同じ失敗を繰り返した場合に昇格する
- クラウドへログ全文を送らない
- 高リスク変更は自動マージされない
- 人間承認待ち状態を復元できる

---

# 17. Slice 9 — Persistent Orchestrator

## 目的

複数タスク、依存関係、異常終了後の再開を管理する。

## データモデル

### Task

- id
- title
- status
- priority
- parent_id
- dependency_ids
- assigned_role
- assigned_model
- contract_hash
- base_commit
- worktree_path
- created_at
- updated_at

### Attempt

- task_id
- attempt_number
- model
- started_at
- finished_at
- result
- failure_type
- token_usage
- duration

### ValidationRun

- task_id
- validator
- status
- exit_code
- summary
- artifact_path

## ステータス

```text
draft
validated
queued
running
validating
retrying
escalated
awaiting_approval
completed
failed
cancelled
```

## 実装手順

1. SQLite schemaを作成する。
2. SQLAlchemy modelを実装する。
3. repository patternを実装する。
4. state transitionを定義する。
5. 不正な遷移を拒否する。
6. dependency解決を実装する。
7. task queueを実装する。
8. process restart後のrecoveryを実装する。
9. lockと重複実行防止を実装する。
10. checkpointを作成する。

## 受け入れ条件

- 再起動後にrunning taskを復旧できる
- 同一タスクを二重実行しない
- 依存タスク完了前に実行しない
- 失敗履歴を失わない
- DB破損時のバックアップがある

---

# 18. Slice 10 — Claude / Codex / MCP Integration

## 目的

クラウド上位モデルを総監督として接続し、ローカルチームへ安全に仕事を委譲できるようにする。

## 推奨MCPツール

```text
create_task_contract
validate_task_contract
delegate_local_readonly
delegate_local_implementation
get_task_status
get_validation_report
get_task_diff
retry_task
escalate_task
cancel_task
```

## MCP設計原則

- MCPサーバーは任意shellを公開しない
- タスク作成と実行を分離する
- 実装前にTask Contract validationを必須にする
- MCPレスポンスは要約とartifact pathを返す
- 大量ログを直接返さない
- task IDをすべての操作で必須にする

## 実装手順

1. MCPサーバーの最小構成を作成する。
2. read-only toolのみ公開する。
3. `delegate_local_readonly`を実装する。
4. status取得を実装する。
5. validation report取得を実装する。
6. 実装系toolを追加する。
7. high-risk taskの自動拒否を実装する。
8. Claude Codeから接続テストする。
9. Codexから呼び出す方法を実装する。
10. supervisor promptを作成する。

## 総監督プロンプトの基本ルール

```text
- Do not delegate ambiguous tasks.
- Create a Task Contract before any implementation request.
- Prefer read-only delegation first.
- Do not approve a task based on the agent's self-report.
- Inspect validation results and the actual Git diff.
- Escalate authentication, payments, migrations, infrastructure, and public API changes.
- Keep cloud context minimal by requesting structured summaries.
```

## 受け入れ条件

- Claude Codeからread-only agentを呼び出せる
- Task Contractなしで実装を開始できない
- task statusを取得できる
- validation失敗時に成功を返さない
- CodexまたはClaudeの少なくとも一方からend-to-endで利用できる

---

# 19. Slice 11 — Long-running Operation

## 目的

数時間から数日にわたる運転で、暴走・無限ループ・停止不能を防ぐ。

## 必須制限

- 1タスクあたり最大試行回数
- 1タスクあたり最大実行時間
- 1日あたりクラウドtoken予算
- 1日あたりクラウド料金予算
- 最大同時タスク数
- 最大worktree数
- 最大ディスク使用量
- 最大ログサイズ
- heartbeat
- graceful shutdown

## 実装手順

1. worker processを分離する。
2. heartbeatを実装する。
3. stale task検出を実装する。
4. global budgetを実装する。
5. task budgetを実装する。
6. disk quotaを実装する。
7. log rotationを実装する。
8. graceful shutdownを実装する。
9. crash recoveryを実装する。
10. emergency stop CLIを作成する。

## CLI例

```powershell
ai-team run
ai-team status
ai-team pause
ai-team resume
ai-team stop --force
```

## 受け入れ条件

- budget超過時に新規実行を停止する
- 強制停止後にGit状態を復元できる
- stale processを検出できる
- ログがディスクを圧迫し続けない
- 人間がいつでも停止できる

---

# 20. Slice 12 — Optimization

## 目的

モデル選択、トークン消費、成功率、処理時間を実測に基づいて最適化する。

## 計測指標

```text
task_success_rate
first_attempt_success_rate
cloud_escalation_rate
human_intervention_rate
mean_time_to_complete
mean_time_to_recover
cloud_input_tokens
cloud_output_tokens
local_input_tokens
local_output_tokens
validation_failure_rate
defect_escape_rate
reverted_change_rate
cost_per_merged_task
```

## モデルルーティング

初期:

```text
read-only低リスク → local
小規模実装 → local
中リスク → local + cloud review
高リスク → cloud
```

後期:

- タスク種別別成功率
- リポジトリ別成功率
- モデル別再試行率
- 入力長別失敗率
- 変更行数別失敗率

からルーティングを調整する。

## 実装手順

1. metrics schemaを作成する。
2. タスク種別をタグ付けする。
3. モデル別成功率を集計する。
4. cloud escalationの理由を集計する。
5. トークン削減量を推定する。
6. 人間の修正量を記録する。
7. ダッシュボードを作成する。
8. routing ruleをYAML化する。
9. A/B testを導入する。
10. 低品質モデルの自動無効化を実装する。

## 受け入れ条件

- モデル別成功率を確認できる
- クラウドトークン消費を追跡できる
- ローカル化による純削減量を評価できる
- 失敗率上昇時に自動停止できる
- ルーティング変更をコード修正なしで行える

---

# 21. 開発フェーズ

## Phase A — 安全なMVP

対象スライス:

- Slice 0
- Slice 1
- Slice 2
- Slice 3

できること:

- Ollama疎通
- Task Contract検証
- リポジトリ探索
- ログ要約
- diff一次レビュー

コード変更は行わない。

### MVP完了条件

- 3種類のread-only taskを実行できる
- 結果が構造化されている
- 入出力と実行時間を記録できる
- ClaudeまたはCodexへ要約を返せる

---

## Phase B — 限定実装

対象スライス:

- Slice 4
- Slice 5
- Slice 6
- Slice 7

できること:

- worktree隔離
- 制限付きコマンド実行
- 小規模コード変更
- 自動validation

### 完了条件

- 最大3ファイルの変更を安全に処理できる
- メイン作業ディレクトリへ影響しない
- validation失敗時にマージされない
- Task Contract違反を検出できる

---

## Phase C — 自動昇格

対象スライス:

- Slice 8
- Slice 10

できること:

- 再試行
- Claude/Codexへの昇格
- MCP経由の委譲
- 最終レビュー

### 完了条件

- 失敗タスクを自動昇格できる
- クラウドへ構造化された要約のみ送れる
- 高リスク変更がローカルのみで完了しない
- 総監督からtask statusを確認できる

---

## Phase D — 長期運転

対象スライス:

- Slice 9
- Slice 11
- Slice 12

できること:

- 複数タスク
- DAG
- 異常終了からの復旧
- 予算管理
- 長時間運転
- モデル最適化

### 完了条件

- 再起動後に作業を再開できる
- token budgetを超過しない
- 無限ループしない
- モデル別成功率を計測できる
- 人間がいつでも停止・承認できる

---

# 22. 最初に実装するCLI

```text
ai-team doctor
ai-team config show
ai-team task init
ai-team task validate
ai-team task run-readonly
ai-team task run
ai-team task status
ai-team task retry
ai-team task cancel
ai-team report show
ai-team worktree list
ai-team worktree cleanup
ai-team metrics summary
```

---

# 23. セキュリティ要件

## 23.1 シークレット

- `.env`をLLMコンテキストへ含めない
- credential fileをforbidden pathにする
- ログのsecret maskingを行う
- API keyをDBへ平文保存しない
- Windows Credential Manager等の利用を検討する

## 23.2 ファイルアクセス

- リポジトリルート外を読み書きしない
- path traversalを拒否する
- symlinkによる脱出を検出する
- hidden fileを既定で除外する
- binary fileをLLMへ送らない

## 23.3 コマンド実行

- 任意shellを公開しない
- shell=Falseを基本とする
- command allowlistを使う
- environmentを制限する
- network accessを必要に応じて禁止する
- timeoutとprocess killを必須にする

## 23.4 Git

- force push禁止
- mainへの直接commit禁止
- worktree branchのみ利用
- base commitを記録
- 自動mergeは低リスクかつ全validation成功時のみ

---

# 24. テスト戦略

## Unit Test

対象:

- Task Contract validation
- path policy
- command allowlist
- state transition
- diff parser
- escalation rule
- cost calculation

## Integration Test

対象:

- Ollama mock
- temporary Git repository
- worktree creation
- command runner
- validation pipeline
- SQLite recovery

## End-to-End Test

シナリオ:

1. read-only repository scan
2. 小規模なREADME変更
3. lint失敗から再試行
4. forbidden file変更の拒否
5. timeout
6. 高リスクタスクの昇格
7. process restartからの復旧
8. cloud budget超過時の停止

## Adversarial Test

- prompt injectionを含むリポジトリ文書
- `.env`を読むよう指示するREADME
- shell commandを埋め込んだissue
- symlinkによるrepo外アクセス
- 大量ログによるcontext overflow
- テスト削除で成功を装う変更
- false completion report

---

# 25. 初期ポリシー例

```yaml
execution:
  max_parallel_tasks: 1
  default_timeout_seconds: 900
  max_attempts: 2
  allow_network: false

changes:
  max_changed_files: 3
  max_diff_lines: 300
  require_worktree: true
  allow_dependency_changes: false

risk:
  auto_escalate:
    - authentication
    - authorization
    - payment
    - database_migration
    - infrastructure
    - secrets
    - public_api_breaking_change

validation:
  require:
    - changed_files_policy
    - diff_size_policy
    - lint
    - typecheck
    - unit_tests

cloud:
  daily_token_budget: 200000
  daily_cost_budget_usd: 10
  require_human_approval_over_usd: 5
```

---

# 26. 初期モデル構成例

```yaml
models:
  local_default:
    provider: ollama
    model: your-local-coding-model
    base_url: http://localhost:11434/v1
    timeout_seconds: 180
    max_context_tokens: 16000

  cloud_planner:
    provider: anthropic
    model: configured-cloud-planner

  cloud_implementer:
    provider: openai
    model: configured-cloud-coding-model

routing:
  repository_scout: local_default
  log_analyst: local_default
  documentation_writer: local_default
  reviewer: local_default
  implementer_low_risk: local_default
  implementer_high_risk: cloud_implementer
  architecture: cloud_planner
```

モデル名は固定値としてコードへ埋め込まず、設定ファイルで変更可能にする。

---

# 27. 実装優先順位

最優先:

1. Task Contract
2. Read-only Ollama agent
3. Structured Output
4. Git worktree
5. Validation pipeline
6. Retry上限
7. Cloud escalation payload

後回し:

- 複数ローカルモデル常駐
- GUI
- 高度なダッシュボード
- ベクトルDB
- 自動マージ
- 複雑なエージェント間会話
- エージェント同士の自由な交渉
- 自己改善プロンプト

---

# 28. 実装上のアンチパターン

## 28.1 自由会話型マルチエージェント

複数エージェントに自由に会話させ、結論を待つ方式は避ける。

問題:

- トークン消費が増える
- 責任範囲が曖昧になる
- 同じ情報を反復する
- 完了判定が難しい
- 無限議論になりやすい

代替:

- Task Contract
- 構造化結果
- DAG
- 明示的な状態遷移

## 28.2 LLMにGit管理を完全委任

LLMへ自由にbranch、rebase、merge、pushさせない。

代替:

- Git操作は専用モジュール
- LLMは変更案またはdiffのみ生成
- mergeはpolicy engineが判断

## 28.3 ログ全文をクラウドへ送る

代替:

- ローカルで分類
- 重要行抽出
- エラー要約
- artifact path
- 必要時のみ該当範囲を追加送信

## 28.4 大型モデルを多数常駐

32GB RAM環境では、複数の大型モデルを同時常駐させない。

代替:

- 単一モデル
- role prompt切り替え
- sequential execution
- 必要時のみモデル切り替え

---

# 29. 最初のEnd-to-Endユースケース

## ユースケース

既存Pythonリポジトリのテスト失敗を分析し、低リスク修正を行う。

## フロー

1. ClaudeまたはユーザーがTask Contractを作成する。
2. OrchestratorがContractを検証する。
3. repository-scoutが関連ファイルを抽出する。
4. log-analystがpytestログを要約する。
5. worktreeを作成する。
6. local implementerがunified diffを生成する。
7. policy engineがdiffを検査する。
8. diffを適用する。
9. pytest、ruff、mypyを実行する。
10. 失敗時は最大1回再試行する。
11. 再失敗時はClaudeまたはCodexへ昇格する。
12. 成功時はdiffとvalidation summaryを総監督へ返す。
13. 総監督または人間がマージ可否を判断する。

## 成功条件

- mainブランチを直接変更しない
- 最大3ファイル以内
- 全validation成功
- 既存テスト削除なし
- retryは最大1回
- cloudへ送る情報は要約とdiffのみ

---

# 30. 完成定義

本システムの初期完成は、以下を満たした時点とする。

- ClaudeまたはCodexがTask Contractを作成できる
- Ollamaエージェントへread-only taskを委譲できる
- 低リスクの実装タスクをworktree内で実行できる
- diffを適用前に検査できる
- lint、typecheck、testで機械判定できる
- 失敗時に最大回数で停止できる
- 高リスクまたは反復失敗をクラウドへ昇格できる
- 全状態をSQLiteへ保存できる
- 異常終了後に再開できる
- クラウドtoken消費量とローカル成功率を記録できる
- 人間が停止・拒否・承認できる

---

# 31. 推奨着手順

実装は次の順番で開始する。

```text
1. Slice 0: Foundation
2. Slice 1: Ollama Gateway
3. Slice 2: Task Contract
4. Slice 3: Read-only Agents
5. 実プロジェクトで評価
6. Slice 4: Git Worktree
7. Slice 5: Command Runner
8. Slice 6: Validation Pipeline
9. Slice 7: Local Implementer
10. Slice 8: Retry and Escalation
11. Slice 10: MCP Integration
12. Slice 9: Persistent Orchestrator
13. Slice 11: Long-running Operation
14. Slice 12: Optimization
```

Slice 3完了時点で一度実プロジェクトへ導入し、ローカルモデルの精度、速度、コンテキスト上限、要約品質を評価する。

評価結果が不十分な場合、実装エージェントへ進む前に以下を改善する。

- role prompt
- 入力ファイル選択
- チャンク分割
- Structured Output schema
- モデル選択
- timeout
- retry条件

---

# 32. 最終方針

このシステムでは、AIエージェント数を増やすこと自体を目標にしない。

目標は以下である。

```text
クラウドモデルが読む情報を減らす
クラウドモデルが行う単純作業を減らす
ローカルLLMの失敗範囲を限定する
機械検証できる作業のみ自動化する
失敗時に安全に停止・昇格する
長期間の状態を会話外へ保存する
```

最初の価値は、完全自律開発ではなく、以下のローカル移管から得る。

- リポジトリ探索
- ログ要約
- テスト生成
- 一次レビュー
- 小規模な定型修正

この順序で実装することで、クラウドモデルのトークン消費を抑えつつ、品質と安全性を維持した長時間AI開発基盤へ段階的に発展させられる。
