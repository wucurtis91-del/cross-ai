# 安装细节和卸载

[← README](../README.md) · [English](install.en.md)

## 安装方式

```bash
./install.sh                         # 只装互相调用
./install.sh --sync                  # 再装对话同步（改各家配置前会先备份）
./install.sh --sync --daemon --digest  # 同步 + 后台常驻 + 摘要文件
./install.sh --lang en               # 英文界面和英文 skill
```

## 安装脚本做的事

- 把 `skills/cross-ai` 链接到 `~/.claude/skills/cross-ai`、`$CODEX_HOME/skills/cross-ai`（默认 `~/.codex`）、`~/.gemini/config/skills/cross-ai`（没装的那家跳过）。
- 把 `cross-ai` 命令链接到 `~/.local/bin/cross-ai`（不在 PATH 里会提示）。
- 这几个位置已经有东西、又不是 cross-ai 建的（你自己的文件、文件夹，或指向别处的链接）就跳过，原样不动；cross-ai 以前建的链接会更新。
- `--lang en`：把 skill 文件夹复制一份到 `~/.cross-ai/skill-en/cross-ai`（设了 `CROSS_AI_HOME` 就在那下面），把 `SKILL.en.md` 改名成 `SKILL.md`，三家链接的是这份副本；并在 `config.json` 里写 `"lang": "en"`。`--lang zh` 换回中文（删掉副本，写 `"lang": "zh"`）。不写 `--lang` 时沿用环境变量 `CROSS_AI_LANG` 或 `config.json` 里已有的语言。更新 cross-ai 之后，用英文的话再跑一次 `./install.sh`，副本才会跟着更新。
- `--sync` 之后的其余选项原样交给 `ai_sync.py install`（`--daemon`、`--digest`、`--home PATH`、`--python PATH`，见[对话同步](sync.md)）。选项顺序随意；不带 `--sync` 时写这些选项会报错。
- 最后跑一次 `cross-ai check`。

装了同步之后，Codex 要你亲自信任新钩子一次：命令行里输入 `/hooks`，桌面版在 设置 > Hooks。

卸载：`python3 sync/ai_sync.py uninstall`（去掉钩子、后台常驻、摘要文件），`cross-ai statusline uninstall`，`cross-ai rules remove`，再删掉上面那几个链接。
