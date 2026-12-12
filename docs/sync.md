# 对话同步（`sync/ai_sync.py`）

[← README](../README.md) · [English](sync.en.md)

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

钩子收到工作目录或工作区地址时，优先附上同一目录的对话，再附同一棵 Git 工作树（worktree）里的其他对话。还有空位才按时间补入其他项目的动态。只把实际附上的对话和记忆标为已读，超过条数限制的内容下次发消息时仍有机会附上。

每次触发先增量同步，最多约 2 秒：超过 8 MB 的记录和 `.zst` 压缩记录不在钩子里读，交给后台的 `ai_sync.py once`，下一次触发时附上（所以几百 MB 的长对话也不会拖慢钩子）。发消息时（Stop 只同步），附上另外两家在「这段对话上次附过之后」的新动态（按每段对话已经附过的版本算，同步慢了一步的动态下一次照样附上）：最多 3 段对话（配置项 `inject_max_items`），其中前两段用交接卡（合计不超过 2500 字），其余的用几行摘要（标题、最后一句、完整记录在哪）；外加那两家新记下的记忆（最多 3 条，每条一句话）。一段对话第一次触发时往回看 30 分钟。Antigravity 同一轮里重复触发不重复附（同一轮按 `lastUserInput` 认，只记哈希；`Stop` 之后、或同一句话隔了 10 分钟以上，算新的一轮）。被 cross-ai 调起的子进程里（`CROSS_AI_DEPTH` ≥ 1）什么都不做。钩子出错（包括配置写错类型）只记日志，照样输出那家要的空结果，不会让那家报错。

另外两句可能附上的：某家记录读不出来的 ⚠ 提示（每家每天一次）；你这家最紧的额度窗口只剩配置项 `quota_warn_percent`（默认 15）% 或更少时的额度提醒（带重置时间、另外两家剩多少、建议 `cross-ai transfer --to <最宽裕的一家>`；同一窗口重置前只提醒一次；Antigravity 只看配置项 `agy_quota_group` 那组模型，默认 Gemini）。额度提醒只读缓存，不起进程；`watch` 每 10 分钟刷新一次缓存。

**记忆**：各家自己记下的长期笔记。默认 Claude `~/.claude/projects/*/memory/*.md`（不含 `MEMORY.md`），Codex `$CODEX_HOME/memories/**/*.md`（目录存在时；不含 `raw_memories.md`），Antigravity 没有默认；用配置项 `memory_globs` 改。每条只取一句话（YAML 头里的 `description`，否则第一行）。

### 单向记忆镜像 (one-way memory mirror)

切换应用后，可以从共享数据目录的 `memory-mirror/INDEX.md` 打开完整笔记。镜像默认关闭。在 `$CROSS_AI_HOME/config.json` 中选择来源即可启用。例如，下面的配置收录 Codex 记忆，以及 Claude 中目录名以 `-work-` 开头且不含 `-private` 的项目。

```json
{
  "memory_mirror": {
    "sources": ["claude", "codex"],
    "claude_include": ["-work-*"],
    "claude_exclude": ["*-private*"],
    "destination": "memory-mirror"
  }
}
```

```bash
cross-ai sync memory --dry-run   # 预演新增、更新、移除、跳过及原因
cross-ai sync memory             # 执行，并核对已有副本
cross-ai sync status             # 查看来源、目录、上次收录和跳过的数量
```

- `sources` 可选 `claude`、`codex`、`agy`（也认 `antigravity`）。沿用各家的 `memory_globs` 与排除规则。Antigravity 需要先配置记忆路径。移除 `memory_mirror` 或清空 `sources` 会停止同步，已生成的镜像仍可阅读。
- 两个 Claude 筛选项都可省略。通配符 (glob) 匹配 `memory` 上一级项目目录的名称，区分大小写，排除优先。自定义路径中没有 `memory` 目录时，使用笔记所在目录。目标目录默认是数据目录下的 `memory-mirror/`，相对路径从数据目录算起，也可指定绝对路径。
- 索引按应用和 Claude 项目分组，显示笔记的 `description` 或第一行正文。不同位置的同名项目各有目录和标题。完整笔记逐字节复制。路径或全文触发现有密钥检测时整份跳过，报告说明原因。
- 请在来源应用里编辑。源笔记被删除、移出选择范围或后来含有疑似密钥时，会移除清单 (manifest) 中的原样副本。手改过的副本保留在原处，报告列为跳过，索引也会移除它的链接。要恢复同步，先移走手改副本，再运行 `cross-ai sync memory`。目标里已有的非托管文件保留，包括恰好同名的文件。
- 增量同步 (incremental sync) 比较所选源文件的路径、修改时间和大小。钩子 (hook) 把有变化的镜像交给后台的 `once` 处理。手动命令会重新核对内容。副本、索引和 `manifest.json` 均使用原子写入 (atomic write)，中断后再次运行即可接续。清单包含本机源路径及源文件、副本的 SHA-256 哈希值 (hash)。如果目标已有自己的 `INDEX.md` 或 `manifest.json`，请选择独立目录。

**摘要文件**（`--digest`，可选）：配置项 `digest` 还没设时设成 `~/.claude/rules/cross-ai-recent.md` 和 `~/.gemini/config/rules/cross-ai-recent.md`（只给装了的那家）。每次同步写一份「另外两家最近的对话（最多 6 段）和新增记忆（最多 8 条）」，不超过 6 KB；Antigravity 那份开头带 `trigger: always_on`。这样不靠钩子，每次对话也能读到。同名文件不是 cross-ai 写的就不覆盖；`uninstall` 只删带 cross-ai 标记的。

**⚠ 健康提示**：每家最近 3 天里有动静、大于 1 KB 的最新记录，如果解析或导出出错、解析出 0 个回合（刚打开、还没说话的对话不算），或者有记录文件却一个会话都列不出来，`RECENT.md` 顶上、`status` 里都有 ⚠，钩子每天提醒一次。多半是那家升级改了格式，更新 cross-ai 后自动恢复。

**后台常驻**（`--daemon`，可选；钩子本身已经会同步）：

- macOS：`~/Library/LaunchAgents/com.cross-ai.sync.plist`，装好直接加载，日志在 `~/.cross-ai/sync/watch.log`。
- Linux：写 `~/.config/systemd/user/cross-ai-sync.service`，启用命令（`systemctl --user daemon-reload && systemctl --user enable --now cross-ai-sync.service`）打印出来由你自己运行。
- Windows：只打印一行 `schtasks` 建议（实验性，没测过）。
- macOS 和 Linux 的常驻任务会记下安装时的 `PATH`：launchd / systemd 默认的 `PATH` 很短，找不到装在 Homebrew、conda 等地方的 `zstd`（读 Codex 压缩过的旧记录要用）。之后把这些工具挪了地方，重跑一次 `install --daemon`；在 Linux 上还要再运行它提示重载并重启单元的 `systemctl --user daemon-reload && systemctl --user restart cross-ai-sync.service`，才会用上新的 `PATH`。

**`--home PATH`**：数据目录不用默认的 `~/.cross-ai` 时用。它会写进钩子命令（`/usr/bin/env CROSS_AI_HOME=… python3 -I …/ai_sync.py hook …`，钩子不一定继承你 shell 里的环境变量）和后台常驻；`uninstall` 不写 `--home` 时从装好的钩子命令里认出这个目录（写同一个也行），`cross-ai statusline install` 和 `cross-ai check` 也跟着用它，已经装好的 cross-ai 状态栏在 `install --home` 时改成写到这个目录（钩子在那里读额度）。`--python PATH` 指定钩子和常驻任务用哪个 Python（默认就是运行 install 的那个）。

**给包装脚本用**：`import ai_sync; ai_sync.hook_context(host, event, payload)` 返回钩子要附上的文字（不打印），`host` 是 `claude` / `codex` / `agy`，`event` 是 `prompt` / `pre` / `stop`。
