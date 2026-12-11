# OpenCode 接入设计

建议先支持只读提问和代码审查，再接会话导出、交接和同步。首版针对 OpenCode v2。2026-12-11 调研时，上游 `sst/opencode` 已迁至 `anomalyco/opencode`，最新正式版为 v2.5.1。本次环境的 `command -v opencode` 没有返回路径。以下是根据发行版本和官方文档得出的设计，真机验收另列在末尾。[v2.5.1 发行记录](https://github.com/anomalyco/opencode/releases/tag/v2.5.1)

## 调用与只读边界

- 非交互命令 (non-interactive command) 用 `opencode run --standalone --format json --agent plan --model <provider/model#variant>`。通过标准输入 (stdin) 送入已脱敏的提示，cross-ai 用调用方指定的项目目录定位输入材料。支持重复的 `--file`，首版沿用 cross-ai 已有的附件读取和脱敏，避免直接上传文件原文。`--archived` 可以让脚本会话少打扰用户，但会话依然保存在本机。默认后台服务由不同客户端共享，`--standalone` 启动专用服务，便于控制环境变量与超时。[命令说明](https://opencode.ai/docs/cli/commands/#run) · [发行版帮助](https://github.com/anomalyco/opencode/blob/v2.5.1/packages/cli-rs/crates/cli/tests/fixtures/cli/help/run.txt) · [标准输入处理](https://github.com/anomalyco/opencode/blob/v2.5.1/packages/cli-rs/crates/cli/src/commands/run.rs)
- 逐行 JSON (NDJSON) 是事件流。按 `sessionID` 归组，收集 `text` 事件中的 `part.text`，结合 `step_finish`、`error` 和退出状态判定完成。工具输出、思考文字、等待和重试事件应单独处理。显式续聊用 `opencode run --session <id>`，交互续聊可用 `opencode mini --session <id>`。同一目录可能有并行任务，交接时应按 ID 定位。`run --session` 还允许以不存在的 ID 新建会话，因此续聊前要确认原 ID 存在。[输出实现](https://github.com/anomalyco/opencode/blob/v2.5.1/packages/cli/src/run/noninteractive.ts) · [run 与 mini 命令](https://opencode.ai/docs/cli/commands/)
- 内置计划模式 (Plan) 仍能写计划文件，终端 (shell) 操作受独立权限控制。v2 的 `permissions` 使用有序规则，最后匹配者生效。项目可以定义同名代理和插件。首版应从可信的临时工作目录、专用服务及显式提供的脱敏材料开始，禁用写入、终端、子代理与有副作用的模型上下文协议 (MCP) 工具，并验证实际加载的配置。聚焦代码差异的审查可以在这个模式下完成。允许直接读仓库之前，应验证仓库的配置、插件和继承的设置无法放宽权限。运行器不传 `--auto`。若无法建立只读边界，给出原因并结束调用。[计划代理](https://opencode.ai/docs/agents/#built-ins) · [权限规则](https://opencode.ai/docs/permissions/) · [插件发现](https://opencode.ai/docs/plugins/#discover)

## 会话从哪里读，往哪里写

1. 用 `opencode debug paths db` 发现 SQLite 数据库。常见路径为 `~/.local/share/opencode/opencode.db`，发布通道和 `OPENCODE_DB` 会改变它，也可能返回 `:memory:`。v2.5.1 将会话放在 `session_v2`，消息放在 `session_message`，按 `seq` 排序，助理消息的分段放在 `session_part`，按 `ordinal` 排序，正文数据列存 JSON。同步优先走官方导出。如需跨项目索引，可限版本只读查询元数据并保留预写日志 (WAL) 中的更新。内存库只能向持有它的服务查询。[路径发现](https://opencode.ai/docs/cli/#paths) · [默认位置](https://opencode.ai/docs/troubleshooting/) · [固定版本表结构](https://github.com/anomalyco/opencode/blob/v2.5.1/packages/core/src/session/sql.ts)
2. 在目标项目执行 `opencode session list --format json`，再用 `opencode session export <id>`。导出结构包含 `info` 和 `messages`，需要保留角色、顺序、时间及源 ID。默认导出含原文，`--sanitize` 连用户文本也可能整体遮盖。跨家交接应在本机解析，只保留所需轮次并用 cross-ai 的规则逐段脱敏，工具调用压成摘要。源记录不变。[会话命令](https://opencode.ai/docs/cli/commands/#session) · [导入导出样例](https://github.com/anomalyco/opencode/blob/v2.5.1/packages/cli/test/import-export.test.ts)
3. 写入走 `opencode session import <本地 JSON 文件> --directory <项目>`。三家转入 OpenCode 需要生成兼容的最小导出格式，不能直接交 Claude 或 Codex 的原始文件。用已脱敏的临时文件，保存返回的 ID 并重新导出对照。覆盖同 ID、重复导入和中断重试，尤其要识别“会话已存在”但命令正常结束的情况。服务端导入接口仍标为实验性，格式变化时保留原始会话并报告失败。[导入处理](https://github.com/anomalyco/opencode/blob/v2.5.1/packages/cli/src/commands/handlers/session/import.ts)

## 模块改动与工时

以下按一名开发者、一个 v2 小版本和一种已配置的模型提供方 (provider) 估算，含模拟命令和回归测试。单位为人日。等待账号开通、额外系统或提供方的兼容性验证另计。

| 模块 | 改动与验收点 | 人日 |
|---|---|---:|
| 提问、环境检查 | `cross_ai.py` 注册目标和运行器，`xai_common.py` 增加可执行文件、调用方识别和成本说明。保留自调用、`CROSS_AI_DEPTH`、脱敏和超时处理。检查版本及可用提供方时只展示必要状态。验证只读边界及专用服务的子进程退出。 | 1.5–2.5 |
| 审查 | 复用 Git 范围、补丁收集和现有审查结果解析。输入超过限制时明确报出缺少的上下文。验证空回答、工具被拒、只交计划或返回无效审查 JSON。 | 0.5–1 |
| 记录及交接卡 | `xai_transcripts.py` 增加枚举及解析，继续作为唯一解析入口。`xai_cards.py` 使用已有规范化轮次，补 OpenCode 名称和续聊命令。测试子会话、归档、工具片段、顺序及版本变化。 | 1–2 |
| OpenCode → 三家 | `xai_transfer.py` 复用目标写入器。到 Claude 写合成会话，到 Codex 将合成的 Claude 格式送入官方导入，到 Antigravity 沿用一次种子调用和费用确认。三个方向各验证恢复后的正文和来源标记。 | 0.5–1 |
| 三家 → OpenCode | Claude、Codex、Antigravity 各走已有解析器，再共用 OpenCode 会话生成器和官方导入。验证正反向读回、项目归属、重复导入及临时文件清理。 | 1–2 |
| 同步及钩子 (hooks) | `sync/ai_sync.py` 增加第四家索引、交接卡、水位和解析健康状态。先用导出做增量同步，后加可选的本地服务端插件。它可订阅事件触发刷新，在 `session.hook("context")` 附上别家的近期背景。避免在会永久改写用户输入的 `prompt` 钩子里重复注入。维持 Python 运行时仅用标准库。 | 1–2 |
| 额度 | `xai_quota.py` 将历史使用量和可用额度分开。按提供方显示来源、窗口和采集时间。未知额度不参与“最宽裕”排序。 | 0.5–1 |
| 规则、MCP 与说明 | `xai_rules.py` 在全局 `AGENTS.md` 管理共用块。`xai_mcp.py` 增加第四列、预演及官方添加命令，已有同名项和含密钥项沿用现有处理。同步更新中英命令说明、模拟命令和端到端测试。 | 0.5–1 |

合计 **6.5–12.5 人日**。只读提问与审查约 2–3.5 人日，可以独立验收。

## 额度、规则与插件的取舍

- `opencode stats --json --days 7 --cost` 报告已用量和成本。OpenCode Console 另有实验性接口 `GET /api/experimental/usage/limits`，可通过官方 `opencode api` 客户端访问，范围是该工作区的 Go 订阅与 Console 预算。先验证它在用户选择的登录方式下返回哪些窗口。其他提供方没有统一的剩余额度命令，界面应显示“未知”。同一提供方由多个客户端共用时，不能把额度相加。[统计命令](https://opencode.ai/docs/cli/commands/#stats) · [额度接口](https://opencode.ai/docs/build/api/#usage) · [额度数据结构](https://github.com/anomalyco/opencode/blob/v2.5.1/packages/schema/src/usage-limits.ts)
- 全局规则通常在 `~/.config/opencode/AGENTS.md`，具体配置目录可用 `opencode debug paths config` 发现。检查继承的 `CLAUDE.md`，避免重复附加。MCP 用 `opencode mcp list` 枚举，明确用户级添加时用 `opencode mcp add NAME --global -- CMD ARG…`。先验证列表是否暴露足以重建配置的参数，缺字段时只显示状态。[规则加载顺序](https://opencode.ai/docs/instructions/) · [MCP 配置](https://opencode.ai/docs/mcp-servers/)
- 服务端插件 (server plugin) 支持事件订阅 `ctx.event.subscribe` 及会话钩子。本地插件可从配置目录的 `plugins/` 加载。第一版同步可以只读导出，推迟安装插件。若启用钩子，应为重试、超时和同一轮的多次模型请求做去重，且被 cross-ai 拉起的调用不注入第二次。[插件加载](https://opencode.ai/docs/plugins/) · [服务端插件与钩子](https://opencode.ai/docs/build/plugins/server/)

## 启动实现前的两个决定

1. 是否允许在一台测试机安装 OpenCode v2，以“只读提问和审查”为第一阶段？先用本地模拟提供方验证项目文件、命令权限、插件加载、拒绝路径和超时清理，通过后再用选定模型做小额验收。
2. 第一种实际支持的提供方、模型和登录方式是什么？例如 OpenCode Console 的工作区登录，或用户已有提供方的 API 密钥 (API key)。这决定费用归属、能验证的额度窗口和验收账号。登录由用户在官方客户端完成。
