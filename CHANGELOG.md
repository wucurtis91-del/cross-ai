# 更新记录 / Changelog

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
