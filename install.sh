#!/usr/bin/env bash
# 安装 cross-ai：
#   ./install.sh                 把 skill 链接给 Claude Code、Codex、Antigravity，把 cross-ai 命令放进 ~/.local/bin
#   ./install.sh --sync          另外注册三家的对话同步钩子（改各家配置前会先备份）
#   ./install.sh --sync --daemon macOS 上再装一个后台常驻同步（可选；钩子本身已经够用）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
SKILL="$ROOT/skills/cross-ai"
PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "需要 python3（3.9 以上）"; exit 1; }

for dir in "$HOME/.claude/skills" "$HOME/.codex/skills" "$HOME/.gemini/config/skills"; do
  [ -d "$(dirname "$dir")" ] || continue          # 没装这一家就跳过
  mkdir -p "$dir"
  if [ -e "$dir/cross-ai" ] && [ ! -L "$dir/cross-ai" ]; then
    echo "跳过 $dir/cross-ai：已经有同名的真实文件夹，请自己确认后删掉再装"
    continue
  fi
  ln -sfn "$SKILL" "$dir/cross-ai"
  echo "已链接 $dir/cross-ai"
done

mkdir -p "$HOME/.local/bin"
chmod +x "$SKILL/scripts/cross_ai.py" "$ROOT/sync/ai_sync.py"
ln -sfn "$SKILL/scripts/cross_ai.py" "$HOME/.local/bin/cross-ai"
echo "已安装命令 ~/.local/bin/cross-ai"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "提示：~/.local/bin 不在 PATH 里，把 export PATH=\"\$HOME/.local/bin:\$PATH\" 加进 shell 配置" ;; esac

if [ "${1:-}" = "--sync" ]; then
  shift
  "$PY" -I "$ROOT/sync/ai_sync.py" install "$@"
fi

echo
"$PY" -I "$SKILL/scripts/cross_ai.py" check || true
