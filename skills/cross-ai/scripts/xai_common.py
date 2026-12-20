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


VERSION = "0.2.1"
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
    """原子写入：先写同目录的临时文件再改名，读的一方不会读到半个文件。
    用户的配置文件也用它写，所以：目标是符号链接就改它指向的文件（链接本身留着）；原文件的权限照搬
    （~/.claude/settings.json 里常有令牌，是 0600，不能被改成 0644）。"""
    path = Path(path)
    if path.is_symlink():
        path = Path(os.path.realpath(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        # errors="replace"：记录里偶尔有落单的 UTF-16 代理字符（截断的 emoji），别让整个文件写不出来
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8", errors="replace")
        if path.exists():
            with contextlib.suppress(OSError):
                shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def read_json_strict(path):
    """读用户的配置文件：不存在或是空的返回 {}；是 JSON 对象返回它（{} 也算合法）；
    读不了、不是合法 JSON、或不是对象返回 None（调用方别覆盖它）。"""
    path = Path(path)
    try:
        if not path.exists():
            return {}
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def cfg_int(cfg, key, default, lo=None, hi=None):
    """配置里的整数：写错了（"three"、2.5e400、列表……）就用 default，再夹在 [lo, hi] 里。0 是合法值。"""
    v = cfg.get(key) if isinstance(cfg, dict) else None
    if v is None or isinstance(v, bool):
        return default
    try:
        n = int(v)
    except (TypeError, ValueError, OverflowError):
        return default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def cfg_strings(cfg, key):
    """配置里的字符串列表：一个字符串也认（当成只有一项），别的类型的项跳过。"""
    v = cfg.get(key) if isinstance(cfg, dict) else None
    if isinstance(v, str):
        return [v] if v.strip() else []
    return [x for x in v if isinstance(x, str) and x.strip()] if isinstance(v, list) else []


def load_config():
    """$CROSS_AI_HOME/config.json，没有或坏了就是 {}。"""
    cfg = read_json(config_path())
    return cfg if isinstance(cfg, dict) else {}


# ---------------------------------------------------------------- 中英文

def lang():
    """界面语言：环境变量 CROSS_AI_LANG 优先，其次 config.json 的 lang，默认 zh。"""
    v = os.environ.get("CROSS_AI_LANG") or load_config().get("lang") or "zh"
    v = v.strip().lower() if isinstance(v, str) else ""  # config 里写错类型（1、["en"]）当没写
    return "en" if v.startswith("en") else "zh"


def T(zh, en):
    """给用户看的文字：默认中文，lang 为 en 时用英文。"""
    return en if lang() == "en" else zh


# ---------------------------------------------------------------- 隐去密钥

# 只收误报很少的格式：各家 API key / token 前缀、私钥块、AWS key。
# AWS 的 secret access key 本身没有前缀（40 个 base64 字符），只认「secret_access_key = 值」这种写法
# （环境变量、~/.aws/credentials、aws sts 的 JSON 输出），连键名一起隐去。不要加捕获组：xai_mcp 用 findall。
SECRET_RE = re.compile(
    r"sk-ant-[\w-]{10,}|sk-(?:proj-)?[A-Za-z0-9_-]{32,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|AIza[\w-]{30,}|ya29\.[\w-]{20,}|xox[abpr]-[\w-]{10,}|(?:sk|rk)_live_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}"
    r"|(?i:(?:aws_?)?secret_?access_?key)[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9/+]{40}"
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


def fix_surrogates(text):
    """落单的 UTF-16 代理字符（JSON 里的 "\\ud83d"，截断 emoji 时会有）换成 ?，否则这段文字写不进 UTF-8 文件。"""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "replace").decode("utf-8")


def redact(text):
    """同 scrub，只要新文本（顺带去掉落单的代理字符）。"""
    return SECRET_RE.sub(REDACTED, fix_surrogates(text or ""))


# ---------------------------------------------------------------- 提示、外部命令

MARK = "[cross-ai]"  # 发给对方的提示都以它开头；同步脚本据此认出「这不是用户亲自聊的」
DEPTH_ENV = "CROSS_AI_DEPTH"  # 被 cross-ai 调起的子进程里 ≥ 1：不能再转调别家，钩子也不注入
JOB_ENV = "CROSS_AI_JOB"  # 后台任务的工作进程里设上：ask / review 照常在前台跑，不再开新的后台任务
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


def in_orca_assignment():
    """An Orca-launched worker may not inherit CROSS_AI_DEPTH from its local scheduler."""
    try:
        root = data_dir().resolve() / "teams"
        parts = Path.cwd().resolve().relative_to(root).parts
    except (ValueError, OSError):
        return False
    if len(parts) < 3 or parts[1] != "workspaces" or not re.fullmatch(r"t-[0-9a-f]{14}", parts[0]):
        return False
    state = read_json(root / parts[0] / "run.json")
    return (isinstance(state, dict) and state.get("backend") == "orca"
            and any(t.get("id") == parts[2] and t.get("kind") == "write" for t in state.get("tasks", [])))


def detect_host():
    """当前跑在哪一家里面：claude / codex / agy，看不出来返回 None。"""
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    if os.environ.get("ANTIGRAVITY_SESSION") or os.environ.get("ANTIGRAVITY_SESSION_ID"):
        return "agy"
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
    env.pop(JOB_ENV, None)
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


def run_stream(cmd, stdin_text, env, cwd, timeout, on_line):
    """和 run 一样跑子进程、拿回全部输出，另外标准输出每收到一行就交给 on_line(行, 收到时的 time.time())，
    用来边跑边计时（输出速度）。on_line 出错不影响结果；超时杀掉子进程、返回 None。"""
    import threading
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, env=env, cwd=cwd, bufsize=1)
    out, err = [], []

    def feed_stdin():
        try:
            if stdin_text:
                p.stdin.write(stdin_text)
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError, ValueError):
                p.stdin.close()

    def read_stdout():
        for line in p.stdout:
            out.append(line)
            try:
                on_line(line, time.time())
            except Exception:  # noqa: BLE001 —— 计时出问题不能影响调用本身
                pass

    def read_stderr():
        err.append(p.stderr.read())

    threads = [threading.Thread(target=f, daemon=True) for f in (feed_stdin, read_stdout, read_stderr)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + timeout
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(timeout=5)
        return None
    for t in threads:  # 子进程退出后把管道里剩下的读完
        t.join(timeout=max(5.0, deadline - time.monotonic()))
    return subprocess.CompletedProcess(cmd, p.returncode, "".join(out), "".join(err))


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

STALE_LOCK_SECONDS = 120  # 没有 fcntl 时：锁文件里没写进程号（刚建好、还没写）又超过这么久，才当是崩溃留下的


def _lock_owner(lock):
    """锁文件里记的进程号；读不出返回 None。"""
    try:
        return int(lock.read_text(encoding="ascii").strip() or "x")
    except (OSError, ValueError):
        return None


def _stale(lock):
    """没有 fcntl 时，锁文件是不是没人用了：记的进程已经不在了；没记进程号的，超过 STALE_LOCK_SECONDS 才算。
    不看修改时间判断「拿锁的进程还在不在」：长时间的同步不会去刷新它，按时间算会被别人中途抢走。"""
    pid = _lock_owner(lock)
    if pid is not None:
        return pid != os.getpid() and not pid_alive(pid)
    try:
        return time.time() - lock.stat().st_mtime > STALE_LOCK_SECONDS
    except OSError:
        return False


@contextlib.contextmanager
def locked(path, wait=0.0):
    """互斥锁。`with locked(p, wait=0.5) as ok:` —— ok 为 False 表示等了 wait 秒还没拿到，调用方自己决定跳过。

    有 fcntl（macOS / Linux）用 flock，进程退出自动释放；没有就用 O_EXCL 建锁文件、写进自己的进程号，
    别人发现那个进程已经不在了才接手（Windows 等，实验性）。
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
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            ok = True
            break
        except FileExistsError:
            owner = _lock_owner(lock)
            if _stale(lock):
                # 删之前再看一眼：判断完之后别人可能已经接手、写进了自己的进程号，那就不能删
                with contextlib.suppress(OSError):
                    if _lock_owner(lock) == owner:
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
                if _lock_owner(lock) in (None, os.getpid()):
                    lock.unlink()


# ---------------------------------------------------------------- 同步钩子用的数据目录

HOOK_MARK_RE = re.compile(r"ai_sync\.py[\"']?\s+hook\s")  # cross-ai 装的同步钩子命令


def hook_files():
    """三家放钩子的文件：Claude Code、Codex、Antigravity。"""
    return [home() / ".claude" / "settings.json", codex_home() / "hooks.json", home() / ".gemini" / "config" / "hooks.json"]


def _commands(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "command" and isinstance(v, str):
                yield v
            else:
                yield from _commands(v)
    elif isinstance(node, list):
        for v in node:
            yield from _commands(v)


def hook_home():
    """装好的同步钩子命令里写的数据目录（ai_sync.py install --home 写进去的 CROSS_AI_HOME=…）；没有返回 None。
    状态栏、uninstall、check 用它和钩子对上同一个目录。"""
    for f in hook_files():
        for cmd in _commands(read_json(f)):
            if not HOOK_MARK_RE.search(cmd):
                continue
            try:
                words = shlex.split(cmd)
            except ValueError:
                continue
            for w in words:
                if w.startswith("CROSS_AI_HOME=") and len(w) > len("CROSS_AI_HOME="):
                    return w.split("=", 1)[1]
    return None
