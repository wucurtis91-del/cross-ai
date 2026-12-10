"""生成 README 里的演示动图：docs/demo/demo.zh.gif 和 docs/demo/demo.en.gif。

动图里的终端输出不是手写的：脚本在临时 HOME 里放一段编出来的 Codex 对话和额度缓存，
用 tests/fake_bin 里的假 codex / claude / agy（不花额度、不碰你的配置），
真的运行同步钩子和 cross-ai，再把它们打印的内容画成终端动画。
对话内容、额度数字是编的；格式、交接卡、提醒文字都是 cross-ai 当前代码实际输出的。

    python3 docs/demo/make_demo.py              # 两种语言都生成
    python3 docs/demo/make_demo.py --lang en    # 只生成英文
    python3 docs/demo/make_demo.py --text       # 只打印采集到的输出，不画图

画图要 Pillow（pip install pillow）和 macOS 自带的 Menlo、PingFang 字体；cross-ai 本身不依赖它们。
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "skills" / "cross-ai" / "scripts" / "cross_ai.py"
SYNC = ROOT / "sync" / "ai_sync.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"
OUT = Path(__file__).resolve().parent
CODEX_ID = "019b0c3e-7a51-7f20-9c4e-2f6d8a1e5b07"
CLAUDE_ID = "5f0d2c1a-3b4e-4c6d-8e9f-0a1b2c3d4e5f"

TEXT = {
    "zh": {
        "goal": "把 parser 改成流式，别一次读进整个文件",
        "steps": [("读 parser.py", "completed"), ("改成按行读", "completed"), ("补流式的单元测试", "pending")],
        "done": "改好了：parser 现在按行读，内存占用从 1.2 GB 降到 40 MB。还差流式的单元测试。",
        "claude_user": "接着把 parser 的测试补上",
        "claude_reply": "好，我先看一下 Codex 改过的 src/parser.py。",
        "cap1": "上午在 Codex 里改了一半……",
        "cap1b": "（Codex 里的对话）",
        "cap2": "下午换到 Claude Code，第一句话一发出去：",
        "cap2b": "cross-ai 的钩子自动附上的背景：",
        "cap3": "看看三家还剩多少额度（不花额度）：",
        "cap4": "Claude 快用完了：整段对话转到 Codex 接着聊",
        "cap5": "让另一家复核：几家同时审查，最后给一份对照",
        "end": "cross-ai · 三家互相调用、交接、同步",
        "review_q": "审查这次改动",
    },
    "en": {
        "goal": "Make the parser stream line by line",
        "steps": [("Read parser.py", "completed"), ("Read line by line", "completed"), ("Add streaming unit tests", "pending")],
        "done": "Done: the parser now reads line by line; memory went from 1.2 GB to 40 MB. Streaming unit tests are still missing.",
        "claude_user": "Let's finish the parser tests",
        "claude_reply": "OK, let me look at the src/parser.py Codex changed.",
        "cap1": "This morning in Codex, half done...",
        "cap1b": "(the Codex conversation)",
        "cap2": "Afternoon, switch to Claude Code and send the first message:",
        "cap2b": "Context the cross-ai hook attached automatically:",
        "cap3": "How much quota is left in all three (costs nothing):",
        "cap4": "Claude is nearly out: move the whole conversation to Codex",
        "cap5": "A second opinion: several apps review at once, then a comparison",
        "end": "cross-ai · call, hand off and sync between three AI apps",
        "review_q": "Review this change",
    },
}


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class Demo:
    def __init__(self, lang):
        self.lang, self.t = lang, TEXT[lang]
        self.tmp = tempfile.TemporaryDirectory(prefix="xai-demo-")
        self.home = h = Path(self.tmp.name).resolve()
        self.proj = h / "parser-demo"
        (self.proj / "src").mkdir(parents=True)
        self.data = h / ".cross-ai"
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_)", k)}
        env.update(HOME=str(h), PATH=f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin", CROSS_AI_HOME=str(self.data),
                   CODEX_HOME=str(h / ".codex"), FAKE_LOG=str(h / "fake.log"), CROSS_AI_LANG=lang, COLUMNS="100")
        self.env = env
        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        self.seed()

    def seed(self):
        h, t, now = self.home, self.t, self.now
        start = now - dt.timedelta(minutes=50)

        def at(m):
            return iso(start + dt.timedelta(minutes=m))

        def ev(m, item):
            return {"type": "event_msg", "timestamp": at(m), "payload": {"type": "item_completed", "item": item}}

        reset5h = (now + dt.timedelta(hours=3, minutes=12)).timestamp()
        resetwk = (now + dt.timedelta(days=4)).timestamp()
        jl(h / f".codex/sessions/{start:%Y/%m/%d}/rollout-{start:%Y-%m-%dT%H-%M-%S}-{CODEX_ID}.jsonl", [
            {"type": "session_meta", "timestamp": at(0), "payload": {"cwd": str(self.proj)}},
            ev(0, {"type": "UserMessage", "content": [{"type": "text", "text": t["goal"]}]}),
            {"type": "response_item", "timestamp": at(1), "payload": {"type": "function_call", "name": "update_plan",
             "arguments": json.dumps({"plan": [{"step": s, "status": st} for s, st in t["steps"]]}, ensure_ascii=False)}},
            ev(2, {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "rg -n 'read\\(' src/parser.py"]}),
            ev(6, {"type": "FileChange", "changes": {str(self.proj / "src/parser.py"): {"type": "update"},
                                                       str(self.proj / "src/io_utils.py"): {"type": "update"}}}),
            ev(7, {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "pytest -q tests/test_parser.py"]}),
            ev(8, {"type": "AgentMessage", "content": [{"type": "Text", "text": t["done"]}]}),
            {"type": "event_msg", "timestamp": at(8), "payload": {"type": "token_count", "rate_limits": {
                "limit_id": "codex", "plan_type": "plus",
                "primary": {"used_percent": 22.0, "window_minutes": 300, "resets_at": int(reset5h)},
                "secondary": {"used_percent": 35.0, "window_minutes": 10080, "resets_at": int(resetwk)}}}},
        ])
        # 当前这段 Claude Code 对话（transfer 要转的就是它）
        cwd_dir = "-" + re.sub(r"[^A-Za-z0-9]", "-", str(self.proj))[1:]
        jl(h / f".claude/projects/{cwd_dir}/{CLAUDE_ID}.jsonl", [
            {"type": "user", "uuid": "u1", "parentUuid": None, "sessionId": CLAUDE_ID, "cwd": str(self.proj),
             "timestamp": iso(now - dt.timedelta(minutes=2)), "message": {"role": "user", "content": t["claude_user"]}},
            {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "sessionId": CLAUDE_ID, "cwd": str(self.proj),
             "timestamp": iso(now - dt.timedelta(minutes=1)),
             "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [{"type": "text", "text": t["claude_reply"]}]}},
        ])
        q = self.data / "quota"
        q.mkdir(parents=True)
        fetched = iso(now - dt.timedelta(seconds=40))
        (q / "claude.json").write_text(json.dumps({"fetched_at": fetched, "source": "statusline", "windows": [
            {"name": "5h", "remaining_percent": 8, "resets_at_iso": iso(now + dt.timedelta(hours=1, minutes=40)), "minutes": 300},
            {"name": "weekly", "remaining_percent": 46, "resets_at_iso": iso(now + dt.timedelta(days=2, hours=5)), "minutes": 10080}]}))
        (q / "agy.json").write_text(json.dumps({"fetched_at": fetched, "tried_at": fetched, "source": "agy usage", "windows": [
            {"name": "5h", "remaining_percent": 61, "resets_at_iso": iso(now + dt.timedelta(hours=2, minutes=5)), "minutes": 300, "group": "Gemini Models"},
            {"name": "weekly", "remaining_percent": 52, "resets_at_iso": iso(now + dt.timedelta(days=5)), "minutes": 10080, "group": "Gemini Models"}]}))

    def run(self, argv, stdin=""):
        p = subprocess.run([sys.executable, *map(str, argv)], input=stdin, capture_output=True, text=True,
                           env=self.env, cwd=self.proj, timeout=120)
        return self.clean(p.stdout), self.clean(p.stderr), p.returncode

    def clean(self, s):
        s = s.replace(str(self.home), "~").replace(os.path.realpath(str(self.home)), "~")
        s = s.replace("/private~", "~")
        return s.replace("thread-fake-1", "019b0c52-1d7e-7c3a-b8f4-6e2a9d0c3f18")  # 假 codex 给的占位 ID

    def capture(self):
        self.run([SCRIPT, "quota"])  # 先读一次额度，像平时一样把 Codex 的额度记进缓存（钩子只读缓存）
        hook =self.run([SYNC, "hook", "claude", "prompt"], stdin=json.dumps({"session_id": CLAUDE_ID, "cwd": str(self.proj)}))[0].strip()
        hook = json.loads(hook)["hookSpecificOutput"]["additionalContext"] if hook and hook != "{}" else ""
        quota = self.run([SCRIPT, "quota"])[0]
        transfer_out, transfer_err, _ = self.run([SCRIPT, "transfer", "--from", "claude", "--to", "codex", "--session", CLAUDE_ID[:8]])
        return {"hook": hook, "quota": quota, "transfer": transfer_out, "transfer_err": transfer_err}

    def close(self):
        self.tmp.cleanup()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", choices=["zh", "en"])
    ap.add_argument("--text", action="store_true")
    a = ap.parse_args()
    for lang in [a.lang] if a.lang else ["zh", "en"]:
        d = Demo(lang)
        try:
            cap = d.capture()
        finally:
            d.close()
        if a.text:
            for k, v in cap.items():
                print(f"===== {lang} · {k} =====\n{v}")
            continue
        import render  # noqa: E402  画图部分要 Pillow，单独放
        path = OUT / f"demo.{lang}.gif"
        render.make_gif(cap, TEXT[lang], lang, path)
        print(f"{path.relative_to(ROOT)}  {path.stat().st_size // 1024} KB")


if __name__ == "__main__":
    sys.path.insert(0, str(OUT))
    main()
