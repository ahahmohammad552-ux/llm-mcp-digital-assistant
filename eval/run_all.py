"""一次跑完全部评测：2 个模型 × 5 种配置 × 重复 N 次，并行执行，最后自动打分。

用法（Key 由用户自己设置在环境变量里）：
  .venv\\Scripts\\python.exe eval\\run_all.py --repeat 3
  只重跑智能体组：--models deepseek-flash --configs data_agent,kb_agent,kbfresh_agent
"""
import argparse
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LOGS = ROOT / "eval" / "results" / "_logs"
LOGS.mkdir(parents=True, exist_ok=True)
CONFIGS = [("data", None), ("kb", None), ("kbfresh", None), ("data", "sql"), ("kb", "nokb")]


def job(model, s, b, repeat):
    args = [PY, str(ROOT / "eval" / "runner.py"), "--set", s, "--model", model, "--repeat", str(repeat)]
    if b:
        args += ["--baseline", b]
    log = LOGS / f"{s}_{b or 'agent'}_{model}.log"
    with log.open("w", encoding="utf-8") as f:
        rc = subprocess.call(args, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT,
                             env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    return f"{s}/{b or 'agent'}/{model}: exit {rc}"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--models", default="deepseek-flash,deepseek-v4-pro")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--configs", default="all", help="all，或逗号分隔的 data_agent,kb_agent,kbfresh_agent,data_sql,kb_nokb")
    a = ap.parse_args()
    want = None if a.configs == "all" else set(a.configs.split(","))
    jobs = [(m, s, b) for m in a.models.split(",") for s, b in CONFIGS
            if want is None or f"{s}_{b or 'agent'}" in want]
    with ThreadPoolExecutor(a.workers) as ex:
        for r in ex.map(lambda j: job(*j, a.repeat), jobs):
            print(r, flush=True)
    subprocess.call([PY, str(ROOT / "eval" / "score.py")], cwd=ROOT)


if __name__ == "__main__":
    main()
