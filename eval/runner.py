"""评测运行器：DeepSeek API（OpenAI 兼容）+ MCP 客户端 + 智能体规矩，逐题运行并记录。

这一套"大脑 + 循环"也是 V1.5 飞书机器人的核心：飞书收到 @ 消息后调用 answer() 即可。

用法：
  $env:DEEPSEEK_API_KEY 由你自己设置（不写进文件）
  .venv\\Scripts\\python.exe eval\\runner.py --set data            # 数据+边界题，智能体
  .venv\\Scripts\\python.exe eval\\runner.py --set kb              # 操作类题，智能体
  .venv\\Scripts\\python.exe eval\\runner.py --set data --baseline sql   # 基线 B1：只给 run_sql
  .venv\\Scripts\\python.exe eval\\runner.py --set kb --baseline nokb    # 基线 B2：同一模型，不给工具和知识库
  加 --limit 3 先小跑几题看看。
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import datetime as dt
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402
from openai import OpenAI  # noqa: E402

PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
SERVER = str(ROOT / "assistant" / "server.py")
RESULTS = ROOT / "eval" / "results"
RESULTS.mkdir(parents=True, exist_ok=True)
MAX_STEPS = 8


def prompt_version() -> str:
    """规矩版本号，写进每个结果文件的 meta，报告里区分 v2.6、v2.8 等。"""
    import re
    m = re.search(r"版本 (v[\d.]+)", (ROOT / "agent" / "system_prompt.md").read_text(encoding="utf-8"))
    return m.group(1) if m else "?"


def system_prompt() -> str:
    text = (ROOT / "agent" / "system_prompt.md").read_text(encoding="utf-8")
    return text.split("\n---\n", 1)[-1].strip()


def load_questions(which: str) -> list[dict]:
    name = {"data": "data_questions.csv", "kb": "kb_questions.csv", "kbfresh": "kb_questions_fresh.csv"}[which]
    path = ROOT / "eval" / name
    if which == "kb" and not path.exists():
        path = ROOT / "eval" / "kb_questions_draft.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    for r in rows:
        r.setdefault("role", "采购部业务同事")
        r["role"] = r.get("role") or "采购部业务同事"
    return rows


def client(model_override: str | None = None) -> tuple[OpenAI, str]:
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        sys.exit("未设置环境变量 DEEPSEEK_API_KEY。请在你自己的终端里设置后再运行。")
    return (OpenAI(api_key=key, base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
                   max_retries=6, timeout=90),
            model_override or os.environ.get("DEEPSEEK_MODEL", "deepseek-flash"))


# ---------------------------------------------------------------- 基线 B1：只给 run_sql
RAW_DB = ROOT / "data" / "raw_for_baseline.db"  # 运行时按进程改成独立文件，避免并行时互相锁库
SQL_TIMEOUT_S = 8


def build_raw_db() -> str:
    """把 10 张模拟单据原表装进 SQLite，表名即中文单据名。返回表结构说明。"""
    import pandas as pd
    global RAW_DB
    RAW_DB = RESULTS / "_sandbox" / f"raw_for_baseline_{os.getpid()}.db"
    RAW_DB.parent.mkdir(parents=True, exist_ok=True)
    folder = ROOT / "data" / "erp_mock"
    with sqlite3.connect(RAW_DB) as con:
        schema = []
        for p in sorted(folder.glob("*.csv")):
            if p.name.startswith("_"):
                continue
            df = pd.read_csv(p, encoding="utf-8-sig", dtype=str)
            df.to_sql(p.stem, con, if_exists="replace", index=False)
            schema.append(f"表 {p.stem}（{len(df)} 行）：{', '.join(df.columns)}")
    meta = json.loads((folder / "_meta.json").read_text(encoding="utf-8"))
    return f"数据截至日 {meta.get('as_of')}。\n" + "\n".join(schema)


def run_sql(sql: str) -> str:
    if not sql.strip().lower().startswith(("select", "with")):
        return json.dumps({"error": "只允许只读查询（SELECT/WITH）"}, ensure_ascii=False)
    try:
        con = sqlite3.connect(f"file:{RAW_DB}?mode=ro", uri=True)
        deadline = time.time() + SQL_TIMEOUT_S  # 防止模型写出极慢的 SQL（如大表全连接）卡死评测
        con.set_progress_handler(lambda: 1 if time.time() > deadline else 0, 100000)
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(200)
        con.close()
        return json.dumps({"columns": cols, "rows": rows, "truncated": len(rows) == 200},
                          ensure_ascii=False, default=str)
    except Exception as e:
        msg = f"查询超过 {SQL_TIMEOUT_S} 秒被中止，请改写得更高效" if "interrupted" in str(e) else str(e)
        return json.dumps({"error": msg}, ensure_ascii=False)


SQL_TOOL = [{"type": "function", "function": {
    "name": "run_sql", "description": "在模拟 ERP 原始单据库上执行只读 SQL（SQLite 方言），返回最多 200 行。",
    "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}}]


def baseline_sql_prompt(schema: str) -> str:
    prd = (ROOT / "文档" / "02_PRD.md").read_text(encoding="utf-8")
    kou = prd[prd.index("## 6. 指标口径定义"):prd.index("## 7.")]
    return ("你是采购数据助手。请严格按下面的口径，用 run_sql 工具在原始单据表上查询后回答。"
            "数字只能来自查询结果。\n\n" + kou + "\n\n## 原始单据表结构\n" + schema)


# ---------------------------------------------------------------- 主循环
def _tool_text(result) -> str:
    parts = []
    for c in result.content:
        if getattr(c, "type", "") == "text":
            parts.append(c.text)
        elif getattr(c, "type", "") == "image":
            parts.append("[已生成图表图片]")
    return "\n".join(parts)


async def answer(llm: OpenAI, model: str, messages: list, tools: list, call_tool) -> dict:
    trace, t0, usage = [], time.time(), {"prompt": 0, "completion": 0}
    for _ in range(MAX_STEPS):
        resp = llm.chat.completions.create(model=model, messages=messages, tools=tools or None,
                                           temperature=0)
        if resp.usage:
            usage["prompt"] += resp.usage.prompt_tokens
            usage["completion"] += resp.usage.completion_tokens
        msg = resp.choices[0].message
        if not msg.tool_calls:
            return {"answer": msg.content, "tools": trace, "seconds": round(time.time() - t0, 1),
                    "usage": usage}
        messages.append({"role": "assistant", "content": msg.content or "",
                         "tool_calls": [tc.model_dump() for tc in msg.tool_calls]})
        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            out = await call_tool(tc.function.name, args)
            trace.append({"name": tc.function.name, "args": args, "result": out[:1500]})
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": out})
    return {"answer": "（超过最大步数未完成）", "tools": trace, "seconds": round(time.time() - t0, 1),
            "usage": usage}


NOKB_PROMPT = ("你是公司流程与信息化部的助手，回答同事关于金蝶云·星空 ERP 等业务系统的使用问题。"
               "用中文简洁回答。")


async def _safe(coro_fn):
    """单题出错（比如网络断连）时记录错误并继续，不让整组评测中止。"""
    for attempt in range(3):
        try:
            return await coro_fn()
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
            await asyncio.sleep(5 * (attempt + 1))
    return {"answer": None, "tools": [], "seconds": 0, "usage": {}, "error": err}


async def run_role(role: str, qs: list[dict], baseline: str | None, out, llm, model):
    if baseline == "nokb":  # 基线 B2：同一模型，不给任何工具和知识库，中性提示词
        async def none_call(name, args):
            return '{"error":"没有可用的工具"}'
        for q in qs:
            res = await _safe(lambda: answer(llm, model, [{"role": "system", "content": NOKB_PROMPT},
                                                           {"role": "user", "content": q["question"]}], [], none_call))
            out.write(json.dumps({**q, **res}, ensure_ascii=False) + "\n")
            out.flush()
            print(q["qid"], "✓" if not res.get("error") else "✗ " + res["error"][:60], res["seconds"], "s")
        return
    if baseline == "sql":
        schema = build_raw_db()
        sp = baseline_sql_prompt(schema)

        async def call(name, args):
            return run_sql(args.get("sql", "")) if name == "run_sql" else '{"error":"未知工具"}'
        for q in qs:
            res = await _safe(lambda: answer(llm, model, [{"role": "system", "content": sp},
                                                           {"role": "user", "content": q["question"]}], SQL_TOOL, call))
            out.write(json.dumps({**q, **res}, ensure_ascii=False) + "\n")
            out.flush()
            print(q["qid"], "✓" if not res.get("error") else "✗ " + res["error"][:60], res["seconds"], "s")
        return
    env = {**os.environ, "ASSISTANT_USER": role, "PYTHONIOENCODING": "utf-8", "ASSISTANT_FREEZE": "1",
           "ASSISTANT_SANDBOX_DIR": os.environ.get("ASSISTANT_SANDBOX_DIR", str(RESULTS / "_sandbox"))}
    params = StdioServerParameters(command=PY, args=[SERVER], env=env)
    async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
        await session.initialize()
        listed = (await session.list_tools()).tools
        tools = [{"type": "function", "function": {"name": t.name, "description": t.description or "",
                                                   "parameters": getattr(t, "input_schema", None) or getattr(t, "inputSchema", {})}}
                 for t in listed]

        async def call(name, args):
            res = await session.call_tool(name, args)
            return _tool_text(res)
        for q in qs:
            msgs = [{"role": "system", "content": system_prompt()},
                    {"role": "user", "content": q["question"]}]
            res = await _safe(lambda: answer(llm, model, [dict(m) for m in msgs], tools, call))
            out.write(json.dumps({**q, **res}, ensure_ascii=False) + "\n")
            out.flush()
            print(q["qid"], "✓" if not res.get("error") else "✗ " + res["error"][:60], res["seconds"], "s",
                  [t["name"] for t in res["tools"]])


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", choices=["data", "kb", "kbfresh"], required=True)
    ap.add_argument("--baseline", choices=["sql", "nokb"])
    ap.add_argument("--limit", type=int)
    ap.add_argument("--model", help="deepseek-flash / deepseek-v4-pro，默认 deepseek-flash")
    ap.add_argument("--repeat", type=int, default=1, help="同一配置重复跑几次，用来看稳定性")
    ap.add_argument("--qids", help="只跑这几题，逗号分隔；结果写成 spot_*.jsonl，不计入正式评测")
    a = ap.parse_args()
    llm, model = client(a.model)
    qs = load_questions(a.set)[: a.limit] if a.limit else load_questions(a.set)
    if a.qids:
        want = {x.strip() for x in a.qids.split(",") if x.strip()}
        qs = [q for q in qs if q["qid"] in want]
    stamp = dt.datetime.now().strftime('%Y%m%d_%H%M')
    tag = f"{a.set}_{a.baseline or 'agent'}_{model}_{stamp}"
    os.environ.setdefault("ASSISTANT_SANDBOX_DIR", str(RESULTS / "_sandbox" / tag))
    path = RESULTS / f"{'spot' if a.qids else 'run'}_{tag}.jsonl"
    by_role: dict[str, list] = {}
    for q in qs:
        by_role.setdefault(q["role"], []).append(q)
    import importlib.util
    spec = importlib.util.spec_from_file_location("oracle", ROOT / "eval" / "oracle.py")
    oracle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oracle)  # 独立标准答案：在本次运行用的同一份数据上现算
    key = oracle.answers()
    (ROOT / "eval" / "answer_key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8")
    with path.open("w", encoding="utf-8") as out:
        out.write(json.dumps({"_meta": {"model": model, "set": a.set, "baseline": a.baseline, "repeat": a.repeat,
                                        "prompt_version": None if a.baseline else prompt_version(),
                                        "data_as_of": key["D24"]["data_as_of"], "answer_key": key}},
                             ensure_ascii=False) + "\n")
        for rep in range(1, a.repeat + 1):
            for role, group in by_role.items():
                await run_role(role, [{**q, "repeat": rep} for q in group], a.baseline, out, llm, model)
    print("结果写入", path)


if __name__ == "__main__":
    asyncio.run(main())
