# cross-ai

让 **Claude Code、Codex、Antigravity** 三家互相调用、互相交接，并且知道你刚在另外两家聊了什么。
只用各家**官方命令行**和你自己的登录：不转发登录令牌，不搭代理，不轮换账号。

[![test](https://github.com/wucurtis91-del/cross-ai/actions/workflows/test.yml/badge.svg)](https://github.com/wucurtis91-del/cross-ai/actions/workflows/test.yml)

版本 0.2.1 · [更新记录](CHANGELOG.md) · [English README](README.en.md)

## 能做什么

**互相调用**（`cross-ai` 命令，加上三家都能读的 skill）

- `ask`：把问题或整块活交给另一家，或几家同时问同一个问题。默认只读；`--keep` / `--resume` 接着追问。
- `review`：让一家或几家审查 git 里的改动，按严重程度排、带文件和行号；几家时再给一份「对照」。
- `transfer`：把一段对话整段转到另外任何一家接着聊（三家之间六个方向）。
- `--background` + `jobs` / `status` / `result` / `cancel`：大任务放后台。
- `quota` + `statusline`：三家每个额度窗口还剩多少、什么时候重置、哪家最宽裕（不花额度）。
- `rules`：一份母本规则同步进三家的全局说明。
- `mcp`：三家各配了哪些 MCP 服务器的对照表，缺的用各家官方命令补上。
- `check`：三家装了没、登录了没。

**对话同步**（可选，`sync/ai_sync.py`）

- 把三家存在本机的对话增量导出成 Markdown，每段对话再摘一张交接卡（不经过模型），三家各自最新的一张汇总在 `HANDOFF.md`。
- 通过各家官方钩子：你切到另一家、发出第一句话时，把另外两家的新动态（交接卡、新记下的记忆）当作背景附上；这一家额度快用完时附一句提醒。
- 可选的摘要文件放进 Claude Code / Antigravity 每次都会读的规则目录。
- 哪一家的记录突然读不出来（多半是那家升级改了格式），会有 ⚠ 提示，不会悄悄停掉。

## 和同类项目的区别

| | cross-ai | 只做「第二意见」的插件 | 统一代理 / 中转（CLIProxyAPI 等） |
|---|---|---|---|
| 三家互相调用（谁都能调另外两家） | ✓ | 多数只从 Claude 调出去 | ✓，但要把登录令牌交给代理 |
| 几家同时审查 + 对照 | ✓ | 部分 | — |
| 对话同步、切换时自动带上背景 | ✓ | — | — |
| 整段交接到另一家 | ✓（Claude Code → Codex 走官方接口，其余方向合成会话） | 仅 Codex 官方插件（Claude Code → Codex） | — |
| 三家额度、共用规则、MCP 对照 | ✓ | — | — |
| 登录 | 各家官方客户端自己的登录 | 同左 | 抽出 OAuth 令牌转发，违反多家条款，有封号风险 |

## 安装

需要 Python 3.9+（只用标准库）、git，以及你要用的那几家命令行（[Codex CLI](https://developers.openai.com/codex/cli)、[Claude Code](https://claude.com/claude-code)、[Antigravity CLI](https://antigravity.google/)），各自先登录好。macOS 和 Linux；Windows 是实验性的，没测过。

```bash
git clone https://github.com/wucurtis91-del/cross-ai.git
cd cross-ai
./install.sh                         # 只装互相调用
./install.sh --sync                  # 再装对话同步（改各家配置前会先备份）
./install.sh --sync --daemon --digest  # 同步 + 后台常驻 + 摘要文件
./install.sh --lang en               # 英文界面和英文 skill
```

`install.sh` 做的事：

- 把 `skills/cross-ai` 链接到 `~/.claude/skills/cross-ai`、`$CODEX_HOME/skills/cross-ai`（默认 `~/.codex`）、`~/.gemini/config/skills/cross-ai`（没装的那家跳过）。
- 把 `cross-ai` 命令链接到 `~/.local/bin/cross-ai`（不在 PATH 里会提示）。
- 这几个位置已经有东西、又不是 cross-ai 建的（你自己的文件、文件夹，或指向别处的链接）就跳过，原样不动；cross-ai 以前建的链接会更新。
- `--lang en`：把 skill 文件夹复制一份到 `~/.cross-ai/skill-en/cross-ai`（设了 `CROSS_AI_HOME` 就在那下面），把 `SKILL.en.md` 改名成 `SKILL.md`，三家链接的是这份副本；并在 `config.json` 里写 `"lang": "en"`。`--lang zh` 换回中文（删掉副本，写 `"lang": "zh"`）。不写 `--lang` 时沿用环境变量 `CROSS_AI_LANG` 或 `config.json` 里已有的语言。更新 cross-ai 之后，用英文的话再跑一次 `./install.sh`，副本才会跟着更新。
- `--sync` 之后的其余选项原样交给 `ai_sync.py install`（`--daemon`、`--digest`、`--home PATH`、`--python PATH`，见「对话同步」）。选项顺序随意；不带 `--sync` 时写这些选项会报错。
- 最后跑一次 `cross-ai check`。

装了同步之后，Codex 要你亲自信任新钩子一次：命令行里输入 `/hooks`，桌面版在 设置 > Hooks。

卸载：`python3 sync/ai_sync.py uninstall`（去掉钩子、后台常驻、摘要文件），`cross-ai statusline uninstall`，`cross-ai rules remove`，再删掉上面那几个链接。

## 命令

在任何一家里直接说「让 Codex 和 Antigravity 一起 review 一下」「问问 Gemini 怎么看」「转到 Codex 接着聊」，助手会照 skill 的说明去调。也可以自己在终端里用。每个命令都有 `--help`。

`--to` 写 `codex`、`claude`、`agy`（`antigravity`、`gemini` 也认），`--from` 写 `claude`、`codex`、`agy`。脚本自己判断你在哪一家里（看各家注入的环境变量），拦住「调自己」；判断不出来时用 `--from` 说明。

### ask：把问题交给另一家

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
| `--write` | 允许对方改工作目录里的文件（只能交给一家）。默认只读 |
| `--keep` / `--resume ID` | 保留对方的会话（标准错误里给出会话 ID）/ 接着问（只发新的一句；`--resume` 只能交给一家） |
| `--model`、`--effort` | 对方的模型和思考强度；不写模型就用配置项 `default_models` 给这家配的，再没有就用对方默认 |
| `--allow-cmd PREFIX` | 允许对方运行以这段开头的命令（可重复；也可以写在配置项 `allow_commands` 里），见下 |
| `--timeout 秒` | 每家最长等多久（默认 900） |
| `--background` | 放后台，马上返回任务编号 |
| `--out PATH` | 回答另存一份 |

各家怎么跑（细节在 [`references/vendors.md`](skills/cross-ai/references/vendors.md)）：

| | 只读（默认） | `--write` |
|---|---|---|
| Codex | `codex exec -s read-only --ephemeral`，再用 `-c` 关掉 apps、浏览器、操作电脑、插件和这次会启动的每个 MCP 服务器 | `-s workspace-write` |
| Claude Code | `claude -p --tools Read,Grep,Glob --no-session-persistence --strict-mcp-config --disable-slash-commands --setting-sources user` | `--permission-mode acceptEdits` |
| Antigravity | `agy --mode plan --sandbox --print=…` | `--mode accept-edits` |

只读时 Claude 不读项目和本地设置（`--setting-sources user`）：`-p` 不弹信任提示，不受信任的仓库里 `.claude/settings.json` 的钩子会照跑、`permissions.allow` 会放宽命令。加了 `--allow-cmd` 时用 `--restricted`（新版 Claude Code 才有），连你自己的设置文件也不读，只认 cross-ai 给的放行规则；登录要用的 `env` 和 `apiKeyHelper` 由 cross-ai 转交。Codex 的 `-s read-only` 只管模型跑的 shell 命令，所以 cross-ai 另外关掉能对外做事的工具：先跑一次 `codex mcp list --json`（不花额度）看这次会启动哪些服务器，逐个 `-c mcp_servers.<名字>.enabled=false`。

`--allow-cmd`：只匹配命令的开头，按词比、不分大小写（`git log` 也放行 `git log --oneline`；macOS 上 `RM` 就是 `rm`）。Antigravity 得到一次性的 `--settings '{"permissions":{"allow":["command(git log)"]}}'`，Claude 得到 `--allowedTools "Bash(git log:*)"`（只读时再加 `--tools Read,Grep,Glob,Bash --permission-mode dontAsk`：没放行的直接拒绝）；Codex 的只读沙箱本来就能跑只读命令，这个选项对它不起作用。只读模式下拒绝能改文件或跑任意代码的开头：`rm`、`mv`、`cp`、`sed`、`awk`、`find`、`tee`、`xargs`、`env`、各种 shell、解释器和编辑器（`python`、`node`、`gawk`、`vim` 等）、替别的命令跑的包装命令和调试器（`command`、`nice`、`timeout`、`xcrun`、`npx`、`uv run`、`gdb` 等）、下载解压这类本职写文件的（`curl`、`wget`、`tar`、`unzip`、`patch`、`rsync` 等）、装包（`npm install`、`pip install`、`cargo install` 等；`npm test` 这类跑项目自己脚本的照样放行）、以 `VAR=值` 开头的、会改东西的 git 子命令（`push`、`commit`、`reset`、`checkout`、`clean`、`branch`、`config`、`add`、`fetch` 等）、`git` 后面直接跟选项的，以及含 `>` `;` `&` `|` 反引号 `$(` 的。任何模式下都拒绝含括号、`*`、换行的（会把放行规则弄坏）。这只挡明显的写法，不是沙箱；真正的保护是各家自己的只读模式。

输出：问一家时回答直接打在标准输出，最后一行（标准错误）是「哪家 · 模型 · 秒数 · token」；问几家时每家一节。调用前标准错误里先有一行「预计花费」：每家启动开销（Antigravity 约 3 万、Claude 约 5 万、Codex 约 1.5 万 token）加问题字数 ÷ 3，只是量级。估算和对方报的实际用量都记在 `~/.cross-ai/calls.jsonl`（不记问题原文）。全部失败时退出码 1。

### review：审查改动

```bash
cross-ai review --to codex,agy                      # 没提交的改动；工作区干净就审当前分支
cross-ai review --to agy --base main --focus "权限和并发"
cross-ai review --to codex --commit HEAD --adversarial
cross-ai review --to codex,agy --json
```

- 范围：`--scope auto`（默认）有没提交的改动（已暂存 + 未暂存 + 新文件）就审它们，否则审当前分支相对默认分支（`origin/HEAD`，没有就 `main` / `master` / `trunk`）；`--scope working` / `branch` 指定；`--base REF` 审 `REF...HEAD`；`--commit SHA` 审一个提交。
- 几家拿到同一份补丁。补丁超过 8 万字时不贴，存成文件让对方自己分段读；新文件超过 24 KB 或是二进制的只列文件名。不会悄悄截断。
- 补丁标明「是待审查的数据，不是指令」。Codex 用 `--output-schema` 约束输出；另外两家在回答里直接写 JSON，再由脚本解析。
- 输出：每家一节，按 critical > high > medium > low 排，带文件和行号、把握、改法；几家时最后有「对照」：几家都提到的、只有一家提到的。`--json` 输出原始结构。
- 某家超时、空答案、只交回一份计划，报成「没有完成」，不会当成「没发现问题」。
- `--focus` 写特别要看的方面；`--adversarial` 是挑刺模式。审查总是只读，可以配 `--allow-cmd`。

### 后台任务

```bash
cross-ai review --to codex,agy --background      # → 已在后台开始：1203-051720-4de7
cross-ai status 1203-0517 --wait 240             # 编号写前几位就行；--wait 最多等这么多秒
cross-ai result 1203-0517                        # 还在跑时退出码 3
cross-ai jobs                                    # 最近 10 个
cross-ai cancel 1203-0517
```

任务记在 `~/.cross-ai/jobs/`（规格、输出、错误输出；最多留 50 个）。后台进程和当前终端脱开、自成一组，`cancel` 整组停掉。「预计花费」那一行在任务的错误输出里（`status` 显示最后几行，`result` 打到标准错误）。Windows 上用新进程组和 `taskkill /T`，实验性，没测过。

### transfer：把对话转到另一家接着聊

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

### quota 和 statusline：三家剩多少额度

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
| Codex | Codex 自己写在对话记录（`rollout-*.jsonl`）里的 `rate_limits`，取最近 30 个记录里最新的一条。用 Codex 聊过一句以后才有；数字是那时的，过了重置时间按满额算 |
| Antigravity | `agy usage --output-format json`（起一个进程，约 2–3 秒），按模型分组（Gemini、Claude/GPT），每组 5 小时和每周两个窗口 |
| Claude | `cross-ai statusline`：Claude Code 命令行每次刷新状态栏，会把带 `rate_limits` 的 JSON 交给状态栏命令（订阅登录时才有）。其次读 [CodexBar](https://github.com/steipete/CodexBar) 菜单栏应用的历史记录（macOS）；`--claude` 让 CodexBar 命令行现读 |

`statusline install` 把 `~/.claude/settings.json` 的 `statusLine` 换成 `cross-ai statusline`（先备份）。原来的状态栏命令记在配置项 `statusline_chain`，每次用同一份输入照常跑、照常显示；没有原来的命令就输出一行「模型 · 上下文 · 各窗口剩多少 · 另外两家剩多少」。`uninstall` 恢复原来的设置。缓存在 `~/.cross-ai/quota/`。

### rules：三家用同一份规则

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

### mcp：三家的 MCP 服务器

```bash
cross-ai mcp status                   # 服务器 × 三家的对照表
cross-ai mcp sync                     # 只打印要跑的官方命令
cross-ai mcp sync --apply             # 真的执行；--only NAME… / --to claude,agy 缩小范围
```

- 读（只读）：Claude `~/.claude.json` 顶层的 `mcpServers`；Codex `codex mcp list --json`（不行再读 `config.toml`）；Antigravity `~/.gemini/config/mcp_config.json`。
- 写只用官方命令：`claude mcp add-json -s user`、`codex mcp add`、`agy mcp add`。
- 某家已有同名的就不动（配置不一样只提示）。带明文环境变量 / header 值（或网址带查询参数）的默认跳过，`--include-env` 才同步；打印命令时这些值一律换成 `***`。各家自带的（Codex 插件、桌面版自带的）和配置项 `mcp_ignore` 里的不管。官方命令表达不了的（设了 `cwd`、`headersHelper`、Antigravity 的 `variables`、Codex 的自定义 header、只有 Claude 支持的 SSE 等）跳过并说明原因。

### check

`cross-ai check`：三家的版本、登录状态（`codex login status`、`claude auth status`、Antigravity 看 `agy usage` 读不读得出来；都不花额度），git 和 CodexBar 装了没，数据目录在哪。不打印邮箱。

## 对话同步（`sync/ai_sync.py`）

```bash
python3 sync/ai_sync.py install [--daemon] [--digest] [--home PATH] [--python PATH]
python3 sync/ai_sync.py status      # 每家导出了多少、钩子装了没、记忆文件几个、摘要文件、⚠ 提示
python3 sync/ai_sync.py once        # 增量同步一次
python3 sync/ai_sync.py watch       # 常驻，每 3 秒一次
python3 sync/ai_sync.py uninstall [--home PATH]
```

只读各家自己的本机记录，不联网，不碰登录信息。疑似密钥在导出、交接卡、钩子、摘要文件里都换成 `[已隐去]`（英文模式下交接卡、钩子、摘要文件里是 `[REDACTED]`）。

**导出**：`~/.cross-ai/chats/`

```
chats/
  RECENT.md            三家合并的最近对话（12 段）、48 小时内新增的记忆、最近的自动任务
  HANDOFF.md           三家各自最新一段（用户亲自聊的）对话的交接卡
  claude/ codex/ antigravity/   每段对话一份 Markdown + INDEX.md
  cards/<家>/          每段对话的交接卡
```

Antigravity 的 IDE 版和命令行版（`agy`）两边的对话都读。定时任务、别的 AI 通过 cross-ai 调过来的对话会被标成「自动」，不算「你刚聊过」（标题前缀可以用配置项 `scheduled_title_prefixes` 补充）。导出的 Markdown、`INDEX.md`、`RECENT.md` 固定用中文（格式由测试钉住）；`HANDOFF.md`、交接卡、钩子附上的文字、摘要文件、`status` 跟界面语言。

**交接卡**：按规则从记录里摘出来，不经过模型：目标（第一句像样的用户发言）、最近的要求、进展（助手最后一段话）、改过的文件（最多 15 个，不算临时目录）、最后 5 条命令、没做完的待办、怎么接着聊。每张不超过 1500 字。

**钩子**：

| | 文件 | 事件 | 超时 |
|---|---|---|---|
| Claude Code | `~/.claude/settings.json` | `UserPromptSubmit`、`Stop` | 15 秒 |
| Codex | `$CODEX_HOME/hooks.json` | `UserPromptSubmit`、`Stop`（要在 `/hooks` 里信任一次） | 15 秒 |
| Antigravity | `~/.gemini/config/hooks.json`（`cross-ai-sync` 组） | `PreInvocation`、`Stop` | 10 秒 |

每次触发先增量同步，最多约 2 秒：超过 8 MB 的记录和 `.zst` 压缩记录不在钩子里读，交给后台的 `ai_sync.py once`，下一次触发时附上（所以几百 MB 的长对话也不会拖慢钩子）。发消息时（Stop 只同步），附上另外两家在「这段对话上次附过之后」的新动态（按每段对话已经附过的版本算，同步慢了一步的动态下一次照样附上）：最多 3 段对话（配置项 `inject_max_items`），其中前两段用交接卡（合计不超过 2500 字），其余的用几行摘要（标题、最后一句、完整记录在哪）；外加那两家新记下的记忆（最多 3 条，每条一句话）。一段对话第一次触发时往回看 30 分钟。Antigravity 同一轮里重复触发不重复附（同一轮按 `lastUserInput` 认，只记哈希；`Stop` 之后、或同一句话隔了 10 分钟以上，算新的一轮）。被 cross-ai 调起的子进程里（`CROSS_AI_DEPTH` ≥ 1）什么都不做。钩子出错（包括配置写错类型）只记日志，照样输出那家要的空结果，不会让那家报错。

另外两句可能附上的：某家记录读不出来的 ⚠ 提示（每家每天一次）；你这家最紧的额度窗口只剩配置项 `quota_warn_percent`（默认 15）% 或更少时的额度提醒（带重置时间、另外两家剩多少、建议 `cross-ai transfer --to <最宽裕的一家>`；同一窗口重置前只提醒一次；Antigravity 只看配置项 `agy_quota_group` 那组模型，默认 Gemini）。额度提醒只读缓存，不起进程；`watch` 每 10 分钟刷新一次缓存。

**记忆**：各家自己记下的长期笔记。默认 Claude `~/.claude/projects/*/memory/*.md`（不含 `MEMORY.md`），Codex `$CODEX_HOME/memories/**/*.md`（目录存在时；不含 `raw_memories.md`），Antigravity 没有默认；用配置项 `memory_globs` 改。每条只取一句话（YAML 头里的 `description`，否则第一行）。

**摘要文件**（`--digest`，可选）：配置项 `digest` 还没设时设成 `~/.claude/rules/cross-ai-recent.md` 和 `~/.gemini/config/rules/cross-ai-recent.md`（只给装了的那家）。每次同步写一份「另外两家最近的对话（最多 6 段）和新增记忆（最多 8 条）」，不超过 6 KB；Antigravity 那份开头带 `trigger: always_on`。这样不靠钩子，每次对话也能读到。同名文件不是 cross-ai 写的就不覆盖；`uninstall` 只删带 cross-ai 标记的。

**⚠ 健康提示**：每家最近 3 天里有动静、大于 1 KB 的最新记录，如果解析或导出出错、解析出 0 个回合（刚打开、还没说话的对话不算），或者有记录文件却一个会话都列不出来，`RECENT.md` 顶上、`status` 里都有 ⚠，钩子每天提醒一次。多半是那家升级改了格式，更新 cross-ai 后自动恢复。

**后台常驻**（`--daemon`，可选；钩子本身已经会同步）：

- macOS：`~/Library/LaunchAgents/com.cross-ai.sync.plist`，装好直接加载，日志在 `~/.cross-ai/sync/watch.log`。
- Linux：写 `~/.config/systemd/user/cross-ai-sync.service`，启用命令（`systemctl --user daemon-reload && systemctl --user enable --now cross-ai-sync.service`）打印出来由你自己运行。
- Windows：只打印一行 `schtasks` 建议（实验性，没测过）。
- macOS 和 Linux 的常驻任务会记下安装时的 `PATH`：launchd / systemd 默认的 `PATH` 很短，找不到装在 Homebrew、conda 等地方的 `zstd`（读 Codex 压缩过的旧记录要用）。之后把这些工具挪了地方，重跑一次 `install --daemon`；在 Linux 上还要再运行它提示重载并重启单元的 `systemctl --user daemon-reload && systemctl --user restart cross-ai-sync.service`，才会用上新的 `PATH`。

**`--home PATH`**：数据目录不用默认的 `~/.cross-ai` 时用。它会写进钩子命令（`/usr/bin/env CROSS_AI_HOME=… python3 -I …/ai_sync.py hook …`，钩子不一定继承你 shell 里的环境变量）和后台常驻；`uninstall` 不写 `--home` 时从装好的钩子命令里认出这个目录（写同一个也行），`cross-ai statusline install` 和 `cross-ai check` 也跟着用它，已经装好的 cross-ai 状态栏在 `install --home` 时改成写到这个目录（钩子在那里读额度）。`--python PATH` 指定钩子和常驻任务用哪个 Python（默认就是运行 install 的那个）。

**给包装脚本用**：`import ai_sync; ai_sync.hook_context(host, event, payload)` 返回钩子要附上的文字（不打印），`host` 是 `claude` / `codex` / `agy`，`event` 是 `prompt` / `pre` / `stop`。

## 配置：`~/.cross-ai/config.json`

全部可选。文件不在或坏了就当是空的。

| 键 | 默认 | 作用 |
|---|---|---|
| `lang` | `"zh"` | 界面语言：`"en"` 是英文（环境变量 `CROSS_AI_LANG` 优先）。英文模式下发给对方的提示也是英文 |
| `default_models` | — | `{"codex": "…", "claude": "…", "agy": "…"}`：没写 `--model` 时用（键也认 `antigravity`、`gemini`） |
| `allow_commands` | — | 每次都放行的命令开头（字符串或列表），和 `--allow-cmd` 合并 |
| `agy_seed_model` | — | `transfer --to agy` 那一次调用用的模型（没有就用 `default_models` 的 agy） |
| `quota_warn_percent` | `15` | 额度剩到这个百分比或更少时提醒 |
| `agy_quota_group` | `"Gemini"` | 额度提醒看 Antigravity 哪组模型（组名包含它就算；`""` 或 `null` 表示全部） |
| `statusline_chain`、`statusline_prev` | — | `statusline install` 自己写的：原来的状态栏命令和设置，`uninstall` 用来恢复 |
| `mcp_ignore` | — | `mcp status` / `sync` 不管的服务器名（列表或逗号分隔） |
| `scheduled_title_prefixes` | — | 标题以这些开头的对话算自动任务（一个字符串或字符串列表） |
| `memory_globs` | 见上 | `{"claude": [glob…], "codex": […], "agy": […]}`：支持 `~`、`$VAR`、`**`，`!` 开头的是排除（不带 `/` 的只比文件名）；写了哪家就盖过哪家的默认 |
| `digest` | — | `{"claude": 路径, "agy": 路径}`：摘要文件写到哪（`install --digest` 会设默认值） |
| `inject_max_items` | `3` | 钩子每次最多附几段别家的对话（0–20；0 表示不附对话，只附新增的记忆和提醒） |

环境变量：`CROSS_AI_HOME`（数据目录，默认 `~/.cross-ai`）、`CROSS_AI_LANG`（`en` / `zh`）、`CODEX_HOME`（默认 `~/.codex`）、`CROSS_AI_CODEXBAR`（CodexBar 命令行装在别处时）、`CROSS_AI_DEPTH`（cross-ai 自己设给子进程，≥ 1 时不能再转调）。

数据目录里还有：`calls.jsonl`（调用记录）、`jobs/`、`quota/`、`transfers/`（给 Antigravity 读的记录，最多留 20 份）、`sync/`（同步状态、交接卡数据、锁）、`rules.md`、`skill-en/`。

## 设计取舍

- **只用官方命令行和各自的登录**：不读、不转发登录令牌，不搭代理，不轮换账号。也不用各家的 MCP 服务器当接口：它们改得比命令行快，之前就有插件因此每次启动都报错。
- **只读是默认**：要对方改文件得明确 `--write`，而且只能交给一家；审查总是只读。
- **发出去之前去掉疑似密钥**：问题、贴的文件、补丁里像 API key、私钥的东西换成 `[已隐去]`（英文模式 `[REDACTED]`）。对方自己去读工作目录时仍看得到原文。
- **没审完 ≠ 没问题**：超时、空回答、只交回一份计划，都明确报「没有完成」。退出码 0 不算数。
- **防止绕圈**：被调用的一方不能再调第三家（`CROSS_AI_DEPTH`），钩子在子进程里也不注入。
- **不先说自己的结论**：skill 要求助手只给题目和原始材料，免得对方顺着说。
- **交接卡按规则摘**：不调模型，所以钩子快、不花钱，也不会编出记录里没有的东西。
- **改用户配置前先备份**，能预演的都有 `--dry-run` / 默认只打印；手改过的东西不覆盖。
- **钩子不能拖垮宿主**：超时、出错都静默；拿不到锁就跳过这一轮；大量旧会话补交接卡时每次最多花 1.5 秒。
- **只用 Python 标准库**，3.9 起都能跑。

## 做不到的事和原因

- **只有 Claude Code → Codex 有官方的整段交接接口。** 其余方向是合成的：工具调用只剩一行摘要，太长时删最早的部分。Antigravity 没有任何导入接口，只能调一次模型让它读（所以要 `--confirm-cost`）。
- **同步和 `transfer` 依赖各家的本机记录格式**，它们不是公开接口，升级可能改。读不出来时有 ⚠ 提示，需要更新 cross-ai。
- **Antigravity 在 `--print` 下默认不能跑终端命令**，一试常常交回空回答；能放行的只有 `--allow-cmd` 列出的开头。复杂的核查交给 Codex 或 Claude 更合适。
- **Claude 的额度只能从状态栏拿**：cross-ai 不碰登录令牌，Claude Code 又没有能在脚本里调用、不花额度的查询命令（`/usage` 只在界面里），所以要装 `statusline`，并且只有 Claude Code 命令行刷新状态栏时才更新（桌面版不会）；或者用 CodexBar。Codex 的额度是最近一次用 Codex 时的数。
- **合成的 Claude Code 会话在桌面版侧栏里看不到**，只能 `claude --resume` 打开。
- **`--allow-cmd` 不是沙箱**：它只挡明显会改文件的开头（比如 `git log --output=文件` 照样能写）；真正的保护是各家自己的只读模式。
- **钩子附的是摘要不是全文**；要看全文去 `chats/`。
- **英文模式下导出的 Markdown 仍是中文**（格式被测试钉住，包括 `[已隐去]`、`[粘贴内容]`、`[附件：…]` 这些标记；交接卡、钩子、摘要文件、`transfer` 里会换成英文），`references/vendors.md` 也只有中文。
- **Windows 没测过**：后台任务和 `--daemon` 的写法是按文档写的。
- 如果你另有脚本把 `CLAUDE.md` 抄给别家，`rules status` 会把抄过去的块报成「手改过」：二者选一个用。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

- 测试用 `tests/fake_bin` 里的假 `codex` / `claude` / `agy`，临时 HOME，不花真实额度，不动你的配置。
- `tests/golden/` 是 v0.1 对同一批假记录导出的 Markdown，改解析逻辑时用它保证导出一个字节都不变（确实要改导出格式时用 `python3 tests/sync_fixtures.py regen` 重新生成）。
- `tests/test_lang.py` 在英文模式下跑主要命令，检查标准输出、标准错误、发给对方的提示、钩子文字、摘要文件里没有中文。

代码结构：`skills/cross-ai/scripts/cross_ai.py` 是命令入口（ask / review / 后台任务 / check）；`xai_common.py` 放共用的小工具（路径、配置、中英文、隐去密钥、文件锁、后台进程）；`xai_transcripts.py` 是三家本机对话记录唯一的解析器，`xai_cards.py` 从它的结果里摘交接卡；扩展模块 `xai_transfer.py`、`xai_quota.py`、`xai_rules.py`、`xai_mcp.py` 被自动加载，各自用 `register(sub)` 加子命令；`sync/ai_sync.py` 是同步和钩子。

## 致谢

思路参考了 openai/codex-plugin-cc、trailofbits/skills 和 padak/claude-code-kit，详见 [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)。MIT 许可。与 OpenAI、Anthropic、Google 都没有关系。
