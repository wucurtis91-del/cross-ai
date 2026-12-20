# 更新记录 / Changelog

## 未发布 / Unreleased

- `ask` 的结果行显示输出速度（tok/s），算法与 Antigravity 的 agy-powertools 插件一致。Claude Code 和 Antigravity 从第一个字算起，太短的请求和 Codex（`exec --json` 没有逐次请求的计时，按整轮时间扣掉工具耗时）标「含等首字」。速度写进 `calls.jsonl`，并按会话存到数据目录的 `speed/`，QuotaIsland 读它显示在任务行上。Claude Code 改用 `stream-json` 输出，Codex 加 `--json`，答复内容不变。
- The `ask` result line shows output speed (tok/s), computed like the agy-powertools plugin for Antigravity. Claude Code and Antigravity count from the first token; very short requests and Codex (whose `exec --json` has no per-request timing, so the turn time minus tool time is used) are marked as including the wait for the first token. Speed goes into `calls.jsonl` and into `speed/` in the data directory, one file per session, which QuotaIsland shows on its task rows. Claude Code now runs with `stream-json` output and Codex with `--json`; replies are unchanged.

- Claude Code 现在可直接用 `WebSearch` 和 `WebFetch` 查阅公开网页，只读和带 `--allow-cmd` 的调用也支持。文件和命令权限保持不变。
- Claude Code can now use `WebSearch` and `WebFetch` for public web research, including read-only calls and calls with `--allow-cmd`. File and shell permissions stay the same.

- 新增配置项 `default_write`。设为 `true` 后，`ask` 只交给一家时默认可写，Codex 不再关掉插件、apps、自动化和 MCP 服务器。`--read-only` 单次改回只读。几家同时问、`review`、团队派单和 MCP 的 `ask` 仍只读；工作区已有写入任务时这次自动改为只读。
- Add config `default_write`. When `true`, a one-target `ask` is writable by default and Codex keeps its plugins, apps, automations and MCP servers. `--read-only` opts out for one call. Several targets, `review`, team dispatches and the MCP `ask` stay read-only, and a call falls back to read-only when another writer holds the workspace.

- 新增 `cross-ai mcp serve --handoff-only`。只向 MCP 客户端提供团队状态和收件箱，直接调用其他工具也会被拒绝。原命令保留全部工具。
- Add `cross-ai mcp serve --handoff-only` for clients that only need team status and unread mail. The server rejects direct calls to other tools. The default tool set stays unchanged.

- 团队支持按项目配置分工、暂停派单和协调者换岗。并行开发可自动使用本机 Orca，按派单恢复任务，跨仓库验收并定向返工。
- Add per-project teams, graceful pauses and lead rotation. Parallel edits can use local Orca, resume existing dispatches, verify across repositories and request targeted repairs.

- 协调进程中断后可取回已落盘的只读答复。重试写入前会保护未提交草稿，返工按文件内容判重。区分未读和待回复，显示远端检查状态。过了预计重置时间后，额度下限需要新读数。后台补跑会先记录派发，避免中断后重复调用。
- Recover persisted read-only replies after interruption, preserve eligible drafts before retrying edits and compare repaired file contents. Distinguish unanswered questions from unread messages, report remote checks, wait for current quota readings and record retries before dispatch.

- 增加可选的 `team` 分工、消息、接管、预算、圆桌讨论、独立工作树、验收和远端检查。普通调用可报告部分交付并重试缺失回复。MCP 支持只读团队查询。
- Add opt-in teams with handoffs, messaging, budgets, councils, isolated worktrees, verification and remote checks. Report partial delivery and retry missing read-only replies. Expose read-only team queries through MCP.

- 新增可选的单向记忆镜像 (one-way memory mirror)。`cross-ai sync memory --dry-run` 可预演按应用和 Claude 项目选出的完整笔记，增量同步会跳过疑似密钥并保留手改副本。
- Add an opt-in one-way memory mirror. Preview full notes by app and Claude project with `cross-ai sync memory --dry-run`. Incremental sync skips suspected secrets and preserves hand-edited copies.

- `cross-ai mcp serve` 通过标准输入输出向 MCP 客户端提供只读的提问、审查、额度和安装状态工具。
- `cross-ai mcp serve` exposes read-only ask, review, quota and check tools to MCP clients over stdio.
- 本机插件目标：`~/.cross-ai/plugins/*.py`（数据目录里，不在仓库里）可以各加一个 `--to` 目标，比如本机跑的模型。插件目标当作没有工具的模型：只能 `ask` / `review`（diff 整段贴进问题，太长就不发给它），`--write` / `--resume` 报错，问题前面说明它没有工具；`ask --help`、`check` 会列出来，坏掉的插件提示一句跳过。写法见 `docs/reference.md`。
- Local plugin targets: each `~/.cross-ai/plugins/*.py` (in the data dir, not the repository) can add a `--to` target, such as a model running on your machine. Plugin targets are treated as models without tools: `ask` / `review` only (the diff is pasted in, and not sent if too long), `--write` / `--resume` are errors, and the prompt says it has no tools; `ask --help` and `check` list them, and a broken plugin is skipped with a note. See `docs/reference.en.md`.
- skill 不共用时也能交接：大多数人三家的 skill 文件夹是分开的，cross-ai 不再默认对方也有你在用的 skill。
  - 新命令 `skills status` / `skills sync`：对照每个 skill 在三家有没有、内容一不一样（同一个文件夹算「共用」）；`sync` 默认只打印，`--apply` 才把缺的复制过去（副本记下来源，原件改了下次更新，手改过的不覆盖）或链接过去（你已经靠链接共用的照样建链接）；几家内容不同时要 `--from … --force`，换下来的先备份。跳过缺 frontmatter 的、太大的、插件和各家自带的；配置项 `skills_ignore`。
  - `ask` / `review` 加 `--skill 名字`：把这个 skill 的 SKILL.md 原文附给对方（只读时把它的文件夹也给对方读）；问题里写了 `/名字`、`$名字`、「名字 skill」的自动附上（`--no-auto-skill` 关掉）。被调用的 Claude 和 Antigravity 本来就不加载 skill 列表，装了也看不到。
  - 交接卡多一行「用到的 skill」（Claude 的 Skill 工具和 `/skill`，三家读过的 `SKILL.md`）；钩子附到某一家、`transfer` 转到某一家时，注明那家没装或版本不同的，并给出 SKILL.md 的位置。`transfer` 转完把这些打印出来，附 `skills sync` 的命令。卡片格式版本加一，旧卡片下次同步时重新生成。
  - `check` 多一行：三家的个人 skill 有多少对不上。skill 说明（中英文）加了「对方不一定有你的 skill」一节。
- Handoffs no longer assume a shared skill folder: most people keep each app's skills separately, so cross-ai no longer assumes the other app has the skill you are using.
  - New `skills status` / `skills sync`: which app has each skill and whether the contents match (the same folder counts as "shared"); `sync` prints by default and `--apply` copies missing skills (copies record their source, are updated when the original changes, and are left alone if edited by hand) or links them (skills you already share through links get links). When copies differ, `--from … --force` is needed and replaced ones are backed up. Skills without frontmatter, very large ones, plugin and built-in skills are skipped; config `skills_ignore`.
  - `ask` / `review` get `--skill NAME`: attach that skill's SKILL.md for the other app (and, in read-only calls, its folder); skills named in the task as `/NAME`, `$NAME` or "NAME skill" are attached automatically (`--no-auto-skill` to turn off). Called Claude and Antigravity do not load their skill lists anyway.
  - Handoff cards gain a "Skills used" line (Claude's Skill tool and `/skill`, any `SKILL.md` an app read); cards attached by the hook in an app and cards made by `transfer` note which skills that app lacks or has in another version, with the SKILL.md location. `transfer` prints them afterwards with a `skills sync` command. Card format version bumped, so old cards are rebuilt on the next sync.
  - `check` shows how many personal skills differ between the three. The skill instructions (Chinese and English) gain a section on the other app not having your skills.
- 文档：README 首屏改成一句话介绍 + 演示动图 + 常用命令；全部命令、对话同步、安装细节、配置和设计取舍原样挪进 `docs/`（中英文各一份）。演示动图由 `docs/demo/make_demo.py` 用测试替身真实运行 cross-ai 生成（画图要 Pillow，cross-ai 本身不依赖）。
- Docs: the README now opens with a one-line pitch, a demo animation and the common commands; the full command reference, conversation sync, install details, configuration and design notes moved unchanged into `docs/` (Chinese and English). The demo is generated by `docs/demo/make_demo.py`, which really runs cross-ai against the test fakes (drawing needs Pillow; cross-ai itself does not).

## 0.2.1 (2026-12-10)

- 持续集成：GitHub Actions 在 Ubuntu 和 macOS、Python 3.9 和 3.13 上跑全部测试（推送到 main、打标签、拉取请求时）。
- Continuous integration: GitHub Actions runs the full test suite on Ubuntu and macOS with Python 3.9 and 3.13 (on pushes to main, tags and pull requests).
- 交接卡的「没做完的待办」跟得上 Claude 桌面版的增量计划更新（`advance`、`done` / `start`），不再停在第一次发的清单上：正常收尾（`wrap_up`）后卡片不列待办，卡住等回答（`blocked`）时照旧列，下一回合接着推进时在原清单上继续；卡片格式版本更新，旧卡片下次同步时重新生成。
- Handoff cards now follow the Claude desktop app's incremental plan updates (`advance`, `done` / `start`) instead of freezing on the first list: a normal `wrap_up` hides open to-dos on the card, a `blocked` `wrap_up` waiting on your reply still lists them, and a follow-up turn's updates continue on the original list; card format version bumped so old cards are rebuilt on the next sync.
- 同步：读不了的旧记录（比如后台找不到 `zstd` 的 Codex `.jsonl.zst`）在卡片格式升级后不再每一轮都重试、刷屏，照旧一小时试一次；同一种错误一轮只记一行。`install --daemon` 把安装时的 `PATH` 写进 LaunchAgent / systemd 单元（已经装了后台常驻的用户，重跑一次 `install --daemon` 才会带上 `PATH`，Linux 上还要重载并重启服务）；找 `zstd` 也会看 `~/.local/bin`。
- Sync: transcripts that cannot be read (e.g. Codex `.jsonl.zst` when the service cannot find `zstd`) are no longer retried and logged on every pass after a card format bump; still retried hourly, and one log line per distinct error per pass. `install --daemon` writes your install-time `PATH` into the LaunchAgent / systemd unit (users who already installed the background service need to re-run `install --daemon` to pick up `PATH`, and reload/restart the unit on Linux); `zstd` is also looked up in `~/.local/bin`.
- 测试：假 `agy` 的重置时间挪到 2099 年，文字版额度测试不会再过期失败。/ Tests: the fake `agy` reset time moved to 2099 so the text quota test can't expire.

## 0.2.0 (2026-12-03)

**中文**

- `transfer`：三家之间六个方向都能整段转交对话。Claude Code → Codex 走 Codex 官方导入；Antigravity → Codex 先合成 Claude Code 格式再官方导入；Codex / Antigravity → Claude Code 写一份新的 Claude Code 会话；转到 Antigravity 用一次 `agy --print` 播种（要 `--confirm-cost`）。`--dry-run` 先看会做什么。
- `quota`：三家每个额度窗口还剩多少、什么时候重置、哪家最宽裕，不花额度（Codex 读对话记录里的 `rate_limits`，Antigravity 读 `agy usage`，Claude 读状态栏）。
- `statusline` / `statusline install|uninstall`：装进 Claude Code 的状态栏，顺手记下 Claude 的额度；原来的状态栏照常显示。
- `rules`：一份母本规则同步成三家全局说明里的托管块（`status` / `apply` / `init` / `remove`，先备份，不覆盖手改）。
- `mcp`：三家 MCP 服务器的对照表；缺的用各家官方 `mcp add` 补上（默认只打印命令，值打码）。
- `--allow-cmd`：只在这一次放行某些命令开头（Antigravity 用 `--settings` 的 `permissions.allow`，Claude 用 `--allowedTools`）；只读时拒绝能改文件的开头。配置项 `allow_commands`。
- 调用前打印「预计花费」，估算和实际用量都记进 `calls.jsonl`。配置项 `default_models`。
- 同步：每段对话一张交接卡（按规则摘，不经过模型），`HANDOFF.md` 汇总三家最新的一张；钩子附交接卡和别家新记下的记忆；额度快用完时附提醒；某家记录读不出来时 ⚠ 提示（`RECENT.md`、`status`、钩子每天一次）。
- 同步：可选的摘要文件（`install --digest`，配置项 `digest`），放进 Claude Code / Antigravity 每次都会读的规则目录；记忆文件位置可配（`memory_globs`）。
- 同步安装选项：`--daemon`（macOS LaunchAgent；Linux 写 systemd 用户单元）、`--home`、`--python`；`hook_context()` 给包装脚本用。
- Antigravity 命令行版（`~/.gemini/antigravity-cli`）的对话也读。
- 后台任务在 Windows 上也能跑（实验性，没测过）。
- 英文模式：`CROSS_AI_LANG=en` 或配置项 `"lang": "en"` 时整个命令行都是英文，发给别家的提示也是英文；`install.sh --lang en` 装英文版 skill（`SKILL.en.md`）。导出的 Markdown 仍固定是中文。
- 发布前审查修正（每条都有回归测试）：钩子有 2 秒上限，8 MB 以上和 .zst 记录交给后台同步、中途存进度；配置写错类型、非 UTF-8 输出、锁被占着都不会让钩子出错或重复 / 漏附；标题、工具摘要、记忆摘要、AWS secret access key 也隐去，Claude Code → Codex 有密钥时导入隐去了的副本；Antigravity 读不截断的 `transcript_full.jsonl`，Codex 记录里的 U+2028 不再丢消息；只读调用 Claude 不读项目设置（`--setting-sources user` / `--restricted`），Codex 关掉 MCP、apps、浏览器等工具；`--allow-cmd` 挡住包装命令、大小写、`VAR=值`、装包和下载解压；`--background` 的缩写和相对路径；install / uninstall 认 `{}`、保留权限和符号链接、不动读不懂的 Antigravity 钩子文件、`--home` 贯穿状态栏和 uninstall；`install.sh` 认 `CODEX_HOME`、不动不是自己建的文件、英文帮助；换界面语言重写交接卡和摘要。
- 内部：三家记录的解析集中到 `xai_transcripts.py`，共用工具在 `xai_common.py`，扩展命令用 `register(sub)` 自动加载；`tests/golden` 保证导出和 v0.1 一字不差。

**English**

- `transfer`: move a whole conversation in any of the six directions between the three. Claude Code → Codex uses Codex's official import; Antigravity → Codex synthesizes a Claude Code transcript and imports it officially; Codex / Antigravity → Claude Code writes a new Claude Code session; moving to Antigravity seeds a conversation with one `agy --print` call (needs `--confirm-cost`). `--dry-run` shows what would happen.
- `quota`: every quota window of all three, when it resets and which has the most headroom, without spending quota (Codex from `rate_limits` in its session logs, Antigravity from `agy usage`, Claude from the status line).
- `statusline` / `statusline install|uninstall`: runs as the Claude Code status line and records Claude's limits; your previous status line still shows.
- `rules`: sync one master rules file as a managed block into all three global instruction files (`status` / `apply` / `init` / `remove`; backups first, hand edits never overwritten).
- `mcp`: a table of all three apps' MCP servers; fills gaps with each vendor's official `mcp add` (prints commands by default, values masked).
- `--allow-cmd`: allow specific command prefixes for one call (Antigravity through `--settings` `permissions.allow`, Claude through `--allowedTools`); prefixes that can change files are refused in read-only mode. Config `allow_commands`.
- An "Estimated cost" line before each call; estimate and reported usage logged in `calls.jsonl`. Config `default_models`.
- Sync: a rule-based handoff card per conversation (no model), `HANDOFF.md` with the newest card of each app; hooks attach cards and the other apps' newly saved memories, plus a low-quota note; a ⚠ notice when an app's transcripts stop parsing (`RECENT.md`, `status`, and once a day in hooks).
- Sync: optional digest files (`install --digest`, config `digest`) in the rules folders Claude Code / Antigravity read every time; configurable memory locations (`memory_globs`).
- Sync install options: `--daemon` (macOS LaunchAgent; Linux systemd user unit), `--home`, `--python`; `hook_context()` for wrapper scripts.
- Antigravity CLI conversations (`~/.gemini/antigravity-cli`) are read too.
- Background jobs also work on Windows (experimental, untested).
- English mode: with `CROSS_AI_LANG=en` or config `"lang": "en"` the whole CLI is English, including prompts sent to the other apps; `install.sh --lang en` installs the English skill (`SKILL.en.md`). Exported Markdown stays Chinese.
- Pre-release review fixes (each with a regression test): hooks have a 2-second budget and hand transcripts over 8 MB and `.zst` ones to a background sync that saves progress as it goes; wrong config types, a non-UTF-8 stdout and a held lock no longer break hooks or cause missed / repeated attachments; titles, tool and memory summaries and AWS secret access keys are redacted too, and Claude Code → Codex imports a redacted copy when there are secrets; Antigravity is read from the untruncated `transcript_full.jsonl`, and U+2028 no longer drops Codex messages; read-only Claude calls skip project settings (`--setting-sources user` / `--restricted`) and read-only Codex calls turn off MCP servers, apps and browser tools; `--allow-cmd` refuses wrappers, case tricks, `VAR=value`, package installs and download/unpack tools; abbreviated `--background` and relative paths work; install / uninstall accept `{}`, keep file modes and symlinks, leave an unparseable Antigravity hooks file alone, and `--home` carries through to the status line and uninstall; `install.sh` honours `CODEX_HOME`, leaves entries it did not create alone and has English help; switching the UI language re-renders cards and digests.
- Internals: all transcript parsing lives in `xai_transcripts.py`, shared helpers in `xai_common.py`, extension commands load through `register(sub)`; `tests/golden` keeps exports byte-identical to v0.1.

## 0.1.0 (2026-12-03)

**中文**

- `cross-ai ask`：把问题交给另一家或几家同时问（默认只读，`--keep` / `--resume` 接着问，`--write` 允许改文件）。
- `cross-ai review`：一家或几家审查 git 改动，按严重程度排、带文件和行号，几家时给出对照；没审完不当成没问题。
- `transfer`：Claude Code → Codex，走 Codex 官方的导入接口。
- `quota`：Codex、Antigravity（可选 Claude，经 CodexBar）的剩余额度；`check`：三家装了没、登录了没。
- `--background` 和 `jobs` / `status` / `result` / `cancel`。
- 可选的同步：三家对话导出成 Markdown 和 `RECENT.md`，通过各家钩子在切换时附上另外两家的新动态。
- 只用 Python 标准库；测试用假的命令行。

**English**

- `cross-ai ask`: ask one or several apps (read-only by default; `--keep` / `--resume` to follow up; `--write` to allow changes).
- `cross-ai review`: one or several reviewers over git changes, ordered by severity with file and line, compared across reviewers; an unfinished review is never reported as clean.
- `transfer`: Claude Code → Codex through Codex's official import.
- `quota`: remaining quota for Codex and Antigravity (Claude optionally through CodexBar); `check`: install and login state.
- `--background` with `jobs` / `status` / `result` / `cancel`.
- Optional sync: export all three apps' transcripts to Markdown and `RECENT.md`, and attach the other two apps' new activity through each vendor's hooks when you switch.
- Python standard library only; tests run against fake CLIs.
