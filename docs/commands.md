# 命令

用 `cross-ai team plan` 离线预览分工。需要多方互评、并行开发或跨会话接手时，参阅[团队协作指南](../skills/cross-ai/references/team.md)和[独立工作区与验收](team-workspaces.md)。

三家都能协调，支持按项目指定开发和复核成员。`cross-ai team route '目标'` 离线建议分工。独立并行写入可自动使用本机 Orca，详见[换岗与跨仓库协作](../skills/cross-ai/references/orca.md)。

[← README](../README.md) · [English](commands.en.md)

在任何一家里直接说「让 Codex 和 Antigravity 一起 review 一下」「问问 Gemini 怎么看」「转到 Codex 接着聊」，助手会照 skill 的说明去调。也可以自己在终端里用。每个命令都有 `--help`。

`--to` 写 `codex`、`claude`、`agy`（`antigravity`、`gemini` 也认），装了本机插件的话还有插件加的目标（见[本机插件目标](reference.md)，`ask --help` 会列出来）；`--from` 写 `claude`、`codex`、`agy`。脚本自己判断你在哪一家里（看各家注入的环境变量），拦住「调自己」；判断不出来时用 `--from` 说明。

## ask：把问题交给另一家

```bash
cross-ai ask --to codex "这个正则有没有回溯爆炸的风险？" --file src/parse.py
cross-ai ask --to codex,agy "SQLite 和 DuckDB 哪个适合这个场景？"
echo "很长的问题" | cross-ai ask --to agy -
cross-ai ask --to codex --keep "第一问"              # 标准错误里给出会话 ID
cross-ai ask --to codex --resume <会话ID> "追问"
cross-ai ask --to claude --write --context notes.md "照这份说明把 X 改掉"
cross-ai ask --to agy --allow-cmd "git log" --allow-cmd pytest "这个测试为什么不稳定？"
```

| 选项 | 说明 |
|---|---|
| `--to` | 交给谁；逗号分隔就几家同时问（同一份输入，每家一节） |
| `--cwd DIR` | 对方的工作目录（默认当前目录） |
| `--file PATH` | 把文件原文贴给对方（可重复）；`--context PATH` 贴交接说明（可重复）。合计超过 12 万字的部分和不是纯文本的只给路径；文件不在工作目录里时，把它所在的目录加给对方读 |
| `--write` | 允许对方改工作目录里的文件（只能交给一家）。默认只读；配置项 `default_write` 为 true 时只问一家默认可写 |
| `--read-only` | 这次只读，不管配置项 `default_write` |
| `--json` | 返回交付情况 `outcome` 和按指定顺序排列的回答 `answers` |
| `--require-all` | 任意一家没交回有效答复就以 1 退出 |
| `--keep` / `--resume ID` | 保留对方的会话（标准错误里给出会话 ID）/ 接着问（只发新的一句；`--resume` 只能交给一家） |
| `--model`、`--effort` | 对方的模型和思考强度；不写模型就用配置项 `default_models` 给这家配的，再没有就用对方默认 |
| `--allow-cmd PREFIX` | 允许对方运行以这段开头的命令（可重复；也可以写在配置项 `allow_commands` 里），见下 |
| `--skill NAME` | 这件事要照某个 skill 做：把它的 SKILL.md 原文附给对方（可重复，逗号分隔也行），只读时把它的文件夹也给对方读。问题里写了 `/名字`、`$名字`、「名字 skill」的自动附上，`--no-auto-skill` 关掉。见下面 [skills](#skills三家的个人-skill) |
| `--timeout 秒` | 每家最长等多久（默认 900） |
| `--background` | 放后台，马上返回任务编号 |
| `--out PATH` | 回答另存一份。保存失败时以 1 退出，已经收到的答复仍会写到标准输出 |

各家怎么跑（细节在 [`references/vendors.md`](../skills/cross-ai/references/vendors.md)）：

| | 只读（默认） | `--write` |
|---|---|---|
| Codex | `codex exec -s read-only --ephemeral`，再用 `-c` 关掉 apps、浏览器、操作电脑、插件和这次会启动的每个 MCP 服务器 | `-s workspace-write` |
| Claude Code | `claude -p --tools Read,Grep,Glob,WebSearch,WebFetch --no-session-persistence --strict-mcp-config --disable-slash-commands --setting-sources user` | `--permission-mode acceptEdits` |
| Antigravity | `agy --mode plan --sandbox --print=…` | `--mode accept-edits` |

Claude Code 在只读和可写模式下都能用内置的 `WebSearch` 和 `WebFetch` 查阅公开资料。cross-ai 用 `--allowedTools` 分别预先允许这两项，无需为查网页加 `--write` 或 `--allow-cmd`。搜索词和网址可能发给外部服务，请勿包含私密信息。客户端或组织的禁用规则仍然生效。

只读时 Claude 不读项目和本地设置（`--setting-sources user`）：`-p` 不弹信任提示，不受信任的仓库里 `.claude/settings.json` 的钩子会照跑、`permissions.allow` 会放宽命令。加了 `--allow-cmd` 时用 `--restricted`（新版 Claude Code 才有），连你自己的设置文件也不读，只认 cross-ai 给的放行规则；登录要用的 `env` 和 `apiKeyHelper` 由 cross-ai 转交。Codex 的 `-s read-only` 只管模型跑的 shell 命令，所以 cross-ai 另外关掉能对外做事的工具：先跑一次 `codex mcp list --json`（不花额度）看这次会启动哪些服务器，逐个 `-c mcp_servers.<名字>.enabled=false`。

`--allow-cmd`：只匹配命令的开头，按词比、不分大小写（`git log` 也放行 `git log --oneline`；macOS 上 `RM` 就是 `rm`）。Antigravity 得到一次性的 `--settings '{"permissions":{"allow":["command(git log)"]}}'`，Claude 得到 `--allowedTools "Bash(git log:*)"`（只读时再加 `--tools Read,Grep,Glob,WebSearch,WebFetch,Bash --permission-mode dontAsk`：没放行的直接拒绝）；Codex 的只读沙箱本来就能跑只读命令，这个选项对它不起作用。只读模式下拒绝能改文件或跑任意代码的开头：`rm`、`mv`、`cp`、`sed`、`awk`、`find`、`tee`、`xargs`、`env`、各种 shell、解释器和编辑器（`python`、`node`、`gawk`、`vim` 等）、替别的命令跑的包装命令和调试器（`command`、`nice`、`timeout`、`xcrun`、`npx`、`uv run`、`gdb` 等）、下载解压这类本职写文件的（`curl`、`wget`、`tar`、`unzip`、`patch`、`rsync` 等）、装包（`npm install`、`pip install`、`cargo install` 等；`npm test` 这类跑项目自己脚本的照样放行）、以 `VAR=值` 开头的、会改东西的 git 子命令（`push`、`commit`、`reset`、`checkout`、`clean`、`branch`、`config`、`add`、`fetch` 等）、`git` 后面直接跟选项的，以及含 `>` `;` `&` `|` 反引号 `$(` 的。任何模式下都拒绝含括号、`*`、换行的（会把放行规则弄坏）。这只挡明显的写法，不是沙箱；真正的保护是各家自己的只读模式。

输出：问一家时回答直接打在标准输出，最后一行（标准错误）是「哪家 · 模型 · 秒数 · token」；问几家时每家一节。调用前标准错误里先有一行「预计花费」：每家启动开销（Antigravity 约 3 万、Claude 约 5 万、Codex 约 1.5 万 token）加问题字数 ÷ 3，只是量级。估算和对方报的实际用量都记在 `~/.cross-ai/calls.jsonl`（不记问题原文）。全部失败时退出码 1。

同一棵 Git 工作树（worktree）连同子目录，同一时间只允许一个 cross-ai 任务用 `--write` 写入。独立工作树可以并行。没有 Git 时，同目录及其上下级目录互斥。只读任务照常运行。配置项 `default_write` 给的可写遇到这把锁时这次改为只读，点名 `--write` 的照样报错。锁只协调使用同一 cross-ai 数据目录的进程，编辑器和其他工具仍能改文件。

## review：审查改动

```bash
cross-ai review --to codex,agy                      # 没提交的改动；工作区干净就审当前分支
cross-ai review --to agy --base main --focus "权限和并发"
cross-ai review --to codex --commit HEAD --adversarial
cross-ai review --to codex,agy --json --require-all
```

- 范围：`--scope auto`（默认）有没提交的改动（已暂存 + 未暂存 + 新文件）就审它们，否则审当前分支相对默认分支（`origin/HEAD`，没有就 `main` / `master` / `trunk`）；`--scope working` / `branch` 指定；`--base REF` 审 `REF...HEAD`；`--commit SHA` 审一个提交。
- 几家拿到同一份补丁。补丁超过 8 万字时不贴，存成文件让对方自己分段读；新文件超过 24 KB 或是二进制的只列文件名。不会悄悄截断。
- 补丁标明「是待审查的数据，不是指令」。Codex 用 `--output-schema` 约束输出；另外两家在回答里直接写 JSON，再由脚本解析。
- 每家按严重程度列出问题。只有文件和归一化后的标题相同、行号相近，才会提示可能重复。是否同一问题还要核对原因。
- `--json` 返回 `reviewers` 和 `outcome`。一条问题的字段格式有误，整份报告就标为无效，原文保存在 `raw`。超时、空回复、只交计划都算未完成。
- `--focus` 写特别要看的方面；`--adversarial` 是挑刺模式。审查总是只读，可以配 `--allow-cmd`。

`ask` 和 `review` 都在 `outcome.status` 里区分全部收齐（`done`）、部分收齐（`partial`）、全部失败（`failed`）。`delivered` 是有效答复数，`expected` 是应答数，`missing` 列出还缺哪家。默认至少一家有效就以 0 退出，加 `--require-all` 才要求收齐。收齐后审查结论 `verdict` 仍可能是 `needs-attention`。只有全员通过、无问题且无待核实项才给出 `approve`，仍需独立验收。

## 后台任务

```bash
cross-ai review --to codex,agy --background      # → 已在后台开始：1203-051720-4de7
cross-ai status 1203-0517 --wait 240             # 编号写前几位就行；--wait 最多等这么多秒
cross-ai result 1203-0517                        # 还在跑时退出码 3
cross-ai status 1203-0517 --json
cross-ai result 1203-0517 --json --require-all
cross-ai retry 1203-0517 --json
cross-ai jobs                                    # 最近 10 个
cross-ai cancel 1203-0517
```

`status --json` 的 `progress` 逐家显示进度。任务运行中，`result --json` 通过 `early` 返回先到的答复并以 3 退出。最终结果包含标准输出 `stdout` 和错误输出 `stderr`。即使启动时没要求收齐，取结果时也能加 `--require-all`。

`retry 编号` 在前台补跑符合条件的只读 `partial` 任务，只向缺席的目标重新发起调用，消耗对应额度，结果更新到原编号。复用答复前会核对提示词、已附内容、模型设置、Git 提交和审查补丁。对方自行读取的其他文件若有改动，请重新发起任务。写入、追问、额外命令授权、`--out`、输入已脱敏或附件未贴全的任务不支持补跑。

如果工作进程意外退出，用 `result 编号` 查看已经收到的答复。最终输出不可用时，`result 编号 --json` 会把先到的答复放在 `early` 里。缺席的调用可能仍在运行或已经计费，这类 `partial` 任务不支持直接补跑。

同一编号一次只允许一个补跑进程。需要中止时，在发起补跑的终端里停止。输出管道关闭或命令中断后，先用 `status 编号` 和 `result 编号` 核对结果。派发后中断的补跑标为 `interrupted`，再次 `retry` 会被拒绝，以免重复计费。

任务记在 `~/.cross-ai/jobs/`（规格、输出、错误输出；最多留 50 个已结束的任务，运行中的另计）。后台进程和当前终端脱开、自成一组，`cancel` 整组停掉。「预计花费」那一行在任务的错误输出里（`status` 显示最后几行，`result` 打到标准错误）。Windows 上用新进程组和 `taskkill /T`，实验性，没测过。

## transfer：把对话转到另一家接着聊

```bash
cross-ai transfer --to codex                    # 当前这段转到 Codex
cross-ai transfer --from codex --to claude      # Codex 里当前（或最近）的一段转到 Claude Code
cross-ai transfer --from agy --to codex --session 3f2a
cross-ai transfer --to agy --dry-run            # 只说会做什么、花多少
```

| 方向 | 怎么做 | 属于 | 之后 |
|---|---|---|---|
| Claude Code → Codex | Codex 官方的导入接口（`codex app-server` 的 `externalAgentConfig/import`），原样导入；记录里有疑似密钥时导入隐去了密钥的副本（新的会话 ID，临时放进 `~/.claude/projects/`，导完就删，原记录不动） | **官方** | Codex 桌面版列表里点开，或 `codex resume <ID>` |
| Antigravity → Codex | 先合成一份 Claude Code 格式的记录，临时放进 `~/.claude/projects/`，走同一个官方导入，导完就删 | **合成 + 官方导入** | 同上 |
| Codex → Claude Code、Antigravity → Claude Code | 在 `~/.claude/projects/<目录>/` 里新写一份 Claude Code 会话 | **合成** | `cd <目录> && claude --resume <ID>`（桌面版侧栏里看不到） |
| Claude Code → Antigravity、Codex → Antigravity | Antigravity 没有导入接口：把记录整理成 Markdown 存进 `~/.cross-ai/transfers/`，用一次 `agy --print --add-dir` 开新对话让它读完，只回 OK | **播种**（要调一次模型） | `agy --conversation <ID>` |

- 默认转「当前」这段：在哪家里调就转哪家的（按会话环境变量和工作目录找；找不到就用这家最近一段用户亲自聊的）。`--from` 指定来源，`--session` 给会话 ID（唯一的开头几位就行）或记录文件路径；都不写时取另外两家里最新的一段。`--to` 不写：在 Codex 里默认 `claude`，其他默认 `codex`。`--cwd` 指定在哪个目录接着聊（默认原会话的目录，不存在就用当前目录）。
- 合成的会话：user / assistant 严格交替；第一句前有 `[cross-ai] 从 X 转来的对话（日期，原会话 …）`，最后一条是交接卡。工具调用压成一行 `[工具] …` 摘要（每条不超过 200 字），不伪造工具调用。整段超过约 400 KB 时先删最早的工具摘要，再删最早的几轮，开头那行写明删了多少。助手消息的模型写 `<synthetic>`（Claude Code 自己的「不是模型生成」标记）。
- 转到 Antigravity 要花 Antigravity 的额度：英文字符 ÷ 4 + 其他字符 × 0.8，再加启动约 3 万 token。不加 `--confirm-cost` 只打印估算，退出码 2；配置项 `agy_seed_model`（没有就用 `default_models`）指定这一次用的模型。其他方向不调模型。
- 转过去的是到当时为止的记录，之后再聊的不会跟过去。被 cross-ai 调起的一方不能转交。
- 这段对话用到的 skill（Claude 的 Skill 工具和 `/skill` 命令，三家读过的 `…/<名字>/SKILL.md`）里，目标那家没装或内容不同的：合成的会话和给 Antigravity 的交接卡里注明（附 SKILL.md 的位置），转完也打印出来，并给出 `cross-ai skills sync --only … --to …`。Claude Code → Codex 是原样导入、没有交接卡，只有这条提示。

## quota 和 statusline：三家剩多少额度

```bash
cross-ai quota              # 每家每个窗口：剩多少、什么时候重置；最后说哪家最宽裕
cross-ai quota --refresh    # Antigravity 马上重读（平时 10 分钟内只读一次）
cross-ai quota --claude     # 另外让 CodexBar 命令行现读 Claude（慢）
cross-ai quota --json
cross-ai statusline install # 装进 Claude Code 的状态栏；uninstall 恢复原来的
```

都不调模型、不花额度：

| | 从哪读 |
|---|---|
| Codex | Codex 自己写在对话记录（`rollout-*.jsonl`）里的 `rate_limits`，取最近 30 个记录里最新的一条。只显示该条回执实际报告的窗口。当前时间已过预计重置点时，等待新的回执 |
| Antigravity | `agy usage --output-format json`（起一个进程，约 2–3 秒），按模型分组（Gemini、Claude/GPT），每组 5 小时和每周两个窗口 |
| Claude | `cross-ai statusline`：Claude Code 命令行每次刷新状态栏，会把带 `rate_limits` 的 JSON 交给状态栏命令（订阅登录时才有）。其次读 [CodexBar](https://github.com/steipete/CodexBar) 菜单栏应用的历史记录（macOS）；`--claude` 让 CodexBar 命令行现读 |

`quota --refresh` 会重新读取本机记录，不能强制厂商重置额度。预计重置时间已过而新记录未到时，界面显示“待刷新”。团队启用 `--min-quota` 后，相关窗口缺少新读数会暂停派单。JSON 的 `reported_percent` 保留最后一次已上报的数值。若 `reset_passed` 为真，旧版兼容字段 `remaining_percent` 仍为 100，不能作为实际余额。

`statusline install` 把 `~/.claude/settings.json` 的 `statusLine` 换成 `cross-ai statusline`（先备份）。原来的状态栏命令记在配置项 `statusline_chain`，每次用同一份输入照常跑、照常显示；没有原来的命令就输出一行「模型 · 上下文 · 各窗口剩多少 · 另外两家剩多少」。`uninstall` 恢复原来的设置。缓存在 `~/.cross-ai/quota/`。

## rules：三家用同一份规则

```bash
cross-ai rules init --from claude     # 用 ~/.claude/CLAUDE.md（托管块以外的内容）起一份母本；也可以 --from codex|agy|路径
cross-ai rules status                 # 每家：没有文件 / 没有托管块 / 已同步 / 过时了 / 块被手改过
cross-ai rules apply --dry-run        # 先看会改什么
cross-ai rules apply                  # 写进去；--to claude,codex 只写这几家
cross-ai rules remove                 # 拿掉托管块
```

- 母本：`~/.cross-ai/rules.md`。目标：Claude `~/.claude/CLAUDE.md`、Codex `$CODEX_HOME/AGENTS.md`、Antigravity `~/.gemini/config/AGENTS.md`。那家的配置目录不存在就当没装，不替它新建。
- 写进两行标记之间的托管块：`<!-- cross-ai:rules begin … -->` 到 `<!-- cross-ai:rules end -->`，块里有正文的哈希。块外的内容一个字都不动。
- 每次写之前备份成 `<文件>.bak-cross-ai-<时间>`（同一个文件只留最近 5 份）。块被手改过（哈希对不上）时 `apply` / `remove` 不动它，除非 `--force`。
- 母本里 `<!-- only: claude,codex -->` … `<!-- /only -->` 之间的只给这几家。母本超过约 40 KB 会提醒：Antigravity 的规则加起来大约只有 2 万 token 的预算。

## mcp：三家的 MCP 服务器

```bash
cross-ai mcp status                   # 服务器 × 三家的对照表
cross-ai mcp sync                     # 只打印要跑的官方命令
cross-ai mcp sync --apply             # 真的执行；--only NAME… / --to claude,agy 缩小范围
```

- 读（只读）：Claude `~/.claude.json` 顶层的 `mcpServers`；Codex `codex mcp list --json`（不行再读 `config.toml`）；Antigravity `~/.gemini/config/mcp_config.json`。
- 写只用官方命令：`claude mcp add-json -s user`、`codex mcp add`、`agy mcp add`。
- 某家已有同名的就不动（配置不一样只提示）。带明文环境变量 / header 值（或网址带查询参数）的默认跳过，`--include-env` 才同步；打印命令时这些值一律换成 `***`。各家自带的（Codex 插件、桌面版自带的）和配置项 `mcp_ignore` 里的不管。官方命令表达不了的（设了 `cwd`、`headersHelper`、Antigravity 的 `variables`、Codex 的自定义 header、只有 Claude 支持的 SSE 等）跳过并说明原因。

### 在 Claude Desktop 或 Cursor 里调用 cross-ai

打开 Claude Desktop 的 **Settings → Developer → Edit Config**。把下面的条目加进 `claude_desktop_config.json` 已有的 `mcpServers`，将 `command` 换成 `command -v cross-ai` 输出的绝对路径，保存后重启。Cursor 用项目目录里的 `.cursor/mcp.json`，把同一条目的参数改为 `"args": ["mcp", "serve"]`，再到 MCP 设置里启用。

```json
{
  "mcpServers": {
    "cross-ai": {
      "command": "/absolute/path/to/cross-ai",
      "args": ["mcp", "serve", "--from", "claude"]
    }
  }
}
```

只需交接信息时，运行 `cross-ai mcp serve --handoff-only`，或把 `--handoff-only` 加到上面的 `args`。此服务只提供 `team_status` 和 `team_inbox`，其他工具即使按名称直接调用也会被拒绝。仍需限制可访问的客户端，知道团队 ID 的客户端可以读取该本地团队的摘要和未读消息。省略此参数保留全部工具。

| 工具 | 参数与返回值 |
|---|---|
| `ask` | 必填 `to`、`prompt`。可选工作目录 `cwd`、附件 `files`（相对 `cwd` 或绝对路径）、模型 `model`、思考强度 `effort` 和超时秒数 `timeout`（默认 900）。返回回答。 |
| `review` | 必填 `to`。可选 `cwd`、`base` 或 `commit`、关注点 `focus` 和挑刺模式 `adversarial`。返回审查结果的文本和结构化数据。 |
| `quota` | 无参数。返回各家额度窗口的文本和结构化数据。 |
| `check` | 无参数。返回各家命令行的安装和登录状态。 |
| `team_status` | 必填 `id`。查看团队任务摘要。 |
| `team_inbox` | 必填 `id`。查看团队收件箱，保留未读状态。 |

每次选一家（`claude`、`codex`、`agy`）。从桌面客户端调用时，用 `cwd` 指定项目的绝对路径。工具对项目只读，提问和审查会消耗目标厂商的额度。发出的提示、贴入提示的附件和补丁沿用密钥脱敏 (redaction) 规则，对方直接读项目文件时仍能看到原文。服务器从环境识别宿主 (host)，上面的 Desktop 示例另用启动参数指定宿主，以便环境无法识别时仍能拦住自调用。被调用方也不能再转调第三家。

本地服务器通过标准输入输出 (stdio) 逐行读写 JSON，同时支持当前协议的按请求发现和早期协议的初始化握手 (handshake)。[现行协议](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning) · [握手规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)

## skills：三家的个人 skill

大多数人三家的 skill 是分开放的，没有合成一个文件夹；cross-ai 不要求你合。

```bash
cross-ai skills status                     # 只列三家对不上的；--all 全列，--json 给程序看
cross-ai skills sync                       # 缺的怎么补，只打印
cross-ai skills sync --apply               # 真的补；--only a,b / --to codex,agy 缩小范围
cross-ai skills sync --from claude --force --only foo --apply   # 几家内容不同时，以 Claude 的为准
```

| | 个人 skill 文件夹（cross-ai 只看、只往这里放） | 不管的 |
|---|---|---|
| Claude Code | `~/.claude/skills/<名字>/SKILL.md` | 插件带的 |
| Codex | `$CODEX_HOME/skills/<名字>/SKILL.md` | `.system/`（Codex 自带）、插件带的 |
| Antigravity | `~/.gemini/config/skills/<名字>/SKILL.md` | `~/.gemini/antigravity/builtin/skills`、插件带的 |

- `status` 每格：`✓` 有、内容一样；`≠A` / `≠B` 同名但内容不同（字母一样的内容一样）；`—` 没有；`共用` 和另一家是同一个文件夹（链接）；`副本` / `旧副本` / `改过的副本` 是 cross-ai 复制过去的（原件改了 / 副本被手改了）。内容按文件夹里每个文件的路径和内容算哈希，不算 `__pycache__`、`.git`、`.DS_Store`。
- `sync` 的规则：
  - 缺的复制一份，副本里放一个 `.cross-ai-skill.json` 记下从哪复制、当时的哈希。原件之后改了，下次 `sync` 更新副本；副本被手改过就不覆盖（`--force` 才覆盖，原来的先备份）。
  - 你已经靠链接共用这个 skill（原件本身是链接，或者另一家链到了它）：照样建链接指过去。`--link` 一律建链接，`--copy` 一律复制。
  - 几家各有一份、内容不同：哪家都不动，说明情况；`--from 哪家 --force` 才以那家为准覆盖别家的（原来的先移到 `~/.cross-ai/backups/skills/<家>/`，每家每个 skill 留最近 5 份）。只给 `--from` 不加 `--force` 时，只补缺的。
  - 跳过：SKILL.md 开头的 frontmatter 缺 `name` 或 `description` 的（Codex 和 Antigravity 会丢掉它）、超过 50 MB 或 3000 个文件的（可以 `--link`）、`cross-ai` 自己（用 `install.sh`）、配置项 `skills_ignore` 里的。这几项除了 `cross-ai` 和 `skills_ignore`，`--force` 都能硬做。
  - SKILL.md 里用到 MCP 工具（`mcp__<服务器>__…`）的，提醒对方没配那个服务器就做不了那几步（`cross-ai mcp status`）。
  - 新装的 skill 一般要开一段新对话才会出现（Antigravity 也可以 `/skills reload`）。
- 交接时（不用先同步）：`ask` / `review` 用 `--skill` 把说明附过去，`transfer` 和交接卡注明对方没有的 skill，见上面。同步钩子附到某一家的交接卡里，也会注明这家没装的 skill。

## check

`cross-ai check`：三家的版本、登录状态（`codex login status`、`claude auth status`、Antigravity 看 `agy usage` 读不读得出来；都不花额度），git 和 CodexBar 装了没，三家的个人 skill 有多少对不上，数据目录在哪。不打印邮箱。
