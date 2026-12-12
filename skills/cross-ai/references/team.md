# cross-ai 团队协作指南

Claude Code、Codex、Antigravity 都能接手协调。新任务默认由当前客户端主持，日常提问用 `cross-ai ask`。详见[项目偏好、换岗与本机 Orca](orca.md)。

## 第一次使用

```sh
cross-ai team plan --from claude --to codex,agy '检查异常处理和梳理缺失测试'
cross-ai team create --from claude --to codex,agy --max-calls 2 '检查异常处理和梳理缺失测试'
```

这两步都不会调用模型。`plan` 只预览，`create` 保存任务。把下面的 `ID` 换成 **create 返回的编号**。先确认分工、发给其他模型的材料和可用额度。运行后每次调用都会使用相应账户的额度。

```sh
cross-ai team run ID --background
cross-ai team status ID --brief
cross-ai team handoff ID
cross-ai team inbox ID
```

用 `team list --cwd .` 找回当前项目的任务，用 `team status ID --json` 查每次尝试、用量、验证记录和交付物路径。`done` 代表流程走完。还要看 `verdict`，其中 `needs-attention` 表示有意见待核实，`verified` 仅代表指定验收通过。`partial` 或 `blocked` 时先看原因。单次请求也支持 `ask`、`review` 加 `--json --require-all`，只读输入未变时可用 `cross-ai retry ID` 补缺失的回复。

## 选模式和预算

| 创建时的参数 | 适用场景 |
|---|---|
| `--mode auto` 或 `split` | 默认只读。按分句或角色做初步分工，复杂依赖用任务文件。 |
| `--mode review` | 分别审查，保留不同意见。 |
| `--mode council` | 两位不同成员分别提案、隐去署名后互评，第一位汇总分歧，共 5 次调用。文风仍可能暴露作者。 |
| `--mode build` | 分头写入，在独立候选目录集成、验收。可用 `--reviewer agy` 追加复核。 |
| `--mode race` | 同题分别开发和验收。用 `team select ID task1 --reason '验收通过且改动更小'` 选一份，再继续。 |

默认并发 2，单次 900 秒，任务累计运行 3600 秒。用 `--parallel`、`--timeout`、`--seconds` 调整。`--max-calls` 限制模型调度次数，默认只够首轮。`--retries 1` 仅对可重试的只读失败退避重试。`--fix-rounds 1` 允许可归责的验收或审查问题退回重做一次。两者默认关闭，启用后要预留调用次数。`--max-tokens` 按估算和已知回执拦截新调用，实际用量可能超过估算。`--min-quota 20` 要求最近 15 分钟内的额度记录足够，过期先用 `cross-ai quota --refresh`。

## 消息和接管

- 用 `team send ID --to task1 '补充限制'` 留言。成员在下次取任务时收到，也能主动查收。不会强制打断对方正在生成的回答。
- 用 `team ask ID --sender task1 '兼容旧接口吗'` 挂起等待决策。查看收件箱后用 `team reply ID 消息编号 '保留旧接口'` 答复。`team ack ID 消息编号` 只标记阅读。需要重新调用时用 `team resume ID --add-calls 1`，先确认追加额度。
- 明确重试失败项用 `team resume ID --retry task2 --to claude --add-calls 1`，依赖它的旧验收会失效。更换未开工成员用 `team assign ID task1 --to agy`。`team takeover ID --swap` 把新协调者未派出的工作转给上一位协调者，保留已经发出的 Orca 任务。
- `team cancel ID` 请求停止。`team cleanup ID` 只在完成或取消后清理可安全移除的工作树。先保存需要的交付物。任务和消息保存在本机，默认位于 `~/.cross-ai/teams/`。MCP 的 `team_status` 与 `team_inbox` 都只需 `id`，查询不会代为确认消息。

## 并行写代码

在有干净提交的 Git 仓库根目录执行。以下文件放在仓库外，例如 `../plan.json`。依赖用 `needs` 声明，人工决策用 `kind: gate` 并通过 `team resolve ID 任务编号 '决定'` 解锁。每位作者从相同基准开始，依赖传递文字结果，文件在集成阶段汇合。

```json
{
  "goal": "让空输入返回空列表，兼容现有调用方",
  "tasks": [
    {"id":"parser","owner":"claude","kind":"write","prompt":"实现空输入行为","paths":["src/**"]},
    {"id":"tests","owner":"agy","kind":"write","prompt":"覆盖空输入和原有行为","paths":["tests/**"]}
  ]
}
```

```sh
cross-ai team create --from codex --file ../plan.json --max-calls 4 --fix-rounds 1
cross-ai team run ID --write --check 'python3 -m unittest discover -s tests'
```

只在用户授权写入、项目代码和验收命令可信时执行。继续写入时重新提供 `--write` 和 `--check`。验收命令可重复提供，不经过 shell。普通目录从空输出目录开始。Git 工作树（worktree）隔开文件副本，仍共享账号、网络、端口、数据库和 Git 引用。`paths` 在收取成果时核对，无法阻止执行期间的外部操作。冲突会停下。调度器不会自动合入原项目或推送。

对已在远端的同一候选提交，用 `team ci ID --revision 完整提交哈希 --wait 120` 核对 GitHub Checks。失败时若有多名可能的作者，加 `--task parser` 指明负责人。确认后再恢复写入和验收。新提交必须重新核对远端结果。

## 异常退出后如何接手

1. 先运行 `cross-ai team handoff ID`，再用 `cross-ai team status ID --wait 30` 判断原协调进程是否仍在运行。仍在运行时先用 `team pause ID` 等当前派单结束，再换岗。`handoff` 会显示已读但尚未答复的问题编号，消息原文见 `team inbox ID --all`。
2. 协调进程退出后，先核对是否还有成员运行。确认要继续整个任务后用 `team resume ID`。本机仍在运行的普通成员会阻止恢复。Orca 成员按原派单重新连接，回执不明时先查证。已落盘且派发编号一致的只读提问、互评和汇总结果可以取回，不必重复调用。写入、正式审查和本地验收中断后仍应检查现场。没有回执时，无法判断厂商是否计费。
3. 恢复写入前查看原工作目录。重新派发会先保留可安全复制的未提交草稿，备份位置见 `team handoff ID`。预检因敏感文件、越界或备份限制而拒绝时，不消耗新调用。用 `team status ID --json` 核对 `attempts` 中的 `dispatched`、`model`、`tokens` 和 `counted_tokens`。后者在缺少有效回执时可能采用估算。
4. 启用 `--min-quota` 的任务遇到已过预计重置时间的旧读数时会等待。`quota --refresh` 重新读取记录，实际余额以新的厂商回执为准。
5. 已主动查询的远端检查（CI）仍在排队、执行中或结果未知时，任务会暂停。用提示中的 `team ci` 命令再次核对同一提交。此期间 `resume` 无法代替远端确认。
