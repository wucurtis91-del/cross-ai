"""cross-ai 各模块共用的小工具：路径、配置、中英文提示、JSON 读写、隐去密钥、文件锁、调外部命令、
花费估算、后台进程（含 Windows 的写法）。
只用标准库（3.9+）。扩展模块（xai_*.py）从这里拿工具，不要 import cross_ai（它是以 __main__ 运行的）。

路径有两种用法：
- 常量 HOME / DATA / CONFIG / CODEX_HOME：导入时按当时的环境变量算一次，脚本里直接用；
- 函数 home() / data_dir() / config_path() / codex_home()：每次调用重新读环境变量，测试里改了 HOME 也跟得上。
DATA = $CROSS_AI_HOME，没设就是 ~/.cross-ai。

Windows：实验性，没有测试过。后台任务和取消用 Windows 自己的办法（新进程组 + taskkill），不会因为缺
os.killpg / os.setsid 而崩。
"""
import contextlib
import json
import math
import os
import re
import shlex
import shutil
import signal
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
IS_WINDOWS = os.name == "nt"  # 函数里每次现读这个名字，测试可以改它来走 Windows 的分支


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

# 在双引号里会被 shell 另作解释的字符（$ ` \ " 换行；! 在交互式 bash / zsh 里是历史展开，也躲开）
_DQ_UNSAFE = re.compile(r"[$`\\\"!\n\r]")


def shell_path(p):
    """给人复制进终端的路径（比如 `cd <这里> && claude --resume …`）。

    家目录下、不用转义的写成 ~/…；要加引号的写成 "$HOME/…"——引号里的 ~ 不会展开，所以绝不写 '~/…'；
    别的（家目录外，或带 $ ` \\ " ! 这类字符）整个原样加单引号。"""
    p, h = str(p), str(home()).rstrip("/")
    if h and (p == h or p.startswith(h + "/")):
        rest = p[len(h):]
        if not rest or shlex.quote(rest) == rest:
            return "~" + rest
        if not _DQ_UNSAFE.search(rest):
            return f'"$HOME{rest}"'
    return shlex.quote(p)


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
REDACTED = "[已隐去]"  # 导出的记录、交接卡、钩子里用它（固定中文，导出格式由 golden 测试钉住）
REDACTED_EN = "[REDACTED]"


def redacted_mark():
    """发给别家的问题里用的占位：跟界面语言（英文模式下对方拿到的提示全是英文）。"""
    return T(REDACTED, REDACTED_EN)


# 解析记录时写进正文的固定中文标记（导出的 Markdown 由 golden 测试钉住，只能是中文）
_ATTACH_RE = re.compile(r"\[附件：([^\]\n]*)\]")
_SCHEDULED_RE = re.compile(r"\[自动化定时触发：([^\]\n]*)\]")


def en_marks(text):
    """把解析时写进正文的中文标记（[已隐去]、[粘贴内容]、[附件：…]、[自动化定时触发：…]）换成英文。
    英文模式下给人看、给别家看的文字（交接卡、钩子、摘要文件、transfer）用它；导出的 Markdown 不用。"""
    if not text or not isinstance(text, str):
        return text
    text = text.replace(REDACTED, REDACTED_EN).replace("[粘贴内容]", "[pasted]")
    text = _ATTACH_RE.sub(lambda m: "[attachments: " + m.group(1).replace("、", ", ") + "]", text)
    return _SCHEDULED_RE.sub(lambda m: "[scheduled run: " + m.group(1) + "]", text)


def scrub(text):
    """把要发给别家的文字里疑似密钥换成 [已隐去]（英文模式 [REDACTED]），返回 (新文本, 替换了几处)。"""
    return SECRET_RE.subn(redacted_mark(), text or "")


def redact(text):
    """同 scrub，只要新文本。"""
    return SECRET_RE.sub(REDACTED, text or "")


# ---------------------------------------------------------------- 提示、外部命令

MARK = "[cross-ai]"  # 发给对方的提示都以它开头；同步脚本据此认出「这不是用户亲自聊的」
DEPTH_ENV = "CROSS_AI_DEPTH"  # 被 cross-ai 调起的子进程里 ≥ 1：不能再转调别家，钩子也不注入
# Claude 桌面版 / Agent SDK 给子进程注入的变量：会让子进程里的 claude 走宿主的认证或极简模式，
# 里面还有宿主的会话令牌，不该带给别家。
HOST_ENV_RE = re.compile(r"^(CLAUDECODE|CLAUDE_CODE_\w+|CLAUDE_AGENT_SDK_\w+|CLAUDE_PID|CLAUDE_EFFORT|CLAUDE_PREVIEW_\w+)$")
INSTALL_HINTS = {  # (中文, English)，用 install_hint(name) 取
    "codex": ("装 Codex CLI：npm i -g @openai/codex", "Install the Codex CLI: npm i -g @openai/codex"),
    "claude": ("装 Claude Code：curl -fsSL https://claude.ai/install.sh | bash",
               "Install Claude Code: curl -fsSL https://claude.ai/install.sh | bash"),
    "agy": ("装 Antigravity CLI：curl -fsSL https://antigravity.google/cli/install.sh | bash",
            "Install the Antigravity CLI: curl -fsSL https://antigravity.google/cli/install.sh | bash"),
    "git": ("需要 git", "git is required"),
}


def install_hint(name):
    pair = INSTALL_HINTS.get(name)
    return T(*pair) if pair else ""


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
        die(T(f"找不到 {name}。{install_hint(name)}", f"{name} not found. {install_hint(name)}"))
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


# ---------------------------------------------------------------- 花费估算、默认模型

# 每次调用光启动（系统提示、工具说明）大约就花这么多 token；Claude 按 cross-ai 加的 --strict-mcp-config
# --disable-slash-commands 算（不加载 MCP 和 skill 列表）。问题本身按每 3 个字符 1 个 token 粗算。
COST_BASE = {"agy": 30_000, "claude": 50_000, "codex": 15_000}
VENDOR_KEYS = {"codex": "codex", "claude": "claude", "agy": "agy", "antigravity": "agy", "gemini": "agy"}


def estimate_cost(target, prompt_chars):
    """调用一次 target（codex / claude / agy）预计花的 token：启动开销 + 问题字数 / 3。只是量级，不是账单。"""
    return COST_BASE.get(target, 0) + math.ceil(max(0, int(prompt_chars or 0)) / 3)


def default_model(target, cfg=None):
    """config.json 的 default_models 里给 target 配的模型（没配返回 None）。键可以写 agy / antigravity / gemini。"""
    models = (load_config() if cfg is None else cfg).get("default_models")
    if not isinstance(models, dict):
        return None
    for key, value in models.items():
        if VENDOR_KEYS.get(str(key).strip().lower()) == target and isinstance(value, str) and value.strip():
            return value.strip()
    return None


def as_int(v):
    """"1,234" / 1234 / "1234" -> 1234；不是数就 None（调用记录里 tokens 统一记成整数）。"""
    try:
        return int(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 后台进程（macOS / Linux / Windows）
# Windows 没有 os.setsid / os.killpg / os.getpgid，os.kill(pid, 0) 在 Windows 上还会直接把进程结束掉，
# 所以这些都分开写。Windows 的部分是实验性的，没有在 Windows 上测试过。

CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
_STILL_ACTIVE = 259


def detached_popen_kwargs():
    """后台任务进程要和当前终端脱开、自成一组（取消时整组停掉）：传给 subprocess.Popen 的参数。"""
    if IS_WINDOWS:
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", CREATE_NEW_PROCESS_GROUP)
        return {"creationflags": flags | getattr(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW)}
    return {"start_new_session": True}


def process_group():
    """当前进程的进程组号；Windows 没有这个概念，返回 None。"""
    if IS_WINDOWS or not hasattr(os, "getpgid"):
        return None
    try:
        return os.getpgid(0)
    except OSError:
        return None


def pid_alive(pid):
    """进程还在不在。不发任何会结束进程的信号（Windows 上的 os.kill 会直接结束进程，所以不用它）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if IS_WINDOWS:
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == _STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except (ImportError, AttributeError, OSError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:  # 进程在，只是不归我们管
        return True
    except OSError:
        return False


def kill_tree(pid, pgid=None):
    """停掉后台任务：macOS / Linux 给整个进程组发 SIGTERM；Windows 用 taskkill /T /F 停掉整棵进程树。
    停不了抛 OSError（说明在异常信息里）。"""
    if IS_WINDOWS:
        p = run(["taskkill", "/T", "/F", "/PID", str(int(pid))], "", None, None, 30)
        if p is None or p.returncode != 0:
            raise OSError(tail((p.stderr or p.stdout) if p else "taskkill timed out", 300) or "taskkill failed")
        return
    sig = getattr(signal, "SIGTERM", 15)
    if pgid and hasattr(os, "killpg") and int(pgid) != process_group():  # 别把自己所在的组也停了
        os.killpg(int(pgid), sig)
    else:
        os.kill(int(pid), sig)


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
