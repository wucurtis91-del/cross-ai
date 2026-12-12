# 协调者轮换与本机 Orca

## 先定分工

Claude Code（`claude`）、Codex（`codex`）和 Antigravity（`agy`）可担任协调者、作者或复核者。当前对话默认协调新任务。`--from` 可指定计划中的协调者，实际执行时要在对应客户端接手。接管保留同一台电脑、同一 Cross-AI 数据目录中的任务记录，不会迁移完整聊天、登录或权限。

| 任务 | 处理方式 |
|---|---|
| 小改动 | 当前客户端直接完成 |
| 征求意见、独立复核 | `cross-ai ask` 或 `cross-ai review` |
| 只读分工、圆桌、单作者或同仓库串行修改 | Cross-AI 原有调用方式（`relay`） |
| 多个可并行的写入任务、跨仓库联调 | 自动选择本机 Orca 管理作者。Cross-AI 统一记录分工、额度、提问、验收和复核 |

`cross-ai team route '并行开发接口和客户端'` 只给出建议。`team plan` 和 `team create` 也不调用模型。默认 `--mode auto` 仍然只读。需要写入时用 `--mode build`、`--mode race` 或明确的 `write` 任务，先检查计划、权限和预算。`--parallel 1` 下自动模式使用 `relay`。同一个写入任务只交给一个调度方。

## 各项目可以不同

在仓库根目录运行。以下是可选的配置示例，`--save` 替换此项目的偏好，保存在本机数据目录的 `profiles/`，不写进项目。

```sh
cross-ai team profile --save --from claude --to codex,agy,claude --reviewer agy --backend auto
cross-ai team profile
cross-ai team plan --mode build '为解析器支持空输入'
```

`--from` 在项目偏好中只用于识别不到客户端时。当前客户端从成员顺序中自动移除。上例中，Claude 主持时由 Codex 开发、Antigravity 复核。换成 Codex 主持时，开发交给 Claude。Antigravity 主持时它不再受派复核。保存的复核者只对未指定成员的 `build` 模板生效。本次的 `--to`、`--reviewer`、任务文件和 `--backend` 优先。`cross-ai team profile --clear` 恢复默认，不改已创建的任务。

## 从另一家接手

1. 用 `cross-ai team list --cwd .` 找原任务，核对 `cross-ai team handoff ID --json` 中的目标、负责人、未答问题、已验收版本和剩余额度。ID 指 `team create` 保存的编号。
2. 原调度器还在运行时，用 `cross-ai team pause ID` 等当前工作结束，再用 `cross-ai team status ID --wait 30` 检查。暂停保留交付。已有进程持有执行权时不能强行换人。进程中断则先核实还有哪些成员在运行。
3. 新客户端执行 `cross-ai team takeover ID --swap`。识别不到身份时补 `--from claude` 等。新协调者尚未派出的工作换给上一位协调者，移除不适用于新成员的模型参数。已完成工作保留原署名，已经发给 Orca 的工作按原派单继续接收结果。省略 `--swap` 时，若有冲突需先用 `team assign` 调整。
4. 如有提问，用 `cross-ai team inbox ID --all` 查看，`cross-ai team reply ID 消息编号 '答复'` 后再继续。Orca 提问会在继续时由原派单转达，普通只读追问可能要追加调用。上次检查命令只供核对，接手方须确认来源和适用性后再明确传入。首次执行用 `team run`，其余用 `team resume`。

```sh
cross-ai team resume ID --write --check 'python3 -m unittest discover -s tests'
cross-ai team status ID --json
```

## 两个仓库，一张任务单

用仓库外的 `../plan.json` 定义任务。`main` 是当前仓库，其他名称必须由协调者从命令行绑定。计划文件不能自带目录、执行命令或权限。

```json
{
  "goal": "空列表的接口响应与客户端展示一致",
  "tasks": [
    {"id":"api","owner":"codex","kind":"write","prompt":"调整空列表响应","paths":["src/**"]},
    {"id":"ui","owner":"agy","repo":"web","kind":"write","prompt":"处理空列表","paths":["src/**"]}
  ]
}
```

```sh
cross-ai team doctor --cwd .
cross-ai team doctor --cwd ../web
cross-ai team plan --from claude --file ../plan.json --repo web=../web
cross-ai team create --from claude --file ../plan.json --repo web=../web --fix-rounds 1 --max-calls 3
cross-ai team run ID --write --check 'python3 -m unittest discover -s tests' --check-in 'web=npm test'
```

将示例测试换成各项目实际可信的检查命令。需要联调时，可在检查命令参数中用 `{repo:main}`、`{repo:web}` 引用集成后的候选目录。每次运行都要给两边的检查。两边都集成后才开始验收，返工只重派能定位的作者，随后重新验收。`verified` 仅说明指定检查通过。工作树隔离文件，不隔离网络、系统权限或 Git 引用。检查实际补丁后再决定合并和发布。

## Orca 可用性和中断

- `team doctor --json` 只检查本机运行时和已登记的工作区。`ready` 不保证成员登录或剩余额度。先打开 Orca 工作区并登记需要的项目。macOS 会查找用户和系统的应用程序目录，也可用 `CROSS_AI_ORCA` 指定 CLI 绝对路径。只连接本机。
- `--backend auto` 在首次派发前预检失败时切到 `relay` 并记录原因。`--backend orca` 要求 Orca 可用，`--backend relay` 固定走 Cross-AI。需要明确使用哪种权限配置时请指定后端。Orca 作者沿用 Orca 自身的客户端和审批设置。
- `team status ID --json` 和 `team handoff ID --json` 可追踪派单。项目目录刚创建时会等待索引。回执丢失用 `resume` 复查原记录，不要新建任务或直接重试。无法确定是否已派发时会暂停，先核对 Orca 原任务。确认返工消息未生效才会在原目录为同一作者新开工作。模型用量缺少回执时按估算记账，供应商账单以实际记录为准。
- `team cancel ID` 针对本任务请求停止。检查交付并保留所需版本后，用 `team cleanup ID` 释放本任务可释放的成员与控制终端，移除可安全清理的工作树。保留脏目录和本地任务记录。其他限制见[团队流程](team.md)。
