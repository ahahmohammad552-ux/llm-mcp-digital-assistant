"""评测打分：读取 runner 的结果，自动算 M1/M2/M3/M4/M7，并导出人工打分表（M5/M6 由你亲手打）。

用法：.venv\\Scripts\\python.exe eval\\score.py eval\\results\\run_xxx.jsonl [更多结果文件...]
"""
from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8")
KEY_FILE = ROOT / "eval" / "answer_key.json"
KEY = json.loads(KEY_FILE.read_text(encoding="utf-8")) if KEY_FILE.exists() else {}
DATA_TOOLS = {"query_funnel", "query_status", "query_amounts", "query_cycle_time", "list_items", "refresh_data"}  # 查数类工具；get_data_status 只取截至日和时间范围，不算查数


def numbers_in(text: str) -> list[float]:
    """抽出回答里的数字；“万”“亿”换算成元，便于和金额比对。"""
    out = []
    wan_header = "万元" in (text or "")  # 表头写“（万元）”、单元格只写数字的情况
    for m in re.finditer(r"(-?\d[\d,]*\.?\d*)\s*(亿|万)?", text or ""):
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        out.append(v)
        if m.group(2) == "万":
            out.append(v * 1e4)
        elif m.group(2) == "亿":
            out.append(v * 1e8)
        elif wan_header:
            out.append(v * 1e4)
    return out


def value_hit(exp, nums: list[float], text: str) -> bool:
    if isinstance(exp, str):
        return exp in (text or "")
    if isinstance(exp, bool) or exp is None:
        return True
    tol = 0.051 if isinstance(exp, float) and exp < 1000 else max(abs(exp) * 0.0005, 0.6)
    if isinstance(exp, float) and exp >= 1000:  # 金额：允许按万元四舍五入到两位
        return any(abs(n - exp) <= max(tol, 51) for n in nums)
    return any(abs(n - exp) <= tol for n in nums)


def flat(v):
    if isinstance(v, dict):
        for x in v.values():
            yield from flat(x)
    else:
        yield v


def _current_expectations() -> dict:
    """以当前测试题文件里的预期为准（测试集修正后，旧的运行结果也按新标准打分）。"""
    exp = {}
    for name in ("data_questions.csv", "kb_questions.csv", "kb_questions_draft.csv"):
        p = ROOT / "eval" / name
        if p.exists():
            for r in csv.DictReader(p.open(encoding="utf-8-sig")):
                exp.setdefault(r["qid"], r)
    return exp


def _tool_ok(exp_tools: list[str], called: list[str]) -> bool:
    """预期用“;”分隔表示都要调；单项内用“|”分隔表示任选其一。"""
    return all(any(alt in called for alt in tok.split("|")) for tok in exp_tools)


def _fill_alt_keys(key: dict) -> None:
    """早于 12-11 修正的结果文件里没有备选答案：截至日相同时，从 oracle 现算补上。"""
    if all(k in key for k in ALT_KEYS.values()):
        return
    try:
        sys.path.insert(0, str(ROOT / "eval"))
        import oracle
        cur = oracle.answers()
    except Exception:
        return
    if cur.get("D24") == key.get("D24"):
        for alt in ALT_KEYS.values():
            if alt not in key and alt in cur:
                key[alt] = cur[alt]


ALT_KEYS = {"D04": "D04_alt"}  # 题号 -> 备选答案；主答案或备选答案任一全部命中即算对


def _hit_all(q: str, ans: str) -> tuple[bool, str]:
    nums = numbers_in(ans)
    best = None
    for k in (q, ALT_KEYS.get(q)):
        if not k or k not in KEY:
            continue
        vals = list(flat(KEY[k]))
        hit = sum(value_hit(v, nums, ans) for v in vals)
        if hit == len(vals):
            return True, f"{hit}/{len(vals)}" + ("（备选口径）" if k != q else "")
        best = best or f"{hit}/{len(vals)}"
    return False, best or "-"


def score_file(path: Path) -> tuple[dict, list[dict]]:
    global KEY
    recs = [json.loads(l) for l in path.open(encoding="utf-8") if l.strip()]
    if recs and "_meta" in recs[0]:  # 用本次运行时现算的标准答案，避免数据推进后对不上
        KEY = dict(recs[0]["_meta"]["answer_key"])
        recs = recs[1:]
        _fill_alt_keys(KEY)
    cur = _current_expectations()
    for r in recs:
        if r["qid"] in cur:
            for k in ("expected_tool", "expected_behavior", "expected_doc_ids", "key_points"):
                if k in cur[r["qid"]]:
                    r[k] = cur[r["qid"]][k]
    for r in recs:  # 操作题没有单独写预期工具：答复题应查知识库；转人工题不应调数据工具
        if not r.get("expected_tool") and str(r.get("qid", "")).startswith("KQ"):
            r["expected_tool"] = "search_kb" if str(r.get("expected_behavior", "")).startswith("答复") else ""
    errors = [r for r in recs if r.get("error")]
    recs = [r for r in recs if not r.get("error")]
    m1 = m2 = m2n = m3 = m3n = m4 = m4n = link = linkn = 0
    secs, ncalls, manual = [], [], []
    per_q = {}  # qid -> [(路由对否, 数据对否)] 各次重复
    for r in recs:
        called = [t["name"] for t in r.get("tools", [])]
        exp_tools = [t for t in (r.get("expected_tool") or "").split(";") if t]
        if exp_tools:
            ok1 = _tool_ok(exp_tools, called)
        else:  # 预期不调数据工具（拒答、追问）
            ok1 = not (set(called) & DATA_TOOLS)
        if "run_sql" in called:  # 基线 B1 没有口径工具，路由不适用
            ok1 = None
        m1 += bool(ok1)
        ans = r.get("answer") or ""
        q = r["qid"]
        if q in KEY:
            ok2, detail = _hit_all(q, ans)
            m2n += 1
            m2 += ok2
            per_q.setdefault(q, []).append(ok2)
            r["_m2_detail"] = detail
            if r.get("category") == "数据":
                m3n += 1
                y, mo, da = KEY["D24"]["data_as_of"].split("-")
                pat = rf"截至.{{0,15}}({y}-{mo}-{da}|{int(mo)}\s*月\s*0?{int(da)}\s*日|{mo}-{da}|{int(mo)}/{int(da)})"
                m3 += bool(re.search(pat, ans))
        exp_docs = {x.strip() for x in (r.get("expected_doc_ids") or "").split(";") if x.strip()}
        if exp_docs:
            m4n += 1
            got = set()
            for t in r.get("tools", []):
                if t["name"] == "search_kb":
                    got |= set(re.findall(r"KB-\d{3}", t.get("result", "")))
            m4 += bool(exp_docs & got)
            linkn += 1
            link += "kb.example.local" in ans
        secs.append(r.get("seconds", 0))
        ncalls.append(len(called))
        need = "满意度" if (q.startswith(("KQ", "KF", "B", "N")) or q == "D25") else "—（自动打分）"
        if int(r.get("repeat", 1)) != 1:
            continue
        manual.append({"qid": q, "需要你打": need, "question": r["question"], "expected_behavior": r.get("expected_behavior", ""),
                       "key_points": r.get("key_points", ""), "called_tools": ";".join(called),
                       "answer": ans, "auto_M2": r.get("_m2_detail", ""),
                       "满意度_1到5": "", "备注": ""})
    n = len(recs)
    is_sql = any(t["name"] == "run_sql" for r in recs for t in r.get("tools", []))
    no_tools = "nokb" in path.name
    summary = {
        "文件": path.name, "题数": n + len(errors), "网络错误未作答": len(errors),
        "M1 路由准确率": "不适用（对照组没有口径工具）" if is_sql else "不适用（对照组不给工具）" if no_tools else (f"{m1}/{n} = {m1 / n:.0%}" if n else "-"),
        "M2 数据准确率": f"{m2}/{m2n} = {m2 / m2n:.0%}" if m2n else "-",
        "M3 口径说明率（写明截至日）": f"{m3}/{m3n} = {m3 / m3n:.0%}" if m3n else "-",
        "M4 检索命中率 Hit@3": f"{m4}/{m4n} = {m4 / m4n:.0%}" if m4n else "-",
        "附链接率": f"{link}/{linkn} = {link / linkn:.0%}" if linkn else "-",
        "重复次数": max((int(r.get("repeat", 1)) for r in recs), default=1),
        "数据题三次结果一致的比例": (f"{sum(1 for v in per_q.values() if len(set(v)) == 1)}/{len(per_q)}"
                             if per_q and max(len(v) for v in per_q.values()) > 1 else "-"),
        "M7 平均耗时（秒）": round(sum(secs) / n, 1) if n else "-",
        "M7 平均工具调用次数": round(sum(ncalls) / n, 1) if n else "-",
    }
    return summary, manual


CONFIG_ORDER = ["data_agent", "kb_agent", "kbfresh_agent", "data_sql", "kb_nokb"]


def latest_runs() -> list[Path]:
    """每个“题组 × 配置 × 模型”取最新一次运行。"""
    res = ROOT / "eval" / "results"
    latest = {}
    for f in sorted(res.glob("run_*_deepseek-*.jsonl")):
        parts = f.stem.split("_")  # run, set, baseline, model, date, time
        latest[(parts[1] + "_" + parts[2], parts[3])] = f
    return [latest[k] for k in sorted(latest, key=lambda k: (CONFIG_ORDER.index(k[0]) if k[0] in CONFIG_ORDER else 9, k[1]))]


def main():
    files = [Path(p) for p in sys.argv[1:]]
    if not files:  # 不带参数：四种配置各取最新一次
        files = latest_runs()
    if not files:
        sys.exit("还没有评测结果。先运行 eval\\runner.py。")
    lines = ["# 评测报告（自动部分）", "", "| 指标 | " + " | ".join(f.stem for f in files) + " |",
             "|---|" + "---|" * len(files)]
    sums = []
    for f in files:
        s, manual = score_file(f)
        sums.append(s)
        out = ROOT / "eval" / "results" / f"人工打分表_{f.stem}.csv"
        if not manual:
            continue
        with out.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(manual[0].keys()))
            w.writeheader()
            w.writerows(manual)
        print("人工打分表 →", out)
    for k in list(sums[0].keys())[1:]:
        lines.append(f"| {k} | " + " | ".join(str(s.get(k, "-")) for s in sums) + " |")
    lines += ["", "> 回答质量由 Claude 评审（正确性）和产品负责人（满意度）共同评分，见评测报告。",
              "> 数字为模拟数据上的离线评测结果。"]
    rep = ROOT / "eval" / "results" / "评测报告_自动部分.md"
    rep.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
