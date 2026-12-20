# 配置、设计取舍、限制和测试

[← README](../README.md) · [English](reference.en.md)

## 配置：`~/.cross-ai/config.json`

全部可选。文件不在或坏了就当是空的。

| 键 | 默认 | 作用 |
|---|---|---|
| `lang` | `"zh"` | 界面语言：`"en"` 是英文（环境变量 `CROSS_AI_LANG` 优先）。英文模式下发给对方的提示也是英文 |
| `default_models` | — | `{"codex": "…", "claude": "…", "agy": "…"}`：没写 `--model` 时用（键也认 `antigravity`、`gemini`） |
| `allow_commands` | — | 每次都放行的命令开头（字符串或列表），和 `--allow-cmd` 合并 |
| `default_write` | `false` | `true`：`ask` 只交给一家时默认可写，同 `--write`（对方能改工作目录里的文件，Codex 的插件、apps、自动化和 MCP 服务器不再关掉）。几家同时问、`review`、团队派单和 MCP 的 `ask` 仍只读；`--read-only` 单次关掉；工作区已有写入任务时这次改为只读 |
| `agy_seed_model` | — | `transfer --to agy` 那一次调用用的模型（没有就用 `default_models` 的 agy） |
| `quota_warn_percent` | `15` | 额度剩到这个百分比或更少时提醒 |
| `agy_quota_group` | `"Gemini"` | 额度提醒看 Antigravity 哪组模型（组名包含它就算；`""` 或 `null` 表示全部） |
| `statusline_chain`、`statusline_prev` | — | `statusline install` 自己写的：原来的状态栏命令和设置，`uninstall` 用来恢复 |
| `mcp_ignore` | — | `mcp status` / `sync` 不管的服务器名（列表或逗号分隔） |
| `skills_ignore` | — | `skills sync` 不管的 skill 名（字符串或列表，可以用 `*` 通配） |
| `scheduled_title_prefixes` | — | 标题以这些开头的对话算自动任务（一个字符串或字符串列表） |
| `memory_globs` | 见[对话同步](sync.md)的「记忆」 | `{"claude": [glob…], "codex": […], "agy": […]}`：支持 `~`、`$VAR`、`**`，`!` 开头的是排除（不带 `/` 的只比文件名）；写了哪家就盖过哪家的默认 |
| `digest` | — | `{"claude": 路径, "agy": 路径}`：摘要文件写到哪（`install --digest` 会设默认值） |
| `inject_max_items` | `3` | 钩子每次最多附几段别家的对话（0–20；0 表示不附对话，只附新增的记忆和提醒） |

环境变量：`CROSS_AI_HOME`（数据目录，默认 `~/.cross-ai`）、`CROSS_AI_LANG`（`en` / `zh`）、`CODEX_HOME`（默认 `~/.codex`）、`CROSS_AI_CODEXBAR`（CodexBar 命令行装在别处时）、`CROSS_AI_DEPTH`（cross-ai 自己设给子进程，≥ 1 时不能再转调）。

数据目录里还有：`calls.jsonl`（调用记录）、`jobs/`、`quota/`、`transfers/`（给 Antigravity 读的记录，最多留 20 份）、`sync/`（同步状态、交接卡数据、锁）、`rules.md`、`skill-en/`、`backups/skills/`（`skills sync` 换下来的 skill）、`plugins/`（本机插件目标，见下）、`speed/`（各会话的输出速度，QuotaIsland 读，留一天）。

## 本机插件目标：`~/.cross-ai/plugins/*.py`

只给自己这台电脑加的 `--to` 目标（比如本机跑的模型），写成插件放在数据目录的 `plugins/` 里，不用改仓库。cross-ai 每次启动按文件名顺序加载这里的 `*.py`（`_` 或 `.` 开头的不加载）；某个插件坏了、缺字段、名字和已有的重了，提示一句跳过，不影响别的。

插件目标一律当作**没有工具的模型**：只能 `ask` / `review`，读不了文件、跑不了命令、没有会话。所以 `--write`、`--resume` 直接报错，`--keep`、`--allow-cmd` 对它不起作用；问题前面会加一句「你没有工具，只根据贴进来的文字回答」；`--file` / `--context` 没贴进去的会在标准错误里列出；审查时 diff 必须整段贴进问题，超过 8 万字就不发给它（只问它一家时报错，和别家一起时它那一节写「没有完成」）。`transfer`、`quota`、`rules`、`mcp` 不认插件目标。

每个文件定义一个 `TARGET`：

```python
def run(prompt, opts):          # opts 有 model、effort、timeout、cwd 等（--model 没写时是 default_models 里配的）
    ...
    return {"ok": True, "answer": "回答正文", "model": "模型名", "tokens": 123}
    # 失败：{"ok": False, "error": "给人看的原因", "incomplete": "没完成的简短原因（可选）"}

TARGET = {
    "key": "mymodel",                     # --to 用的名字：小写字母开头，字母、数字、- 和 _
    "name": "My model",                   # 显示名
    "run": run,
    "aliases": ["mm"],                    # 可选：--to 也认的名字
    "help": ("中文说明", "English help"), # 可选：写在 --to 帮助里
    "free": True,                         # 可选：花费那行写「免费」
    "cost_base": 0,                       # 可选：启动开销（token），估花费用
    "check": lambda: "在运行",            # 可选：cross-ai check 里这一行
}
```

`run` 抛出的异常会变成这一家的失败，不会让整个调用崩掉；回答和报错里疑似密钥的东西照样隐去。配置项 `default_models` 也认插件的名字和别名。插件是普通 Python 代码，和 `config.json` 一样只放你自己写的、信得过的。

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
- **认「用到的 skill」靠记录里的痕迹**：Claude 的 Skill 工具和 `/skill` 命令、读过的 `…/<名字>/SKILL.md`。模型凭记忆照着做、没读文件的认不出来；项目里的 skill（`.claude/skills`、`.agents/skills`）不在 `skills status` / `sync` 的范围里。插件 skill 在三家叫法不同（Claude 是「插件:名字」），对不上号。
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

代码结构：`skills/cross-ai/scripts/cross_ai.py` 是命令入口（ask / review / 后台任务 / check）；`xai_common.py` 放共用的小工具（路径、配置、中英文、隐去密钥、文件锁、后台进程）；`xai_transcripts.py` 是三家本机对话记录唯一的解析器，`xai_cards.py` 从它的结果里摘交接卡；扩展模块 `xai_transfer.py`、`xai_quota.py`、`xai_rules.py`、`xai_mcp.py`、`xai_skills.py` 被自动加载，各自用 `register(sub)` 加子命令；`sync/ai_sync.py` 是同步和钩子。
