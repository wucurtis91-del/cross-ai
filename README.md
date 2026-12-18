# Cross-AI

[English](README.en.md) · [安装](#安装) · [团队协作](skills/cross-ai/references/team.md) · [Orca 社区插件](https://orca.dev/plugins/wucurtis91-del/cross-ai-handoff) · [![测试](https://github.com/wucurtis91-del/cross-ai/actions/workflows/test.yml/badge.svg)](https://github.com/wucurtis91-del/cross-ai/actions/workflows/test.yml)

**让 Claude Code、Codex 和 Antigravity 共用一张任务单。**

比如，Claude 负责协调，Codex 给搜索接口加分页，Antigravity 负责复核。中途换人带队，接手的助手能看到谁在做哪项任务、哪些检查已通过，还有什么问题等着答复。三家都可以协调、实现或复核。

Cross-AI 使用各家的官方命令行和你自己的登录。需要切换应用时自动带上最近的对话背景，可以另外开启[对话同步](docs/sync.md)。

安装后可以先离线预览这份分工。下面的命令不会调用模型，也不会修改项目文件。

```sh
cross-ai team plan --mode build --from claude --to codex --reviewer agy \
  '给搜索接口加分页'
```

![cross-ai 演示：在 Codex 里改到一半，切到 Claude Code 发第一句话时，钩子自动附上 Codex 那边的交接卡和额度提醒；再看三家剩余额度，把对话整段转到 Codex](docs/demo/demo.zh.gif)

<sub>动图里的终端输出是 cross-ai 真实运行出来的（[docs/demo/make_demo.py](docs/demo/make_demo.py) 用测试替身在临时目录里跑）；对话内容和额度数字是编的。</sub>

[更新记录](CHANGELOG.md) · [独立工作区与验收](docs/team-workspaces.md) · [换岗与跨仓库协作](skills/cross-ai/references/orca.md)

## 在 Orca 里接手工作

切到另一个助手时，可以先问它「哪些任务已经完成？谁在等我答复？」[Cross-AI Handoff](https://orca.dev/plugins/wucurtis91-del/cross-ai-handoff) 是可选的 Orca 社区插件。它只读取 Cross-AI 的团队状态和发给协调者的未读消息。查看消息会保留未读状态，实际换人带队仍用 [Cross-AI 命令行](skills/cross-ai/references/orca.md)。

1. 在运行助手的主机上按[安装说明](#安装)获取主分支版本。运行 `cross-ai mcp serve --help`，确认有 `--handoff-only`。旧标签 `v0.2.1` 不包含这个选项。
2. 使用 Orca 1.4.276 或更高版本，按[插件安装说明](https://github.com/wucurtis91-del/cross-ai-handoff#install-in-orca)核对命令和权限。团队数据可能含项目路径和消息正文，只给信任的助手开放。
3. 在项目目录运行 `cross-ai team list --cwd . --json`，把已有的 Cross-AI 团队编号交给助手。Orca 的 Run 编号不能替代它。

独立并行开发也可以使用本机 Orca 管理工作区，无需安装这个插件。相关的两项说明改进已合并到 Orca 主分支，分别是[切换任务组时的解绑提示](https://github.com/stablyai/orca/pull/65977)和[MCP 服务的插件开发指南纠错](https://github.com/stablyai/orca/pull/65980)。

## 能做什么

**互相调用**（`cross-ai` 命令，加上三家都能读的 skill）

- `ask`：把问题或整块活交给另一家，或几家同时问同一个问题。默认只读；`--keep` / `--resume` 接着追问。
- `review`：让一家或几家审查 git 里的改动，按严重程度排、带文件和行号；几家时再给一份「对照」。
- `transfer`：把一段对话整段转到另外任何一家接着聊（三家之间六个方向）。
- `--background` + `jobs` / `status` / `result` / `cancel`：大任务放后台。
- `quota` + `statusline`：三家每个额度窗口还剩多少、什么时候重置、哪家最宽裕（不花额度）。
- `rules`：一份母本规则同步进三家的全局说明。
- `mcp`：三家各配了哪些 MCP 服务器的对照表，缺的用各家官方命令补上。
- `skills`：三家的 skill 不用放在同一个文件夹：对照每个 skill 三家有没有、内容一不一样，缺的复制或链接过去；交接时（`ask --skill`、`transfer`、交接卡）把对方没有的 skill 说明一起带上。
- `check`：三家装了没、登录了没。

**对话同步**（可选，`sync/ai_sync.py`）

- 把三家存在本机的对话增量导出成 Markdown，每段对话再摘一张交接卡（不经过模型），三家各自最新的一张汇总在 `HANDOFF.md`。
- 可选的单向记忆镜像 (one-way memory mirror) 让你切换应用后从共享目录打开完整笔记。详见[同步说明](docs/sync.md)。
- 通过各家官方钩子：你切到另一家、发出第一句话时，把另外两家的新动态（交接卡、新记下的记忆）当作背景附上；这一家额度快用完时附一句提醒。
- 可选的摘要文件放进 Claude Code / Antigravity 每次都会读的规则目录。
- 哪一家的记录突然读不出来（多半是那家升级改了格式），会有 ⚠ 提示，不会悄悄停掉。

## 安装

需要 Python 3.9+（只用标准库）、git，以及你要用的那几家命令行（[Codex CLI](https://developers.openai.com/codex/cli)、[Claude Code](https://claude.com/claude-code)、[Antigravity CLI](https://antigravity.google/)），各自先登录好。macOS 和 Linux；Windows 是实验性的，没测过。

```bash
git clone https://github.com/wucurtis91-del/cross-ai.git
cd cross-ai
./install.sh                         # 只装互相调用
./install.sh --sync                  # 再装对话同步（改各家配置前会先备份）
```

装了同步之后，Codex 要你亲自信任新钩子一次：命令行里输入 `/hooks`，桌面版在 设置 > Hooks。
安装脚本具体做了什么、英文界面、后台常驻、怎么卸载：见 [docs/install.md](docs/install.md)。

## 常用命令

在任何一家里直接说「让 Codex 和 Antigravity 一起 review 一下」「问问 Gemini 怎么看」「转到 Codex 接着聊」，助手会照 skill 的说明去调。也可以自己在终端里用：

```bash
cross-ai ask --to codex "这个正则有没有回溯爆炸的风险？" --file src/parse.py
cross-ai ask --to codex,agy "SQLite 和 DuckDB 哪个适合这个场景？"   # 几家同时问
cross-ai review --to codex,agy                # 几家同时审查没提交的改动，最后给一份对照
cross-ai transfer --to codex                  # 当前这段对话整段转到 Codex 接着聊
cross-ai quota                                # 三家剩余额度，不花额度
cross-ai mcp serve                            # 让 MCP 客户端调用只读工具
cross-ai mcp serve --handoff-only             # 只开放团队状态和未读消息
cross-ai check                                # 三家装了没、登录了没
```

全部命令和选项：[docs/commands.md](docs/commands.md)。

## 和同类项目的区别

| | cross-ai | 只做「第二意见」的插件 | 统一代理 / 中转（CLIProxyAPI 等） |
|---|---|---|---|
| 三家互相调用（谁都能调另外两家） | ✓ | 多数只从 Claude 调出去 | ✓，但要把登录令牌交给代理 |
| 几家同时审查 + 对照 | ✓ | 部分 | — |
| 对话同步、切换时自动带上背景 | ✓ | — | — |
| 整段交接到另一家 | ✓（Claude Code → Codex 走官方接口，其余方向合成会话） | 仅 Codex 官方插件（Claude Code → Codex） | — |
| 三家额度、共用规则、MCP 和 skill 对照 | ✓ | — | — |
| 登录 | 各家官方客户端自己的登录 | 同左 | 抽出 OAuth 令牌转发，违反多家条款，有封号风险 |

## 原则

- **只用官方命令行和各自的登录**：不读、不转发登录令牌，不搭代理，不轮换账号。
- **默认只读**。单独问一家时可用 `--write` 或配置 `default_write` 允许改文件。审查始终只读。Claude Code 在只读时也能搜索、读取公开网页。
- **发出去之前去掉疑似密钥**：问题、贴的文件、补丁里像 API key、私钥的东西换成 `[已隐去]`。
- **没审完 ≠ 没问题**：超时、空回答、只交回一份计划，都明确报「没有完成」。
- **改你的配置前先备份**，能预演的都先预演；手改过的东西不覆盖。

完整的设计取舍和做不到的事：[docs/reference.md](docs/reference.md)。

## 文档

| | |
|---|---|
| [命令](docs/commands.md) | ask、review、后台任务、transfer、quota、rules、mcp、skills、check 的全部选项 |
| [对话同步](docs/sync.md) | 导出、交接卡、钩子、记忆、摘要文件、⚠ 提示、后台常驻 |
| [安装细节和卸载](docs/install.md) | `install.sh` 做的每一件事、英文界面、卸载 |
| [配置、设计取舍、限制和测试](docs/reference.md) | `config.json`、环境变量、为什么这样设计、做不到的事、怎么跑测试 |
| [各家命令行细节](skills/cross-ai/references/vendors.md) | 三家命令行的参数、记录格式和踩过的坑 |

## 致谢

思路参考了 openai/codex-plugin-cc、trailofbits/skills 和 padak/claude-code-kit，详见 [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)。MIT 许可。与 OpenAI、Anthropic、Google 都没有关系。
