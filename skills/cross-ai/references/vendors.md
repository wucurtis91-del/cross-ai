# 三家命令行：cross-ai 怎么调、踩过的坑

最后核对：2026-12-03。版本：Codex CLI 0.162.0-alpha、Claude Code 2.1.295、Antigravity CLI（agy）1.5.22。
各家更新很快，参数对不上时先看 `<命令> --help`，再改 `scripts/` 里对应的模块（调用在 `cross_ai.py`，记录解析在 `xai_transcripts.py`，
转交在 `xai_transfer.py`，额度在 `xai_quota.py`，规则在 `xai_rules.py`，MCP 在 `xai_mcp.py`，skill 对照在 `xai_skills.py`，同步钩子在 `sync/ai_sync.py`）。

## Codex（`codex exec`）

| 用途 | 参数 |
|---|---|
| 只读 / 可写 | `-s read-only` / `-s workspace-write`（`-s` 只管模型跑的 shell 命令；只读时 cross-ai 另加 `-c features.X=false` 关掉 apps、browser_use、computer_use、plugins 等，再对 `codex -c … mcp list --json` 列出的每个服务器加 `-c mcp_servers.<名字>.enabled=false`。名字必须是 Codex 真的加载了的：给不存在的名字写会报 `invalid transport`，整个调用失败；插件自带的服务器只能用 `features.plugins=false` 关。`--disable X` 遇到不认识的功能名会报错，`-c features.X=false` 只是忽略） |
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
- 钩子在 `$CODEX_HOME/hooks.json`：和 Claude 一样的 `UserPromptSubmit` / `Stop`（没有 `matcher`，超时 15 秒），输出格式也一样，没有要附的就什么都不输出。新加的钩子要用户亲自信任一次（命令行 `/hooks`，桌面版 设置 > Hooks），否则不会跑。
- 额度：对话记录（`$CODEX_HOME/sessions/**/rollout-*.jsonl`）里 `type: "event_msg"`、`payload.type: "token_count"` 的行带 `payload.rate_limits`：

  ```json
  {"limit_id": "codex", "primary": {"used_percent": 12.0, "window_minutes": 300, "resets_at": 1764800000},
   "secondary": {"used_percent": 40.0, "window_minutes": 10080, "resets_at": 1765300000}, "plan_type": "plus"}
  ```

  `resets_at` 是 epoch 秒；`secondary` 可能是 `null`；旧版没有 `resets_at`，只有 `resets_in_seconds`（相对这一行的 `timestamp`）。`limit_id` 不是 `codex` 的（别的计费项）只在没有 `codex` 的时候才用。
  `xai_quota` 看最近 30 个 rollout（不看 `archived_sessions/` 和 `.zst`），取最新的一条。只读文件，不花额度；数字是最近一次用 Codex 时的，过了 `resets_at` 按满额算。
- MCP：`codex mcp list --json`（`[{name, enabled, transport: {type, command, args, env, env_vars, url…}}]`）；读不了时 `xai_mcp` 用 `tomllib`（Python 3.11+）读 `$CODEX_HOME/config.toml` 的 `[mcp_servers.*]`。添加见文末「三家的 `mcp add`」。
- 会话索引：`$CODEX_HOME/state_<N>.sqlite` 的 `threads` 表（`id`、`rollout_path`、`source`、`cwd`、`title`…），取编号最大的那个库；只读打开，见文末「SQLite」。

## Claude Code（`claude -p`）

| 用途 | 参数 |
|---|---|
| JSON 输出 | `--output-format json`（回答在 `result`，会话在 `session_id`，用量在 `usage`、`modelUsage`） |
| 只读 | `--tools Read,Grep,Glob,WebSearch,WebFetch --setting-sources user`（不读项目和本地设置：`-p` 不弹信任提示，仓库里的钩子会照跑）；加了 `--allow-cmd` 时改用 `--restricted`（不读任何设置文件，`env` / `apiKeyHelper` 由 cross-ai 转交） |
| 网页查询 | 只读和可写都加 `--allowedTools WebSearch --allowedTools WebFetch`，允许非交互查询公开网页。只读加 `--allow-cmd` 时，工具列表会多出 `Bash`，仍只允许指定的命令前缀 |
| 可写 | `--permission-mode acceptEdits` |
| 不留会话 | `--no-session-persistence`（`--keep` 时去掉） |
| 接着问 | `--resume <会话ID>` |
| 省 token | `--strict-mcp-config --disable-slash-commands`：不加载 MCP 和 skill 列表。实测一次调用从约 44 万 token 降到约 5.5 万 |

- 在 Claude 桌面版里运行时，子进程会继承 `CLAUDECODE`、`CLAUDE_CODE_*`、`ANTHROPIC_BASE_URL` 等变量，会让子进程里的 claude 读不到自己的登录，还带着宿主的会话令牌。脚本会去掉。
- 订阅登录过期时报 OAuth 错误，让用户运行 `claude auth login`。
- 被调用的 Claude 会读用户的全局说明（CLAUDE.md），可能用用户设定的语言回答。
- 会话记录：`~/.claude/projects/<项目文件夹>/<会话ID>.jsonl`。项目文件夹名是工作目录（真实路径）里每个不是 `[A-Za-z0-9]` 的 UTF-16 码元换成 `-`（emoji 变两个 `-`）；超过 200 个字符时截到 200，再接 `-` 和一个 36 进制的哈希（算法在 `xai_transcripts.claude_project_dirname`）。
- `transfer` 合成的会话（Codex / Antigravity → Claude Code，以及 Antigravity → Codex 的中间文件）：
  - 一行一条，照 Claude Code 命令行自己写的 user / assistant 行，只留必要字段：`type`、`uuid`、`parentUuid`（串成一条链，第一条是 `null`）、`isSidechain: false`、`userType: "external"`、`entrypoint: "cli"`、`cwd`（真实路径）、`sessionId`、`timestamp`、`version`（本机 `claude --version` 的版本号，没装就写 `2.1.0`）、有分支时 `gitBranch`；原对话有标题时，最后再加一行 `{"type": "custom-title", "customTitle": "…（转自 X）", "sessionId": …}`。
  - user 和 assistant 严格交替，user 开头、assistant 结尾。user 的 `message.content` 是字符串；assistant 的 `message` 有 `id`、`type: "message"`、`model: "<synthetic>"`、`content: [{type: "text"}…]`、`stop_reason: "end_turn"`、四项全 0 的 `usage`。`<synthetic>` 是 Claude Code 自己的「不是模型生成」标记：照样发给模型，但不计用量、不触发换模型。
  - 工具调用压成一行文字（`[工具] Bash：…`，英文模式 `[tool] Bash: …`），不写 `tool_use` / `tool_result`，不伪造工具调用。
  - 第一条 user 以 `[cross-ai] 从 X 转来的对话（…）`（英文 `[cross-ai] Transferred from X (…)`）开头，同步靠它认出这是用户要接着聊的对话、不是别的 AI 调过来的；最后一条 assistant 是交接卡。
  - 用 `claude --resume <ID>`（在原来的工作目录里）打开；桌面版侧栏里看不到。
- 额度：状态栏命令（`~/.claude/settings.json` 的 `statusLine: {"type": "command", "command": "…"}`）每次刷新从标准输入拿到一个 JSON，里面有：

  ```json
  {"model": {"id": "…", "display_name": "…"}, "context_window": {"used_percentage": 37},
   "rate_limits": {"five_hour": {"used_percentage": 23, "resets_at": "…"}, "seven_day": {"used_percentage": 61, "resets_at": "…"}}}
  ```

  `rate_limits` 只有订阅登录时才有；`cross-ai` 还认 `spend_limit`。`cross-ai statusline` 把它记进 `$CROSS_AI_HOME/quota/claude.json`（额度没变时最多每分钟写一次），再用同一份输入跑用户原来的状态栏命令（记在配置项 `statusline_chain`，10 秒超时，设了 `CROSS_AI_STATUSLINE` 防止绕回来）；没有原来的命令就自己输出一行（模型 · 上下文 · 各窗口剩多少 · 另外两家剩多少）。只有命令行会刷新状态栏，桌面版不会。
- MCP：用户级服务器在 `~/.claude.json` 顶层的 `mcpServers`（只读它）。添加见文末。
- 全局说明 `~/.claude/CLAUDE.md`（`cross-ai rules` 管这里的托管块）；`~/.claude/rules/*.md` 每次都会读（`ai_sync.py install --digest` 的摘要文件放这里）。
- 钩子在 `~/.claude/settings.json` 的 `hooks`：cross-ai 在 `UserPromptSubmit` 和 `Stop` 各加一组（`matcher: ""`，超时 15 秒）；附加内容输出 `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "…"}}`，没有要附的输出 `{}`。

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
| 只在这一次放行某些命令 | `--settings '{"permissions":{"allow":["command(git log)"]}}'`（见下面「放行命令」） |
| 额度 | `agy usage --output-format json`（见下面「额度」）。不调模型，但要起进程（约 2–3 秒） |
| MCP | 配置在 `~/.gemini/config/mcp_config.json` 的 `mcpServers`；`agy mcp list` 只是一张表。添加见文末 |

- `--print` 下所有终端命令都会被自动拒绝。它一试，常常 `status` 还是 `SUCCESS`，回答却是空的。脚本会在问题前说明「这次不能跑命令」，并把空回答报成「没有完成」。
- plan 模式偶尔只交回一份计划、等人点 Proceed。脚本会把这种回答报成「没有完成」。
- `--json-schema` 在旧版本里只是建议，不可靠；审查时让它在回答里直接写 JSON，再由脚本解析。
- 装在 `~/.local/bin`，很多环境的 PATH 里没有它；脚本会自己去那里找。
- 每次 `--print` 都是全新启动，光系统提示就约 3 万输入 token。
- 没有导入对话的接口。`transfer --to agy` 只能用一次 `--print`（`--add-dir` 给它整理好的记录 `$CROSS_AI_HOME/transfers/<时间>-<ID>/transcript.md` 和 `card.md`，最多留 20 份）开新对话，所以要 `--confirm-cost`。估算：英文字符 ÷ 4 + 其他字符 × 0.8，再加启动约 3 万。

### 放行命令（`--settings` 和 `permissions.allow`）

- `--settings` 收一个 JSON 对象（直接写或给文件路径），键和 `settings.json` 一样，只对这一次生效、不存盘。`cross-ai --allow-cmd` 用它：`{"permissions":{"allow":["command(git log)","command(pytest)"]}}`。
- 键是复数的 `permissions`。单数的 `permission` 会被 agy 1.5.22 当成不认识的设置，直接报错退出（v0.2 的设计稿里写的是单数，是错的）。
- 规则写法（官方文档 Agent permissions）：`command(前缀)`、`command(regex:正则)`、`command(*)`；另有 `read_file(…)`、`write_file(…)`、`read_url(域名)`、`mcp(server/tool)` 等。三张表 Deny > Ask > Allow，冲突时前面的赢。
- `command(前缀)` 在 POSIX shell 上按词比开头：`command(git log)` 放行 `git log --oneline`，不放行 `git logx`。用管道、`&&`、`||`、`;` 串起来的命令每一段分别比；`timeout`、`nohup`、`nice`、`env` 后面的命令单独比。含 `$(…)`、反引号、`<(…)`、`$((…))`、`{a,b}`、`git -c core.pager=…` 这类能藏住别的命令的写法时，以及 Windows 的 shell（cmd、PowerShell）上，要整行和规则一字不差才放行，否则回到「询问」（`--print` 下就是拒绝）。
- 规则里不能有括号、`*`、换行，cross-ai 遇到就拒绝（会把 `command(…)` 弄坏）。只读调用时，`--settings` 和 `--mode plan --sandbox` 一起用。

### 额度（`agy usage --output-format json`）

```json
{"status": "SUCCESS", "conversation_id": "", "response": "Gemini Models\tWeekly Limit Remaining\t62%\t2026-12-10T00:00:00Z\n…",
 "usage": {"total_tokens": 0, …},
 "command": {"name": "usage", "data": {"description": "…", "groups": [
   {"name": "Gemini Models", "description": "Models within this group: …", "buckets": [
     {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "description": "…", "window": "weekly",
      "remaining_fraction": 0.62, "reset_time": "2026-12-10T00:00:00Z"},
     {"id": "…", "window": "5h", "remaining_fraction": 1.0, "reset_time": "0001-01-01T00:00:00Z"}]},
   {"name": "Claude and GPT models", "buckets": […]}]}}}
```

- 按模型分组（目前 `Gemini Models` 和 `Claude and GPT models`），每组有 `weekly` 和 `5h` 两个窗口，组内模型共用。
- `response` 里另有一份制表符分隔的文字（分组、窗口名、剩余百分比、重置时间），`command.data` 读不到时用它。
- 没用过的窗口重置时间是 0001 或 1970 年，当成「没有重置时间」。
- 额度提醒只看配置项 `agy_quota_group`（默认 `Gemini`，按组名包含它来认；空字符串表示全部）那一组，其余组作为「换个模型」的选择一起提一句。

### 记录、规则文件

- 对话记录：IDE 版在 `~/.gemini/antigravity/brain/<ID>/.system_generated/logs/transcript.jsonl`，命令行版（`agy`）在 `~/.gemini/antigravity-cli/brain/<ID>/…` 下，结构一样；两边都读，同一个 ID 取新的。标题、工作目录、父对话在各自同级的 `conversation_summaries.db`（`conversation_summaries` 表）；有 `parent_conversation_id` 或 `nesting_depth > 0` 的是子代理的对话，不算。
- 全局说明：Antigravity 读 `~/.gemini/GEMINI.md`、`~/.gemini/AGENTS.md` 和 `~/.gemini/config/` 下的同名文件；`cross-ai rules` 只管 `~/.gemini/config/AGENTS.md`。`~/.gemini/config/rules/*.md` 里开头写了 `trigger: always_on`（YAML frontmatter）的每次都读，摘要文件放这里。
- 这些规则加起来大约只有 2 万 token 的预算，所以 `cross-ai rules` 的母本超过约 40 KB 会提醒，摘要文件控制在 6 KB 以内。
- 钩子在 `~/.gemini/config/hooks.json`：cross-ai 加一个 `cross-ai-sync` 组，`PreInvocation` 和 `Stop` 各一条命令（超时 10 秒）；附加内容用 `{"injectSteps": [{"systemMessage": {"systemMessage": "…"}}]}`，`Stop` 回 `{"decision": "allow"}`。

## 三家的 skill

| | 个人 skill（cross-ai skills 只管这里） | 自带 / 插件（只在按名字找时用） | 记录里怎么看出用了哪个 skill |
|---|---|---|---|
| Claude Code | `~/.claude/skills/<名字>/SKILL.md` | 插件：`~/.claude/plugins/**`（名字叫「插件:skill」；插件根目录就是 skill 时 SKILL.md 在版本号文件夹里） | assistant 的 `tool_use` `{"name": "Skill", "input": {"skill": "名字"}}`；用户输入 `/名字` 时记录里是 `<command-name>名字</command-name>`（内置命令带斜杠，skill 不带）；也可能直接 Read 某个 SKILL.md |
| Codex | `$CODEX_HOME/skills/<名字>/SKILL.md` | `$CODEX_HOME/skills/.system/`、`$CODEX_HOME/plugins/cache/**/skills/<名字>/` | 系统提示里只列出 skill 和路径；用的时候自己 `cat` / `sed -n` 那个 SKILL.md（`exec_command`，新版是 `custom_tool_call` 名为 `exec` 的一段脚本里调 `tools.exec_command`） |
| Antigravity | `~/.gemini/config/skills/<名字>/SKILL.md`（项目里是 `.agents/skills/`） | `~/.gemini/antigravity/builtin/skills/`、`~/.gemini/config/plugins/` | `read_file`，参数 `Path` 是那个 SKILL.md（值是 JSON 编码过的字符串） |

- 三家都要求 SKILL.md 开头的 YAML frontmatter 有 `name` 和 `description`；Antigravity 1.5 和 Codex 会丢掉没有的（agy 程序里的说明原话是 drops those）。
- 被 cross-ai 调用时：Claude 加了 `--disable-slash-commands`（不加载 skill 列表，省几十万 token），Antigravity 也加了 `--disable-slash-commands`；只读的 Codex 关了 plugins（插件带的 skill 跟着没了），个人 skill 照常列出。所以 `ask --skill` 一律把 SKILL.md 原文附过去，不靠对方自己有。
- 新装的 skill 要开新对话才出现；Antigravity 有 `/skills reload`。

## 三家的 `mcp add`

| | 命令 | 注意 |
|---|---|---|
| Claude | `claude mcp add-json -s user NAME '{"type":"stdio","command":"…","args":[…],"env":{…}}'`；HTTP：`{"type":"http","url":"…","headers":{…}}` | `-s user` 写进 `~/.claude.json` 顶层；不加是 `local`（只对当前项目） |
| Codex | `codex mcp add NAME [--env K=V]… -- CMD ARGS…`；HTTP：`codex mcp add NAME --url URL [--bearer-token-env-var VAR]` | 名字只能有字母、数字、`-`、`_`；HTTP 只能设「Bearer 令牌取自某个环境变量」，别的 header 设不了；`env` 的值不展开 `${…}`；`env_vars`（透传的变量名）设不了 |
| Antigravity | `agy mcp add [--env K=V]… [--header "K: V"]… NAME 命令 [参数…]`；HTTP：`agy mcp add [--header …] NAME URL` | 选项必须写在 NAME 前面，写在后面会被拒绝；命令以 `-` 开头时前面加 `--`；`http(s)` 网址自动认成 HTTP；声明不了 `variables`，`${…}` 不会展开 |

- 三家都不支持的：设了 `cwd` 的、用 `headersHelper` 的，`cross-ai mcp sync` 跳过并说明原因；旧的 SSE 传输只有 Claude 能加。
- `cross-ai mcp sync` 打印命令时把环境变量、header 的明文值和网址的查询参数换成 `***`；`${VAR}` 这种引用照样显示。

## SQLite

- Antigravity 的 `conversation_summaries.db` 和 Codex 的 `state_<N>.sqlite` 都先用 `file:…?mode=ro` 只读打开；打不开（比如数据库处在 WAL 模式、目录没有写权限建不了 `-shm`）再用 `immutable=1`。
- `immutable=1` 让 SQLite 假定文件不会变、不加锁也不看 WAL：那家正在写的时候可能读到旧的或不完整的数据。cross-ai 只从里面读标题、工作目录这类元数据，读错了下一轮同步会更正，可以接受；它从不写这些库。

## 通用

- 三家都只通过官方命令行调用，用各自的登录。不要改用各家的 MCP 服务器：Codex 的 `mcp-server` 入口在 0.154 被删过，依赖它的插件一启动就报错；命令行才是稳定的接口。
- 子进程都带 `CROSS_AI_DEPTH`，被调用方不能再转调，防止三家互相调用绕成圈。
- 退出码为 0 不代表完成了：空回答、只有计划、工具被拒都算没完成。
