# 三家命令行：cross-ai 怎么调、踩过的坑

最后核对：2026-12-03。版本：Codex CLI 0.162.0-alpha、Claude Code 2.1.295、Antigravity CLI（agy）1.5.22。
各家更新很快，参数对不上时先看 `<命令> --help`，再改 `scripts/` 里对应的模块（调用在 `cross_ai.py`，记录解析在 `xai_transcripts.py`，
转交在 `xai_transfer.py`，额度在 `xai_quota.py`，MCP 在 `xai_mcp.py`）。

## Codex（`codex exec`）

| 用途 | 参数 |
|---|---|
| 只读 / 可写 | `-s read-only` / `-s workspace-write` |
| 不留会话 | `--ephemeral`（`--keep` 时去掉） |
| 只拿最后的回答 | `-o 文件`（标准输出里有大段过程，别解析它） |
| 问题从标准输入 | 最后一个参数写 `-` |
| 不在 git 仓库里也能跑 | `--skip-git-repo-check` |
| 思考强度 | `-c model_reasoning_effort="high"` |
| 结构化输出 | `--output-schema 文件`；每层对象都要 `additionalProperties: false` 和完整的 `required` |
| 接着问 | `codex exec resume <会话ID> -`；这个子命令没有 `-s`、`-C`，沙箱用 `-c sandbox_mode="read-only"`，工作目录靠进程的 cwd |

- 会话 ID 在标准错误的 `session id:` 那一行；模型在 `model:` 那一行；用量在 `tokens used` 下一行。
- 沙箱默认断网。宿主是 Codex 时，调用别家要申请在沙箱外执行。
- 低思考强度偶尔把「只读」理解成连读文件都不行。
- 导入 Claude Code 对话：`codex app-server`（每行一个 JSON 的 JSON-RPC），`initialize` → `initialized` 通知 → `externalAgentConfig/import`（`itemType: SESSIONS`）→ 等 `externalAgentConfig/import/completed` 通知。新版的通知里带 `itemTypeResults[].successes[].target`（新对话 ID）和 `failures[]`；旧版只能去 `$CODEX_HOME/external_agent_session_imports.json` 的 `records` 里按 `source_path` 和内容的 sha256 对。
  - 只导入 `~/.claude/projects/` 下面的会话，别处的文件报 `session_not_detected`。所以 Antigravity → Codex 时先把合成的记录临时放进那里，导完就删。
  - 导入时会把内容复制进 Codex 自己的记录，之后删掉源文件不影响。导入的对话 `source` 是 `vscode`。
  - `CODEX_HOME` 指向不存在的目录时 Codex 不启动。
- 额度：对话记录（`sessions/**/rollout-*.jsonl`）里 `event_msg` 的 `token_count` 带 `rate_limits`：`{primary, secondary: {used_percent, window_minutes, resets_at(epoch 秒)}, plan_type}`。只读文件，不花额度；数字是最近一次用 Codex 时的。
- MCP：`codex mcp list --json`（`[{name, enabled, transport: {type, command, args, env, env_vars, url…}}]`），添加用 `codex mcp add NAME [--env K=V]… -- CMD ARGS…` 或 `--url URL`。`env_vars`（从环境里透传的变量名）没法用 `mcp add` 设。

## Claude Code（`claude -p`）

| 用途 | 参数 |
|---|---|
| JSON 输出 | `--output-format json`（回答在 `result`，会话在 `session_id`，用量在 `usage`、`modelUsage`） |
| 只读 | `--tools Read,Grep,Glob` |
| 可写 | `--permission-mode acceptEdits` |
| 不留会话 | `--no-session-persistence`（`--keep` 时去掉） |
| 接着问 | `--resume <会话ID>` |
| 省 token | `--strict-mcp-config --disable-slash-commands`：不加载 MCP 和 skill 列表。实测一次调用从约 44 万 token 降到约 5.5 万 |

- 在 Claude 桌面版里运行时，子进程会继承 `CLAUDECODE`、`CLAUDE_CODE_*`、`ANTHROPIC_BASE_URL` 等变量，会让子进程里的 claude 读不到自己的登录，还带着宿主的会话令牌。脚本会去掉。
- 订阅登录过期时报 OAuth 错误，让用户运行 `claude auth login`。
- 被调用的 Claude 会读用户的全局说明（CLAUDE.md），可能用用户设定的语言回答。
- 会话记录：`~/.claude/projects/<项目文件夹>/<会话ID>.jsonl`。项目文件夹名是工作目录（真实路径）里每个不是 `[A-Za-z0-9]` 的 UTF-16 码元换成 `-`（emoji 变两个 `-`）；超过 200 个字符时截到 200，再接 `-` 和一个 36 进制的哈希（算法在 `xai_transcripts.claude_project_dirname`）。
- `transfer` 合成的会话：user / assistant 严格交替、`parentUuid` 串成链；助手消息的 `model` 写 `<synthetic>`（Claude Code 自己的「不是模型生成」标记：照样发给模型，但不计用量、不触发换模型），工具调用压成文字，不写 `tool_use`。用 `claude --resume <ID>` 打开；桌面版侧栏里看不到。
- 额度：状态栏命令（`settings.json` 的 `statusLine`）从标准输入拿到的 JSON 里有 `rate_limits: {five_hour, seven_day: {used_percentage, resets_at}}`（订阅登录时才有）。`cross-ai statusline` 记下它，再跑用户原来的状态栏命令。
- MCP：用户级服务器在 `~/.claude.json` 顶层的 `mcpServers`（只读它）；添加用 `claude mcp add-json -s user NAME 'JSON'`。

## Antigravity（`agy`）

| 用途 | 参数 |
|---|---|
| 非交互 | `--print=问题`：**等号连着写、放最后**。单独写 `-p` 会把下一个参数当成问题吞掉 |
| JSON 输出 | `--output-format json`（`status`、`response`、`conversation_id`、`usage.total_tokens`） |
| 只读 | `--mode plan --sandbox`：能读工作目录，不能改、不能跑命令 |
| 可写 | `--mode accept-edits` |
| 超时 | `--print-timeout=900s`（默认 0 = 一直等） |
| 接着问 | `--conversation <ID>` |
| 别展开斜杠命令 | `--disable-slash-commands` |
| 额度 | `agy usage --output-format json`：`command.data.groups[].buckets[]`（`window`、`remaining_fraction`、`reset_time`），`response` 里另有一份制表符分隔的文字（分组、窗口、剩余百分比、重置时间）；没用过的窗口重置时间是 0001 或 1970 年。不调模型，但要起进程（约 2–3 秒） |
| MCP | 配置在 `~/.gemini/config/mcp_config.json` 的 `mcpServers`；`agy mcp list` 只是一张表；添加用 `agy mcp add [--env K=V]… [--header "K: V"]… NAME 命令或网址 [参数…]`（选项写在 NAME 前面） |

- `--print` 下所有终端命令都会被自动拒绝。它一试，常常 `status` 还是 `SUCCESS`，回答却是空的。脚本会在问题前说明「这次不能跑命令」，并把空回答报成「没有完成」。
- plan 模式偶尔只交回一份计划、等人点 Proceed。脚本会把这种回答报成「没有完成」。
- `--json-schema` 在旧版本里只是建议，不可靠；审查时让它在回答里直接写 JSON，再由脚本解析。
- 装在 `~/.local/bin`，很多环境的 PATH 里没有它；脚本会自己去那里找。
- 每次 `--print` 都是全新启动，光系统提示就约 3 万输入 token。
- 没有导入对话的接口。`transfer --to agy` 只能用一次 `--print`（`--add-dir` 给它整理好的记录）开新对话，所以要 `--confirm-cost`。
- 全局说明：Antigravity 读 `~/.gemini/GEMINI.md`、`~/.gemini/AGENTS.md` 和 `config/` 下的同名文件；`cross-ai rules` 只管 `~/.gemini/config/AGENTS.md`。规则总预算约 2 万 token。
- 对话记录：IDE 版在 `~/.gemini/antigravity/brain/<ID>/.system_generated/logs/transcript.jsonl`，命令行版在 `~/.gemini/antigravity-cli/brain/` 下，结构一样；标题在同级的 `conversation_summaries.db`。

## 通用

- 三家都只通过官方命令行调用，用各自的登录。不要改用各家的 MCP 服务器：Codex 的 `mcp-server` 入口在 0.154 被删过，依赖它的插件一启动就报错；命令行才是稳定的接口。
- 子进程都带 `CROSS_AI_DEPTH`，被调用方不能再转调，防止三家互相调用绕成圈。
- 退出码为 0 不代表完成了：空回答、只有计划、工具被拒都算没完成。
