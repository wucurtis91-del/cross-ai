"""cross-ai 各模块共用的小工具：路径、配置、中英文提示、JSON 读写、隐去密钥、文件锁、调外部命令。
只用标准库（3.9+）。扩展模块（xai_*.py）从这里拿工具，不要 import cross_ai（它是以 __main__ 运行的）。

路径有两种用法：
- 常量 HOME / DATA / CONFIG / CODEX_HOME：导入时按当时的环境变量算一次，脚本里直接用；
- 函数 home() / data_dir() / config_path() / codex_home()：每次调用重新读环境变量，测试里改了 HOME 也跟得上。
DATA = $CROSS_AI_HOME，没设就是 ~/.cross-ai。
"""
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows 等没有 fcntl 的系统：退回到「锁文件」的办法
    fcntl = None


VERSION = "0.2.0"


# ---------------------------------------------------------------- 路径

def home() -> Path:
    return Path.home()


def data_dir() -> Path:
    return Path(os.environ.get("CROSS_AI_HOME") or home() / ".cross-ai").expanduser()


def config_path() -> Path:
    return data_dir() / "config.json"


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or home() / ".codex").expanduser()


HOME = home()
DATA = data_dir()
CONFIG = config_path()
CODEX_HOME = codex_home()


# ---------------------------------------------------------------- JSON / 配置

def read_json(path, default=None):
    """读 JSON；文件不存在或坏了返回 default（不给就是 {}）。"""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {} if default is None else default


def write_json(path, data, indent=1):
    """原子写入：先写同目录的临时文件再改名，读的一方不会读到半个文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def load_config():
    """$CROSS_AI_HOME/config.json，没有或坏了就是 {}。"""
    cfg = read_json(config_path())
    return cfg if isinstance(cfg, dict) else {}


# ---------------------------------------------------------------- 中英文

def lang():
    """界面语言：环境变量 CROSS_AI_LANG 优先，其次 config.json 的 lang，默认 zh。"""
    v = (os.environ.get("CROSS_AI_LANG") or load_config().get("lang") or "zh").strip().lower()
    return "en" if v.startswith("en") else "zh"


def T(zh, en):
    """给用户看的文字：默认中文，lang 为 en 时用英文。"""
    return en if lang() == "en" else zh


# ---------------------------------------------------------------- 隐去密钥

# 只收误报很少的格式：各家 API key / token 前缀、私钥块、AWS key。
SECRET_RE = re.compile(
    r"sk-ant-[\w-]{10,}|sk-(?:proj-)?[A-Za-z0-9_-]{32,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|AIza[\w-]{30,}|ya29\.[\w-]{20,}|xox[abpr]-[\w-]{10,}|(?:sk|rk)_live_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
REDACTED = "[已隐去]"


def scrub(text):
    """把疑似密钥换成 [已隐去]，返回 (新文本, 替换了几处)。"""
    return SECRET_RE.subn(REDACTED, text or "")


def redact(text):
    """同 scrub，只要新文本。"""
    return SECRET_RE.sub(REDACTED, text or "")


# ---------------------------------------------------------------- 提示、外部命令

MARK = "[cross-ai]"  # 发给对方的提示都以它开头；同步脚本据此认出「这不是用户亲自聊的」
DEPTH_ENV = "CROSS_AI_DEPTH"  # 被 cross-ai 调起的子进程里 ≥ 1：不能再转调别家，钩子也不注入
# Claude 桌面版 / Agent SDK 给子进程注入的变量：会让子进程里的 claude 走宿主的认证或极简模式，
# 里面还有宿主的会话令牌，不该带给别家。
HOST_ENV_RE = re.compile(r"^(CLAUDECODE|CLAUDE_CODE_\w+|CLAUDE_AGENT_SDK_\w+|CLAUDE_PID|CLAUDE_EFFORT|CLAUDE_PREVIEW_\w+)$")
INSTALL_HINTS = {
    "codex": "装 Codex CLI：npm i -g @openai/codex",
    "claude": "装 Claude Code：curl -fsSL https://claude.ai/install.sh | bash",
    "agy": "装 Antigravity CLI：curl -fsSL https://antigravity.google/cli/install.sh | bash",
    "git": "需要 git",
}


def die(msg, code=2):
    print(f"{MARK} {msg}", file=sys.stderr)
    sys.exit(code)


def note(msg):
    print(f"{MARK} {msg}", file=sys.stderr, flush=True)


def find_bin(name):
    found = shutil.which(name)
    if found:
        return found
    for d in (home() / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        if (d / name).exists():
            return str(d / name)
    return None


def need(name):
    exe = find_bin(name)
    if not exe:
        die(f"找不到 {name}。{INSTALL_HINTS.get(name, '')}")
    return exe


def detect_host():
    """当前跑在哪一家里面：claude / codex / agy，看不出来返回 None。"""
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    if any(k.startswith("CODEX_") and k not in ("CODEX_HOME",) for k in os.environ):
        return "codex"
    if any(k.startswith("ANTIGRAVITY_") for k in os.environ):
        return "agy"
    return None


def child_env():
    """调别家命令行用的环境变量：去掉宿主的会话变量，调用深度 +1，保证 ~/.local/bin 在 PATH 里。"""
    env = dict(os.environ)
    inside_claude_host = "CLAUDE_CODE_ENTRYPOINT" in env
    for k in list(env):
        if HOST_ENV_RE.match(k):
            env.pop(k)
    if inside_claude_host:
        env.pop("ANTHROPIC_BASE_URL", None)  # 桌面版的本地转发地址，子进程用不了
    env[DEPTH_ENV] = str(int(os.environ.get(DEPTH_ENV) or 0) + 1)
    local = str(home() / ".local/bin")
    if local not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = local + os.pathsep + env.get("PATH", "")
    return env


def tail(text, n=1500):
    text = (text or "").strip()
    return text[-n:] if len(text) > n else text


def run(cmd, stdin_text, env, cwd, timeout):
    """跑一个子进程；超时返回 None，不抛异常。"""
    try:
        return subprocess.run(cmd, input=stdin_text, capture_output=True, text=True,
                              env=env, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log_event(entry, name="calls.jsonl"):
    """往 $CROSS_AI_HOME/<name> 追加一行 JSON（调用记录）；写不了就算了。不要把问题原文写进来。"""
    try:
        data_dir().mkdir(parents=True, exist_ok=True)
        with (data_dir() / name).open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- 文件锁

STALE_LOCK_SECONDS = 120  # 没有 fcntl 时，锁文件超过这么久没更新就当是崩溃留下的


@contextlib.contextmanager
def locked(path, wait=0.0):
    """互斥锁。`with locked(p, wait=0.5) as ok:` —— ok 为 False 表示等了 wait 秒还没拿到，调用方自己决定跳过。

    有 fcntl（macOS / Linux）用 flock，进程退出自动释放；没有就用 O_EXCL 建锁文件，尽力而为。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    if fcntl is not None:
        fh = path.open("a+")
        ok = False
        try:
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    ok = True
                    break
                except (BlockingIOError, PermissionError):
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
            yield ok
        finally:
            if ok:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()
        return
    lock = path.with_name(path.name + ".lck")
    ok = False
    while True:
        try:
            os.close(os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            ok = True
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > STALE_LOCK_SECONDS:
                    lock.unlink()
                    continue
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        except OSError:
            break
    try:
        yield ok
    finally:
        if ok:
            with contextlib.suppress(OSError):
                lock.unlink()
