"""测试用的假命令行共用的小工具：记下每次被调用的参数，方便测试检查。"""
import json, os, sys


def record(name):
    log = os.environ.get("FAKE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"bin": name, "argv": sys.argv[1:], "depth": os.environ.get("CROSS_AI_DEPTH")}) + "\n")


REVIEW = {"verdict": "needs-attention", "summary": "fake review", "missing_context": [],
          "findings": [{"severity": "high", "title": "off-by-one", "file": "app.py", "line_start": 2, "line_end": 3,
                        "confidence": 0.8, "body": "loop skips last item", "recommendation": "use <="}]}
