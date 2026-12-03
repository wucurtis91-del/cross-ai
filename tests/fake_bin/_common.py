"""测试用的假命令行共用的小工具：记下每次被调用的参数，方便测试检查。"""
import json, os, sys


def record(name):
    """记下这次调用（参数、调用深度、工作目录）。前面的 -c K=V 跳过再认子命令（cross-ai 只读调用 Codex 前会先跑
    codex -c … mcp list --json）。"""
    rest = sys.argv[1:]
    while rest[:1] == ["-c"] and len(rest) >= 2:
        rest = rest[2:]
    is_mcp = rest[:1] == ["mcp"]
    log = os.environ.get("FAKE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"bin": name, "argv": sys.argv[1:], "depth": os.environ.get("CROSS_AI_DEPTH"),
                                "cwd": os.getcwd()}) + "\n")
    if is_mcp:  # 三家的 mcp 子命令共用 _mcp.py 里的假实现（处理完就退出），不用改三个脚本
        import _mcp
        _mcp.handle(name, rest)


def log_prompt(name, prompt):
    """FAKE_PROMPTS 设了的话，把收到的完整提示记下来（测试检查英文模式下发给对方的提示里没有中文）。"""
    path = os.environ.get("FAKE_PROMPTS")
    if path and prompt is not None:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"bin": name, "prompt": prompt}, ensure_ascii=False) + "\n")


REVIEW = {"verdict": "needs-attention", "summary": "fake review", "missing_context": [],
          "findings": [{"severity": "high", "title": "off-by-one", "file": "app.py", "line_start": 2, "line_end": 3,
                        "confidence": 0.8, "body": "loop skips last item", "recommendation": "use <="}]}
