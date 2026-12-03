# cross-ai

让 **Claude Code、Codex、Antigravity** 三家互相调用、互相交接，并且知道你刚在另外两家聊了什么。
只用各家**官方命令行**和你自己的登录：不转发登录令牌，不搭代理，不轮换账号。

[English summary below](#english)

## 能做什么

**互相调用**（`cross-ai` 命令，三家都能用的 skill）

- `ask`：把问题交给另一家，或几家同时问同一个问题。默认只读；`--keep` / `--resume` 可以接着追问。
- `review`：让一家或几家审查 git 里的改动。每家一节，按严重程度排，带文件和行号；几家时再给一份「对照」：几家都提到的、只有一家提到的。
- `transfer`：把一段对话整段转到另一家接着聊。Claude Code → Codex 用 Codex 官方的导入接口；Codex / Antigravity → Claude Code 直接写成 Claude Code 会话（`claude --resume`）；Antigravity → Codex 合成后再走官方导入；转到 Antigravity 要调一次模型开新对话，得加 `--confirm-cost` 确认。
- `--background` + `jobs / status / result / cancel`：大任务放后台，不卡住当前对话。
- `quota`：一条命令看三家每个额度窗口还剩多少、什么时候重置、哪家最宽裕（不花额度）。Claude 的额度来自 `statusline`：装进 Claude Code 的状态栏后，每次刷新都会顺手交给 cross-ai（原来的状态栏照常显示）。
- `rules`：一份母本规则（`~/.cross-ai/rules.md`）同步成三家全局说明里的一段托管块，块外内容不动，写之前备份，手改过的块不覆盖。
- `mcp`：三家各配了哪些 MCP 服务器的对照表；缺的用各家官方 `mcp add` 命令补上（默认只预演，环境变量和 header 的值打码）。
- `check`：三家装了没、登录了没。

**对话同步**（可选，`sync/ai_sync.py`）

- 把三家存在本机的对话增量导出成 Markdown（`~/.cross-ai/chats/`），外加一份三家合并的 `RECENT.md`。Antigravity 的 IDE 和命令行（`agy`）两边的对话都算。
- 每段对话还有一张按规则摘出来的交接卡（目标、最近的要求、进展、改过的文件、跑过的命令、没做完的待办、怎么接着聊，不经过模型），三家各自最新的一张汇总在 `HANDOFF.md`。
- 通过各家官方钩子：你切到另一家、发出第一句话时，把另外两家新对话的交接卡当作背景附上，不用再复述一遍；这一家额度快用完时再附一句提醒，建议转到最宽裕的一家。
- 定时任务、别的 AI 调过来的对话会被认出来，不会被当成「你刚聊过」。
- 哪一家的记录突然读不出来（多半是那家升级改了格式），`RECENT.md` 顶上和 `ai_sync.py status` 里会有 ⚠ 提示，钩子每天提醒一次，不会悄悄停掉。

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

需要 Python 3.9+、git，以及你要用的那几家命令行（[Codex CLI](https://developers.openai.com/codex/cli)、[Claude Code](https://claude.com/claude-code)、[Antigravity CLI](https://antigravity.google/)），各自先登录好。macOS 和 Linux。

```bash
git clone https://github.com/wucurtis91-del/cross-ai.git
cd cross-ai
./install.sh            # 只装互相调用
./install.sh --sync     # 再装对话同步（会先备份各家的配置文件）
```

`--sync` 装好后，Codex 要你亲自信任新钩子一次：命令行里输入 `/hooks`，桌面版在 设置 > Hooks。
卸载同步：`python3 sync/ai_sync.py uninstall`。

## 用法

在任何一家里直接说「让 Codex 和 Antigravity 一起 review 一下」「问问 Gemini 怎么看」「转到 Codex 接着聊」，助手会照 skill 的说明去调。也可以自己在终端里用：

```bash
cross-ai ask --to codex "这个正则有没有回溯爆炸的风险？" --file src/parse.py
cross-ai ask --to codex,agy "SQLite 和 DuckDB 哪个适合这个场景？"
cross-ai review --to codex,agy --background
cross-ai status <编号> --wait 300 && cross-ai result <编号>
cross-ai review --to agy --base main --focus "权限和并发" --adversarial
cross-ai transfer --to codex
cross-ai transfer --from codex --to claude
cross-ai quota
cross-ai statusline install
cross-ai rules init --from claude && cross-ai rules apply --dry-run
cross-ai mcp sync            # 只打印要跑的命令；加 --apply 才执行
```

配置（可选）：`~/.cross-ai/config.json`，比如 `{"lang": "en", "quota_warn_percent": 10, "mcp_ignore": ["foo"], "agy_seed_model": "…"}`。

## 设计取舍

- **只读是默认**：Codex `-s read-only`，Claude 只给 Read/Grep/Glob，Antigravity `--mode plan --sandbox`。要对方改文件得明确加 `--write`，而且只能交给一家。
- **发出去之前去掉疑似密钥**：问题、贴的文件和补丁里像 API key、私钥的东西会换成 `[已隐去]`。（对方自己去读工作目录时仍看得到原文。）
- **没审完 ≠ 没问题**：超时、空回答、只交回一份计划，都会明确报「没有完成」。
- **防止绕圈**：被调用的一方不能再调第三家（`CROSS_AI_DEPTH`）。在被调用的子进程里，同步钩子也不往里塞背景。
- **不先说自己的结论**：skill 要求助手只给题目和原始材料，避免对方顺着说。
- **只依赖命令行**：不用各家的 MCP 服务器，它们改得比命令行快，之前就有插件因此每次启动都报错。各家参数和已知的坑记在 [`skills/cross-ai/references/vendors.md`](skills/cross-ai/references/vendors.md)。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试用 `tests/fake_bin` 里的假 `codex` / `claude` / `agy`，不花真实额度。`tests/golden/` 是 v0.1 对同一批假记录导出的 Markdown，改解析逻辑时用它保证导出一个字节都不变（确实要改导出格式时再用 `python3 tests/sync_fixtures.py regen` 重新生成）。

代码结构：`skills/cross-ai/scripts/cross_ai.py` 是命令入口（ask / review / 后台任务 / check）；`xai_common.py` 放共用的小工具（路径、配置、中英文提示、隐去密钥、文件锁）；`xai_transcripts.py` 是三家本机对话记录唯一的解析器，`xai_cards.py` 从它的结果里摘交接卡，`sync/ai_sync.py` 和别的模块都用这两个。同目录下的扩展模块 `xai_transfer.py`、`xai_quota.py`、`xai_rules.py`、`xai_mcp.py` 会被自动加载，各自用 `register(sub)` 加子命令。

## 已知的限制

- 只有 Claude Code → Codex 有官方的整段交接接口。其余方向的 `transfer` 是合成的：工具调用只留一行摘要，超过约 400 KB 的会删掉最早的部分；转到 Antigravity 还要真的调用一次模型（`--confirm-cost`）。
- 同步和 `transfer` 读写的是各家的本机记录格式，它们不是公开接口，版本更新可能要跟着改（读不出来时会有 ⚠ 提示）。
- Antigravity 在 `--print` 模式下不能跑终端命令，复杂的核查交给 Codex 或 Claude 更合适。
- Claude 的额度只有装了 `statusline`、Claude Code 刷新状态栏时才会更新；也可以用 [CodexBar](https://github.com/steipete/CodexBar)。Codex 的额度是最近一次用 Codex 时的数，过了重置时间按满额算。
- 如果你另有脚本把 `CLAUDE.md` 抄给别家，`rules status` 会把抄过去的块报成「手改过」：二者选一个用。

## 致谢

思路参考了 openai/codex-plugin-cc、trailofbits/skills 和 padak/claude-code-kit，详见 [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)。

---

<a id="english"></a>
## English

**cross-ai** lets Claude Code, Codex and Antigravity call each other, review each other's work and hand conversations over, using only each vendor's official CLI and your own logins (no token forwarding, no proxies, no account rotation).

- `cross-ai ask --to codex,agy "…"` asks one or several agents in parallel (read-only by default; `--keep` / `--resume` for follow-ups).
- `cross-ai review --to codex,agy` runs the same patch past several reviewers, renders findings by severity with file:line, and compares them. An incomplete review is reported as incomplete, never as "no findings".
- `cross-ai transfer --to codex|claude|agy` moves a whole conversation to another agent. Claude Code → Codex uses Codex's official `app-server` import; Codex or Antigravity → Claude Code writes a new Claude Code session you open with `claude --resume`; Antigravity → Codex synthesizes that session and imports it the official way; moving to Antigravity seeds a new conversation with one `agy --print` call, so it needs `--confirm-cost`.
- `--background` with `jobs`, `status`, `result` and `cancel` runs long jobs out of the way. `check` shows install and login state.
- `cross-ai quota` shows every quota window of all three (no model calls); Claude's limits come from `cross-ai statusline`, which you install as the Claude Code status line (your previous one keeps showing).
- `cross-ai rules` keeps one master rules file in sync as a managed block in each agent's global instructions; `cross-ai mcp` shows which MCP servers each agent has and adds missing ones through the official `mcp add` commands (dry run by default).
- Optional `sync/ai_sync.py` exports all three agents' local transcripts to Markdown plus a rule-based handoff card per conversation (`HANDOFF.md` has the newest per agent). Through each vendor's hooks, it injects the other two agents' new cards when you switch tools, adds a low-quota warning, and flags it when a vendor's log format stops parsing.

Messages are in Chinese by default; set `CROSS_AI_LANG=en` or `"lang": "en"` in `~/.cross-ai/config.json` for English (most new messages). MIT licensed. Not affiliated with OpenAI, Anthropic or Google.
