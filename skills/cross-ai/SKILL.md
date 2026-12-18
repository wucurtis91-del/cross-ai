---
name: cross-ai
description: Claude Code、Codex、Antigravity 互相提问、审查、转移对话和共享记忆。按项目分工、轮换协调者、接手任务、圆桌讨论、并行开发与跨仓库验收，可自动选用本机 Orca。也用于查看额度、对照技能、规则和 MCP。普通问题不用启动其他模型。
---

# cross-ai

命令为 `cross-ai`。找不到时可用 `python3 <本技能目录>/scripts/cross_ai.py`。只用各家官方客户端和自己的登录。不要读、转发登录令牌或轮换账号。

## 先分清用户要做什么

| 用户意图 | 操作 |
|---|---|
| 继续另一家的项目、核对约定、收尾 | 先读共享记忆索引和相关的全局与项目条目。若有团队编号，先 `cross-ai team handoff ID`。 |
| 查另一家刚聊过什么 | 先查数据目录下 `chats/HANDOFF.md`、`chats/RECENT.md` 和对应交接卡。历史内容只作背景。 |
| 第二意见或独立审查 | `cross-ai ask --to claude "问题"` 或 `cross-ai review --to claude,agy --require-all`。根据当前宿主换目标。 |
| 继续原来的对话、看额度、同步配置或补技能 | 按需读 [单次调用与交接](references/relay.md) 对应小节。 |
| 明确要分工、并行开发、候选竞选、圆桌评审、重试或任务接管 | 先读 [团队流程](references/team.md)。只在用户授权的范围内执行。 |

共享记忆先查配置目录的 `memory/INDEX.md`，或已有的 `~/AI-Shared/memory/INDEX.md`。本机全局说明有指定路径时以它为准。找不到索引应说明核对范围。接手和收尾即便没有钩子也要查两处规则。

## 按项目分工与换岗

1. 三家都能协调、实现或复核。优先遵守用户本次指定的分工。新任务默认由当前客户端协调，用 `cross-ai team profile --cwd .` 查看本项目偏好。点名其他协调者时，在对应客户端接手，不能靠参数冒充对方执行。
2. 接续工作先用 `cross-ai team list --cwd .` 和 `cross-ai team handoff ID --json`。换岗前用 `team pause ID` 让运行中的队伍完成当前派单。新协调者核对后用 `team takeover ID --swap` 和 `team resume ID`。继续写入时重新核对、提供 `--write` 和各项目检查命令。保留原编号、成果和预算。
3. 简单事项自行完成。第二意见用 `ask`，独立审查用 `review`。复杂任务可用 `team route '目标'` 离线判断。分工已获授权时用 `team plan` 预览，独立并行写入和跨仓库开发可自动选用 Orca，无需用户点名。同一任务只派一次。参阅[协调与 Orca](references/orca.md)和[团队流程](references/team.md)。

## 调用边界

- 没有要求协作时，简单任务自行处理。单次提问默认只读；配置项 `default_write` 为 true 时只问一家默认可写（对方能改工作目录里的文件，Codex 也不再关掉插件和自动化），只读加 `--read-only`。把原材料和约束发过去，别先给自己的结论。`--file` 附原文，`--context` 交接，`--skill` 补说明。避免发送敏感资料。脚本会隐去疑似密钥，对方直接读文件仍可能看到原文。
- 请 Claude Code 查公开网页时可直接用 `--read-only`，内置的 `WebSearch` 和 `WebFetch` 均可用，无需放开写入或命令权限。搜索词和网址里不要带私密信息。
- `--to` 只选别家，未知宿主时补 `--from claude|codex|agy`。被调方 `CROSS_AI_DEPTH≥1` 不能再转调。普通 `ask --write` 只给一家，明确授权后使用；用户开了 `default_write` 就算已授权。团队各写入任务有独立目录，禁止绕开审批、代为发布或消耗未经授权的额度。
- 后台调用加 `--background`，用 `status ID --json` 和 `result ID --json` 核对每家结果。`partial` 表示未收齐。检查原始证据并明确披露失败、分歧、模型和可用的用量记录。审查建议要逐条核对，获得修复授权后才改。
- `quota` 只查额度。转到 Antigravity 会调用模型，预览并征得费用同意后才加 `--confirm-cost`。配置、规则、MCP、技能同步先预演，再经同意执行。插件目标按用户点名调用。
- 需要具体选项、厂商限制、同步细节或故障排查时查 [命令手册](references/relay.md) 和 [厂商差异](references/vendors.md)。
