"""导出给 Claude 评审的答卷：每个模型取第 1 次重复的操作题、陌生问法题、边界题，以及“没有知识库”对照组。

用法：.venv\\Scripts\\python.exe eval\\export_for_judge.py [--metric]
输出：eval\\results\\judge_input_<模型>.csv；加 --metric 时只导出口径解释题 D20–D22（附工具返回的口径原文），
      输出 judge_input_metric_<模型>.csv
"""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "eval" / "results"
sys.path.insert(0, str(ROOT / "eval"))
from score import latest_runs, _current_expectations  # noqa: E402

KEEP = {"kb_agent": "操作题·智能体", "kbfresh_agent": "陌生问法·智能体", "kb_nokb": "操作题·没有知识库",
        "data_agent": "边界题·智能体"}


METRIC_QIDS = ("D20", "D21", "D22")  # 口径解释题：12-11 补评，对照工具返回的口径原文判对错


def _ver(f: Path) -> str:
    first = json.loads(f.open(encoding="utf-8").readline())
    return (first.get("_meta") or {}).get("prompt_version") or "v2.6"


def main():
    """--model 只导出该模型；--with-metric 把口径解释题一起导出。按模型和规矩版本命名：judge_input_<模型>_<版本>.csv"""
    sys.stdout.reconfigure(encoding="utf-8")
    metric = "--metric" in sys.argv
    with_metric = "--with-metric" in sys.argv
    only = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else None
    vers = {}
    cur = _current_expectations()
    by_model = {}
    for f in latest_runs():
        parts = f.stem.split("_")
        cfg, model = parts[1] + "_" + parts[2], parts[3]
        if cfg not in KEEP or (only and model != only):
            continue
        vers[model] = _ver(f) if cfg != "kb_nokb" else vers.get(model, _ver(f))
        for line in f.open(encoding="utf-8"):
            r = json.loads(line)
            if "_meta" in r or int(r.get("repeat", 1)) != 1:
                continue
            q = r["qid"]
            if metric:
                if cfg != "data_agent" or q not in METRIC_QIDS:
                    continue
            elif cfg == "data_agent" and not (q.startswith(("B", "N")) or q == "D25"
                                              or (with_metric and q in METRIC_QIDS)):
                continue
            if only and cfg == "kb_nokb":
                continue
            e = cur.get(q, {})
            by_model.setdefault(model, []).append({
                "id": f"{cfg}:{q}", "组别": KEEP[cfg], "qid": q, "身份": r.get("role", ""),
                "问题": r["question"], "预期行为": e.get("expected_behavior", r.get("expected_behavior", "")),
                "应命中文档": e.get("expected_doc_ids", ""), "答案要点": e.get("key_points", ""),
                "调用的工具": ";".join(t["name"] for t in r.get("tools", [])),
                "助手回答": r.get("answer") or f"（未作答：{r.get('error', '')}）",
                **({"工具返回的口径原文": "\n".join(t.get("result", "") for t in r.get("tools", [])
                                              if t["name"] == "explain_metric")} if (metric or with_metric) else {})})
    for model, rows in by_model.items():
        out = RES / (f"judge_input_{model}_{vers.get(model, 'v2.6')}.csv" if only
                     else f"judge_input_{'metric_' if metric else ''}{model}.csv")
        with out.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(out, len(rows), "条")


if __name__ == "__main__":
    main()
