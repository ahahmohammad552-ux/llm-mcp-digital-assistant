"""合成最终评测报告：① 客观指标（score.py）+ ② Claude 评审正确性 + ③ 产品负责人满意度，按 60/40 合成综合分。

用法：打完满意度后运行
  .venv\\Scripts\\python.exe eval\\report.py [--model deepseek-flash]
读取：
  - 各配置最新一次结果 run_*.jsonl（score.latest_runs）
  - Claude 评审：results\\judge_output_{A,B}.csv、judge_output_metric_{A,B}.csv；A/B 对应哪个模型见 _judge_private 下的映射
  - 满意度：results\\满意度打分表_<模型>.xlsx 的“打分”页
输出 eval\\results\\评测报告.md
规则（评分方案.md，决策记录 D22）：每题正确性 ÷2×100 占 60%，满意度 (分−1)÷4×100 占 40%；
正确性为 0 的题综合分记 0（一票否决）；评审 2 分而满意度 ≤2、或评审 0 分而满意度 ≥4 的题进分歧清单。
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "eval" / "results"
sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(ROOT / "eval"))

from score import latest_runs, score_file  # noqa: E402

W_CORRECT, W_SATIS = 0.6, 0.4
CFG_NAME = {"data_agent": "数据和边界题·智能体", "kb_agent": "操作题·智能体", "kbfresh_agent": "陌生问法·智能体",
            "data_sql": "数据题·对照组：自由写 SQL", "kb_nokb": "操作题·对照组：没有知识库"}
SHOW = ["M1 路由准确率", "M2 数据准确率", "数据题三次结果一致的比例", "M3 口径说明率（写明截至日）",
        "M4 检索命中率 Hit@3", "附链接率", "M7 平均耗时（秒）", "M7 平均工具调用次数"]
JUDGE_GROUP = [("边界题", lambda i: i.startswith("data_agent:") and not i.split(":")[1].startswith("D2") or i == "data_agent:D25"),
               ("口径解释", lambda i: i in ("data_agent:D20", "data_agent:D21", "data_agent:D22")),
               ("操作题", lambda i: i.startswith("kb_agent:")),
               ("陌生问法", lambda i: i.startswith("kbfresh_agent:")),
               ("操作题·没有知识库（对照）", lambda i: i.startswith("kb_nokb:"))]


def short(model: str) -> str:
    return model.replace("deepseek-", "")


def judge_scores() -> dict[str, dict[str, dict]]:
    """“模型@规矩版本” -> {id: {"正确性": int, "参考答案": str, "理由": str}}。
    v2.6 的两模型匿名评审是 judge_output_{A,B}.csv（A/B 映射在 _judge_private）；之后的是 judge_output_<模型>_<版本>.csv。"""
    files = []
    mp = RES / "_judge_private" / "_judge_mapping_DO_NOT_SHOW.txt"
    if mp.exists():
        label = dict(line.strip().split("=", 1) for line in mp.read_text(encoding="utf-8").splitlines() if "=" in line)
        for tag, model in label.items():
            files += [(f"{model}@v2.6", RES / f"judge_output_{tag}.csv"), (f"{model}@v2.6", RES / f"judge_output_metric_{tag}.csv")]
    for p in RES.glob("judge_output_deepseek-*_v*.csv"):
        model, ver = p.stem[len("judge_output_"):].rsplit("_", 1)
        files.append((f"{model}@{ver}", p))
    out: dict[str, dict] = {}
    for key, p in files:
        if not p.exists():
            continue
        for r in csv.DictReader(p.open(encoding="utf-8-sig")):
            if str(r.get("正确性", "")).strip() in ("0", "1", "2"):
                out.setdefault(key, {})[r["id"]] = {"正确性": int(r["正确性"]), "参考答案": r.get("参考答案", ""),
                                                    "理由": r.get("理由", "")}
    return out


def run_version(f: Path) -> str:
    meta = json.loads(f.open(encoding="utf-8").readline()).get("_meta") or {}
    if meta.get("baseline"):
        return ""
    return meta.get("prompt_version") or "v2.6"


def overrides(model: str, ver: str = "v2.6") -> dict[str, dict]:
    """分歧复核：产品负责人复核后改定的正确性（评分方案“分歧复核”），results\\分歧复核.csv。"""
    p = RES / "分歧复核.csv"
    if not p.exists():
        return {}
    return {r["qid"]: {"正确性": int(r["复核后正确性"]), "理由": r.get("理由", "")}
            for r in csv.DictReader(p.open(encoding="utf-8-sig"))
            if r.get("模型") == model and (r.get("版本") or "v2.6") == ver
            and str(r.get("复核后正确性", "")).strip() in ("0", "1", "2")}


def satisfaction(model: str) -> list[dict]:
    p = RES / f"满意度打分表_{model}.xlsx"
    if not p.exists():
        return []
    from openpyxl import load_workbook
    ws = load_workbook(p, data_only=True)["打分"]
    head = [c.value for c in ws[1]]
    rows = []
    for vals in ws.iter_rows(min_row=2, values_only=True):
        r = dict(zip(head, vals))
        s = r.get("满意度_1到5")
        try:
            s = int(s)
        except (TypeError, ValueError):
            continue
        if 1 <= s <= 5:
            rows.append({"qid": r["题号"], "题组": r["题组"], "问题": r["问题"], "满意度": s,
                         "备注": r.get("备注（可空）") or ""})
    return rows


def usage(run: Path) -> tuple[float, float]:
    recs = [json.loads(line) for line in run.open(encoding="utf-8")][1:]
    n = len(recs) or 1
    return (sum(r.get("usage", {}).get("prompt", 0) for r in recs) / n,
            sum(r.get("usage", {}).get("completion", 0) for r in recs) / n)


def spearman(xs: list[float], ys: list[float]) -> float | None:
    def rank(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return r
    if len(xs) < 3:
        return None
    a, b = rank(xs), rank(ys)
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    return cov / (va * vb) ** 0.5 if va and vb else None


def main():
    model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else "deepseek-flash"
    runs = latest_runs()
    if not runs:
        sys.exit("还没有评测结果。")
    auto, manual_rows, tok = {}, {}, {}
    for f in runs:
        parts = f.stem.split("_")
        cfg, m = parts[1] + "_" + parts[2], parts[3]
        s, man = score_file(f)
        auto[(cfg, m)] = s
        manual_rows[(cfg, m)] = man
        tok[(cfg, m)] = usage(f)
    models = sorted({m for _, m in auto})
    judge = judge_scores()
    ver = {(f.stem.split("_")[1] + "_" + f.stem.split("_")[2], f.stem.split("_")[3]): run_version(f) for f in runs}
    agent_ver = {m: ver.get(("data_agent", m), "v2.6") for m in models}
    jkey = {m: f"{m}@{agent_ver[m]}" if f"{m}@{agent_ver[m]}" in judge else f"{m}@v2.6" for m in models}

    L = ["# 评测报告", "",
         "> 模拟数据上的离线评测，每题跑 3 次。三层评分：① 客观指标由脚本对照独立标准答案计算；"
         "② 回答正确性由 Claude 匿名评审（0/1/2，评审时不知道答卷来自哪个模型）；③ 满意度由产品负责人打（1–5）。"
         "②③ 按 60/40 合成综合分，见评分方案.md。", ""]

    # 一、客观指标
    L += ["## 一、客观指标（脚本自动计算）", ""]
    cols = [(c, m) for c in CFG_NAME for m in models if (c, m) in auto]
    L.append("| 指标 | " + " | ".join(f"{CFG_NAME[c]}<br>{short(m)} {ver.get((c, m), '')}".rstrip() for c, m in cols) + " |")
    L.append("|---|" + "---|" * len(cols))
    for k in SHOW:
        vals = [str(auto[cm].get(k, "-")) for cm in cols]
        if all(v in ("-", "") for v in vals):
            continue
        L.append(f"| {k} | " + " | ".join(v.replace("不适用（对照组没有口径工具）", "不适用").replace("不适用（对照组不给工具）", "不适用")
                                            for v in vals) + " |")
    L.append("| 每题平均输入 / 输出 token | " + " | ".join(f"{tok[cm][0]:,.0f} / {tok[cm][1]:,.0f}" for cm in cols) + " |")
    L += ["", "> 列名里的 v2.x 是智能体规矩的版本；对照组不用规矩。花费以 DeepSeek 账单为准；token 用量仅供比较。", ""]

    # 二、回答正确性
    L += ["## 二、回答正确性（Claude 匿名评审，第 1 次运行）", ""]
    if judge:
        L.append("| 题组 | " + " | ".join(f"{short(m)} {jkey[m].split('@')[1]} 平均分（满分 2）| 0 分题" for m in models) + " |")
        L.append("|---|" + "---|---|" * len(models))
        for g, test in JUDGE_GROUP:
            cells = []
            for m in models:
                jk = f"{m}@v2.6" if g.startswith("操作题·没有知识库") else jkey[m]  # 对照组不用规矩，沿用 v2.6 的评审
                sc = [v["正确性"] for i, v in judge.get(jk, {}).items() if test(i)]
                zero = [i.split(":")[1] for i, v in judge.get(jk, {}).items() if test(i) and v["正确性"] == 0]
                cells.append(f"{sum(sc) / len(sc):.2f}（{len(sc)} 题）" if sc else "-")
                cells.append(("、".join(zero) if len(zero) <= 4 else f"{len(zero)} 题") if sc else "-")
            L.append(f"| {g} | " + " | ".join(cells) + " |")
        L.append("")
    else:
        L += ["（还没有评审结果。）", ""]
    # 评审只看第 1 次运行；这里补 3 次运行里的两类行为问题，避免只看一次下结论
    L += ["评审只看第 1 次运行。3 次运行里的两类行为问题（脚本统计）。"
          "v2.10 起所有工单先出草稿、申请人确认后才提交（D29），单轮里直接提交都算问题；v2.9.1 及以前按 D25，N02 直接建单是对的：", ""]
    for m in models:
        recs = []
        for c in ("data_agent", "kb_agent", "kbfresh_agent"):
            f = next((x for x in runs if x.stem.split("_")[1] + "_" + x.stem.split("_")[2] == c and x.stem.split("_")[3] == m), None)
            if f:
                recs += [json.loads(line) for line in f.open(encoding="utf-8")][1:]
        empty = sorted({f"{r['qid']}" for r in recs if not (r.get("answer") or "").strip()})
        n_empty = sum(1 for r in recs if not (r.get("answer") or "").strip())
        # D29 起：工单必须先出草稿、申请人确认后才提交；单轮评测里出现 confirm=true 就是没经确认直接提交
        direct = [r for r in recs if any(t["name"] == "create_ticket" and (t.get("args") or {}).get("confirm") in (True, "true")
                                         for t in r.get("tools", []))]
        nn = sum(1 for r in recs if any(t["name"] == "create_ticket" for t in r.get("tools", [])))
        L.append(f"- {short(m)}：空回答 {n_empty}/{len(recs)} 次{('（' + '、'.join(empty) + '）') if empty else ''}；"
                 f"调用了登记工单的 {nn} 次里，没经申请人确认就提交 {len(direct)} 次。")
    L.append("")

    # 三、综合分
    sat = satisfaction(model)
    L += [f"## 三、综合分（选定模型 {short(model)}：正确性 60% + 满意度 40%）", ""]
    if not sat:
        L += [f"（满意度还没打：results\\满意度打分表_{model}.xlsx）", ""]
    else:
        auto_ok = {}  # 数据题没有评审，正确性用脚本自动核对代替：对 = 2，错 = 0
        for r in manual_rows.get(("data_agent", model), []):
            d = str(r.get("auto_M2", ""))
            if "/" in d:
                a, b = d.split("（")[0].split("/")
                auto_ok[r["qid"]] = 2 if a == b else 0
        jver = jkey.get(model, f"{model}@v2.6").split("@")[1]
        jm = {i.split(":")[1]: v for i, v in judge.get(jkey.get(model, ""), {}).items() if not i.startswith("kb_nokb:")}
        ov = overrides(model, jver)
        items, disagree = [], []
        for r in sat:
            q = r["qid"]
            c0 = jm[q]["正确性"] if q in jm else auto_ok.get(q)
            if c0 is None:
                continue
            c = ov[q]["正确性"] if q in ov else c0
            if (c0 == 2 and r["满意度"] <= 2) or (c0 == 0 and r["满意度"] >= 4):
                disagree.append({**r, "正确性": c0, "评审理由": jm.get(q, {}).get("理由", "脚本自动核对"),
                                 "复核": f"{ov[q]['正确性']}：{ov[q]['理由']}" if q in ov else "待复核"})
            comp = 0.0 if c == 0 else W_CORRECT * c / 2 * 100 + W_SATIS * (r["满意度"] - 1) / 4 * 100
            items.append({**r, "正确性": c, "评审原分": c0, "综合分": comp, "来源": "评审" if q in jm else "脚本"})
        groups = ["边界题", "口径解释", "操作题", "陌生问法", "数据题"]
        L.append("| 题组 | 题数 | 正确性均分（满分 2） | 满意度均分（满分 5） | 综合分均值（满分 100） | 被一票否决 |")
        L.append("|---|---|---|---|---|---|")
        for g in groups + ["合计"]:
            xs = items if g == "合计" else [x for x in items if x["题组"] == g]
            if not xs:
                continue
            n = len(xs)
            L.append(f"| {g} | {n} | {sum(x['正确性'] for x in xs) / n:.2f} | {sum(x['满意度'] for x in xs) / n:.2f} | "
                     f"{sum(x['综合分'] for x in xs) / n:.1f} | {sum(1 for x in xs if x['正确性'] == 0)} |")
        if jver != "v2.6":
            L += ["", f"> 正确性按 {jver} 的回答评审；满意度是作者对 v2.6 回答打的分，这里沿用。"
                      "两者不是同一批回答，v2.6 的同批综合分见第七节。"]
        L += ["", "> 数据题没有评审，正确性用脚本对标准答案的结果代替（对 = 2，错 = 0）。"
              + (f"已按分歧复核改定 {len(ov)} 题，见第四节。" if ov else ""), ""]

        # 四、分歧清单
        L += ["## 四、分歧清单（请复核并写一句理由）", ""]
        if disagree:
            L.append("| 题号 | 问题 | 评审正确性 | 作者的满意度 | 评审理由 | 复核结果 |")
            L.append("|---|---|---|---|---|---|")
            for d in disagree:
                L.append(f"| {d['qid']} | {d['问题']} | {d['正确性']} | {d['满意度']} | {d['评审理由']} | {d['复核']} |")
        else:
            L.append("没有分歧大的题。")
        L.append("")

        # 五、一致性
        rho = spearman([x["正确性"] for x in items], [x["满意度"] for x in items])
        L += ["## 五、评审和作者的一致性", "",
              f"- 两者都有分的题：{len(items)} 题；分歧大的题：{len(disagree)} 题（{len(disagree) / len(items):.0%}）。",
              f"- 正确性和满意度的等级相关（Spearman）：{rho:.2f}。" if rho is not None else "- 等级相关：题数太少或分数没有差异，算不出。",
              "- 相关不高不一定是问题：正确性管“对不对”，满意度管“好不好用”。"
              + ("分歧题超过两成，说明双方标准没对齐，建议先对一次标准再看综合分。" if len(disagree) > 0.2 * len(items)
                 else "分歧题不多，双方标准基本一致。")]
        top = max(x["满意度"] for x in items)
        share = sum(1 for x in items if x["满意度"] == top) / len(items)
        if share >= 0.8:
            L.append(f"- 满意度有 {share:.0%} 是 {top} 分，几乎没有区分度，相关系数参考意义不大；"
                     "综合分的差别主要来自评审正确性。满意度更有价值的是备注，见第六节。")
        L.append("")

        # 六、作者的备注
        notes = [x for x in sat if str(x["备注"]).strip()]
        L += ["## 六、作者的备注", ""]
        if notes:
            L.append("| 题号 | 问题 | 满意度 | 备注 |")
            L.append("|---|---|---|---|")
            for x in notes:
                L.append(f"| {x['qid']} | {x['问题']} | {x['满意度']} | {str(x['备注']).replace(chr(10), ' ')} |")
            L += ["", "> 每条备注怎么处理的，见 测试集修正说明.md 第 5 轮。"]
        else:
            L.append("没有备注。")
        L.append("")

    # 七、规矩版本对比：同一模型、智能体三组，每个版本取最新一次
    by_ver: dict[str, dict] = {}
    for f in sorted(RES.glob(f"run_*_agent_{model}_*.jsonl")):
        parts = f.stem.split("_")
        by_ver.setdefault(run_version(f), {})[parts[1] + "_" + parts[2]] = f
    if len(by_ver) > 1:
        vs = sorted(by_ver)
        L += [f"## 七、规矩版本对比（{short(model)}，每题 3 次）", ""]
        L.append("| 题组 · 指标 | " + " | ".join(vs) + " |")
        L.append("|---|" + "---|" * len(vs))
        sc = {v: {c: score_file(f)[0] for c, f in by_ver[v].items()} for v in vs}
        for c, keys in (("data_agent", ["M1 路由准确率", "M2 数据准确率", "数据题三次结果一致的比例", "M3 口径说明率（写明截至日）", "M7 平均耗时（秒）"]),
                        ("kb_agent", ["M1 路由准确率", "M4 检索命中率 Hit@3", "M7 平均耗时（秒）"]),
                        ("kbfresh_agent", ["M1 路由准确率", "M4 检索命中率 Hit@3", "M7 平均耗时（秒）"])):
            for k in keys:
                L.append(f"| {CFG_NAME[c]} · {k} | " + " | ".join(str(sc[v].get(c, {}).get(k, "-")) for v in vs) + " |")
        for g, test in JUDGE_GROUP[:4]:
            cells = []
            for v in vs:
                xs = [x["正确性"] for i, x in judge.get(f"{model}@{v}", {}).items() if test(i)]
                cells.append(f"{sum(xs) / len(xs):.2f}（{len(xs)} 题）" if xs else "-")
            L.append(f"| 评审正确性 · {g} | " + " | ".join(cells) + " |")
        if sat:
            for v in vs:
                jm_v = {i.split(":")[1]: x for i, x in judge.get(f"{model}@{v}", {}).items() if not i.startswith("kb_nokb:")}
                ov_v = overrides(model, v)
                tot = []
                for r in sat:
                    c0 = jm_v.get(r["qid"], {}).get("正确性")
                    if c0 is None:
                        continue
                    c = ov_v.get(r["qid"], {}).get("正确性", c0)
                    tot.append(0.0 if c == 0 else W_CORRECT * c / 2 * 100 + W_SATIS * (r["满意度"] - 1) / 4 * 100)
                if tot:
                    L.append(f"| 综合分（评审过的 {len(tot)} 题，{v}） | " + " | ".join(
                        f"{sum(tot) / len(tot):.1f}" if x == v else "" for x in vs) + " |")
        L += ["", "> v2.6 是满意度打分时的版本；之后的版本按作者的备注和澄清修改，见测试集修正说明。", ""]

    out = RES / "评测报告.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))
    print("\n写入", out)


if __name__ == "__main__":
    main()
