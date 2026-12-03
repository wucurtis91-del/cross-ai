#!/usr/bin/env bash
# 安装 cross-ai / Install cross-ai:
#   ./install.sh                 把 skill 链接给 Claude Code、Codex、Antigravity，把 cross-ai 命令放进 ~/.local/bin
#   ./install.sh --lang en       英文版：把 skill 复制到 ~/.cross-ai/skill-en/cross-ai（SKILL.en.md 改名 SKILL.md），
#                                链接这份副本，并在 ~/.cross-ai/config.json 里写 "lang": "en"（--lang zh 换回中文）
#   ./install.sh --sync [选项]   另外注册三家的对话同步钩子（改各家配置前会先备份）；选项原样交给 ai_sync.py install：
#                                --daemon（后台常驻）、--digest（摘要文件）、--home PATH、--python PATH
# 选项顺序随意。不写 --lang 时沿用 CROSS_AI_LANG 或 config.json 里已有的 lang（都没有就是中文）。
# Options can come in any order. Without --lang, CROSS_AI_LANG or the lang in config.json is used (default: Chinese).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
SKILL="$ROOT/skills/cross-ai"
DATA="${CROSS_AI_HOME:-$HOME/.cross-ai}"
CONFIG="$DATA/config.json"
PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "需要 python3（3.9 以上） / python3 (3.9+) is required"; exit 1; }

LANG_OPT=""
SYNC=0
SYNC_ARGS=()
UNKNOWN=""
while [ $# -gt 0 ]; do
  case "$1" in
    --lang)
      [ $# -ge 2 ] || { echo "--lang: en / zh"; exit 1; }
      LANG_OPT="$2"; shift 2 ;;
    --lang=*) LANG_OPT="${1#--lang=}"; shift ;;
    --sync) SYNC=1; shift ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) SYNC_ARGS+=("$1"); UNKNOWN="${UNKNOWN:-$1}"; shift ;;
  esac
done
case "$LANG_OPT" in
  ""|en|zh) ;;
  *) echo "--lang: en / zh（不认识 $LANG_OPT / unknown: ${LANG_OPT}）"; exit 1 ;;
esac

# 读 / 写 config.json 里的 lang（只改这一个键，别的原样保留；文件坏了就不动它）。
# 读的时候和 cross-ai 一样：环境变量 CROSS_AI_LANG 优先
config_lang() {
  "$PY" -I - "$1" <<'EOF'
import json, os, sys
v = os.environ.get("CROSS_AI_LANG") or ""
if not v:
    try:
        with open(sys.argv[1], encoding="utf-8") as f:
            d = json.load(f)
        v = str(d.get("lang") or "") if isinstance(d, dict) else ""
    except (OSError, ValueError):
        v = ""
print("en" if v.strip().lower().startswith("en") else "zh")
EOF
}
set_config_lang() {
  "$PY" -I - "$1" "$2" <<'EOF'
import json, os, sys
path, lang = sys.argv[1], sys.argv[2]
d = {}
if os.path.exists(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.loads(f.read() or "{}")
    except (OSError, ValueError):
        d = None
    if not isinstance(d, dict):
        sys.exit(f"{path} 不是合法的 JSON 对象，没有改动 / is not a valid JSON object; left unchanged")
os.makedirs(os.path.dirname(path), exist_ok=True)
d["lang"] = lang
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(d, f, ensure_ascii=False, indent=2)
    f.write("\n")
os.replace(tmp, path)
EOF
}

LANG_SET="${LANG_OPT:-$(config_lang "$CONFIG")}"
msg() { if [ "$LANG_SET" = "en" ]; then echo "$2"; else echo "$1"; fi; }

if [ -n "$UNKNOWN" ] && [ "$SYNC" != 1 ]; then
  msg "不认识的选项：${UNKNOWN}（ai_sync 的选项要和 --sync 一起写）" "Unknown option: $UNKNOWN (ai_sync options go with --sync)"
  exit 1
fi

# 要链接的 skill：中文就是仓库里这份；英文是一份副本，SKILL.en.md 当 SKILL.md
if [ "$LANG_SET" = "en" ]; then
  LINK_TO="$DATA/skill-en/cross-ai"
  rm -rf "$LINK_TO.tmp"
  mkdir -p "$DATA/skill-en"
  cp -R "$SKILL" "$LINK_TO.tmp"
  mv "$LINK_TO.tmp/SKILL.en.md" "$LINK_TO.tmp/SKILL.md"
  find "$LINK_TO.tmp" -name __pycache__ -type d -prune -exec rm -rf {} +
  rm -rf "$LINK_TO"
  mv "$LINK_TO.tmp" "$LINK_TO"
  echo "English skill copy: $LINK_TO (run ./install.sh again after updating cross-ai)"
else
  LINK_TO="$SKILL"
  rm -rf "$DATA/skill-en/cross-ai"   # 以前装过的英文副本（cross-ai 自己生成的）
fi
if [ -n "$LANG_OPT" ]; then
  # 同步用 --home 换了数据目录的话，那边的 config.json 也写上（钩子读的是那一份）
  CONFIGS="$CONFIG"
  i=0
  while [ $i -lt ${#SYNC_ARGS[@]} ]; do
    a="${SYNC_ARGS[$i]}"
    case "$a" in
      --home=*) h="${a#--home=}" ;;
      --home) i=$((i + 1)); h="${SYNC_ARGS[$i]:-}" ;;
      *) h="" ;;
    esac
    if [ -n "$h" ]; then
      case "$h" in "~"/*) h="$HOME/${h#\~/}" ;; esac
      [ "$h/config.json" = "$CONFIG" ] || CONFIGS="$CONFIGS
$h/config.json"
    fi
    i=$((i + 1))
  done
  while IFS= read -r c; do
    if set_config_lang "$c" "$LANG_OPT"; then
      msg "已在 $c 里写上 \"lang\": \"$LANG_OPT\"" "Set \"lang\": \"$LANG_OPT\" in $c"
    fi
  done <<EOF2
$CONFIGS
EOF2
fi

for dir in "$HOME/.claude/skills" "$HOME/.codex/skills" "$HOME/.gemini/config/skills"; do
  [ -d "$(dirname "$dir")" ] || continue          # 没装这一家就跳过
  mkdir -p "$dir"
  if [ -e "$dir/cross-ai" ] && [ ! -L "$dir/cross-ai" ]; then
    msg "跳过 $dir/cross-ai：已经有同名的真实文件夹，请自己确认后删掉再装" \
        "Skipped $dir/cross-ai: a real folder with that name exists; check it, delete it, then install again"
    continue
  fi
  ln -sfn "$LINK_TO" "$dir/cross-ai"
  msg "已链接 $dir/cross-ai" "Linked $dir/cross-ai"
done

mkdir -p "$HOME/.local/bin"
chmod +x "$SKILL/scripts/cross_ai.py" "$ROOT/sync/ai_sync.py"
ln -sfn "$SKILL/scripts/cross_ai.py" "$HOME/.local/bin/cross-ai"
msg "已安装命令 ~/.local/bin/cross-ai" "Installed the command ~/.local/bin/cross-ai"
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) msg "提示：~/.local/bin 不在 PATH 里，把 export PATH=\"\$HOME/.local/bin:\$PATH\" 加进 shell 配置" \
         "Note: ~/.local/bin is not on PATH; add export PATH=\"\$HOME/.local/bin:\$PATH\" to your shell config" ;;
esac

if [ "$SYNC" = 1 ]; then
  "$PY" -I "$ROOT/sync/ai_sync.py" install ${SYNC_ARGS[@]+"${SYNC_ARGS[@]}"}
fi

echo
"$PY" -I "$SKILL/scripts/cross_ai.py" check || true
