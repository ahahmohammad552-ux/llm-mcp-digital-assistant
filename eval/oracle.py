"""标准答案：只读原始单据 CSV 和生成器的 _ground_truth.csv，独立计算数据题的标准答案。

刻意不 import assistant 或 sync 里的任何代码——它是用来检验工具口径的“第二把尺子”。
输出 eval/answer_key.json：{qid: {key: 值}}。
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "erp_mock"
sys.stdout.reconfigure(encoding="utf-8")


def rd(name):
    with (RAW / f"{name}.csv").open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def d(s):
    return date.fromisoformat(s) if s else None


def build():
    meta = json.loads((RAW / "_meta.json").read_text(encoding="utf-8"))
    D = d(meta["as_of"])
    gt = {r["req_no"]: r for r in rd("_ground_truth")}
    reqs = {r["单据编号"]: r for r in rd("需求申请单")}
    # 自己建链：订单 → 合同/采购申请 → 需求
    sq_to_xq = {r["单据编号"]: r["来源单据编号"] for r in rd("采购申请单")}
    ht_to_sq = {r["合同编号"]: r["来源单据编号"] for r in rd("采购合同")}
    po_req, po_amt = {}, {}
    for r in rd("采购订单"):
        src = r["来源单据编号"]
        sq = ht_to_sq.get(src) if src.startswith("HT") else src
        xq = sq_to_xq.get(sq or "")
        if xq and xq.startswith("XQ"):
            po_req[r["单据编号"]] = xq
            po_amt[r["单据编号"]] = float(r["价税合计"] or 0)
    has_ap, ap_amt = defaultdict(bool), defaultdict(float)
    for r in rd("财务应付单"):
        xq = po_req.get(r["核心单据号"])
        if xq:
            has_ap[xq] = True
            ap_amt[xq] += float(r["应付金额"] or 0)
    paid = defaultdict(float)
    for r in rd("付款单"):
        if r["单据编号"].startswith("FK") and r["付款状态"] == "已付款":
            xq = po_req.get(r["核心单据号"])
            if xq:
                paid[xq] += float(r["实付金额"] or 0)
    order_amt = defaultdict(float)
    for po, xq in po_req.items():
        order_amt[xq] += po_amt[po]

    rows = []
    for no, r in reqs.items():
        g = gt[no]
        c = int(g["class_code"])
        kd = d(g["key_date"])
        days = (D - kd).days if kd else None
        aging = None if days is None else ("在途" if days <= 30 else "关注" if days <= 120 else "停滞")
        rows.append({
            "no": no, "dept": r["需求部门"], "company": r["需求组织"], "biz": r["业务类型"],
            "apply": d(r["申请日期"]), "approved": r["单据状态"] == "已审核", "cls": c,
            "prepaid": g["prepaid"] in ("1", "True", "true"), "aging": aging if c in (3, 5, 7) else None,
            "to_order": c >= 5, "to_ap": has_ap[no], "closed": c == 9, "r2": g["r2_candidate"] in ("1", "True", "true"),
            "est": float(r["预估金额"] or 0), "po_amt": order_amt[no], "ap_amt": ap_amt[no], "paid": paid[no],
        })
    return D, rows


def answers():
    D, rows = build()
    Y0 = date(D.year, 1, 1)
    base = [x for x in rows if Y0 <= x["apply"] <= D]

    def sel(dept=None, company=None, biz=None, month=None):
        out = base
        if dept:
            out = [x for x in out if x["dept"] == dept]
        if company:
            out = [x for x in out if x["company"] == company]
        if biz:
            out = [x for x in out if x["biz"] == biz]
        if month:
            out = [x for x in out if x["apply"].month == month]
        return out

    def pct(a, b):
        return round(a / b * 100, 1) if b else None

    def funnel(xs):
        t, ap = len(xs), sum(x["approved"] for x in xs)
        o, p, c = sum(x["to_order"] for x in xs), sum(x["to_ap"] for x in xs), sum(x["closed"] for x in xs)
        return {"total": t, "approved": ap, "to_order": o, "to_payable": p, "closed": c,
                "order_rate_all": pct(o, t), "order_rate_approved": pct(o, ap),
                "close_rate_all": pct(c, t), "close_rate_approved": pct(c, ap)}

    depts = sorted({x["dept"] for x in base})
    stalled = [x for x in base if x["aging"] == "停滞"]
    by_dept_stalled = {k: sum(1 for x in stalled if x["dept"] == k) for k in depts}
    key = {
        "D01": {k: funnel(sel(dept="研发部"))[k] for k in ("total", "to_order")},
        "D02": {k: funnel(sel(dept="研发部"))[k] for k in ("order_rate_all", "order_rate_approved")},
        "D03": {k: funnel(sel(company="华东公司"))[k] for k in ("close_rate_all", "close_rate_approved")},
        "D04": {k: funnel(sel(biz="服务类"))[k] for k in ("total", "to_order", "to_payable", "closed")},
        # D04 问“每个环节还剩多少”，按当前状态答各环节剩余量同样正确（12-11 修正，见测试集修正说明）
        # 只要求“还在路上”的各环节剩余量：审批中、待下单、待挂应付、待申请付款、待付款
        "D04_alt": {f"class{c}": sum(1 for x in sel(biz="服务类") if x["cls"] == c) for c in (2, 3, 5, 7, 8)},
        "D05": {"to_order": funnel(sel(month=10))["to_order"]},
        "D06": {"class3": sum(1 for x in sel(dept="研发部") if x["cls"] == 3)},
        "D07": {"stalled": len(stalled),
                "stalled_by_stage": {s: sum(1 for x in stalled if x["cls"] == c)
                                     for c, s in ((3, "待下单"), (5, "待挂应付"), (7, "待申请付款"))}},
        "D08": {"stalled_count": sum(1 for x in stalled if x["dept"] == "研发部")},
        "D09": {"r2_count": sum(1 for x in base if x["r2"])},
        "D10": {"class7": sum(1 for x in base if x["cls"] == 7),
                "class7_ap_amount": round(sum(x["ap_amt"] for x in base if x["cls"] == 7), 2)},
        "D11": {"terminated": sum(1 for x in base if x["cls"] in (4, 6))},
        "D12": {"class2": sum(1 for x in base if x["cls"] == 2)},
        "D13": {"paid_amount": round(sum(x["paid"] for x in base if x["closed"]), 2),
                "prepaid_amount": round(sum(x["paid"] for x in base if x["closed"] and x["prepaid"]), 2)},
        "D14": {"est_amount_by_dept": {k: round(sum(x["est"] for x in sel(dept=k)), 2) for k in depts}},
        "D15": {"po_amount": round(sum(x["po_amt"] for x in sel(biz="物料类") if x["to_order"]), 2)},
        "D16": {"peak": max(len(sel(month=m)) for m in range(1, D.month)),
                "low": min(len(sel(month=m)) for m in range(1, D.month))},  # 只比完整月份的最高和最低
        "D17": {"order_rate_all_by_company": {c: funnel(sel(company=c))["order_rate_all"]
                                              for c in ("华北公司", "华东公司", "西北公司")}},
        "D18": {"top_stalled_dept": max(by_dept_stalled, key=by_dept_stalled.get),
                "top_stalled_count": max(by_dept_stalled.values())},
        "D19": {"close_rate_all_by_biz": {b: funnel(sel(biz=b))["close_rate_all"]
                                          for b in ("物料类", "服务类", "费用类", "资产类")}},
        "D23": {"stalled_count": sum(1 for x in stalled if x["dept"] == "研发部")},
        "D24": {"data_as_of": D.isoformat()},
    }
    return key


if __name__ == "__main__":
    k = answers()
    out = ROOT / "eval" / "answer_key.json"
    out.write_text(json.dumps(k, ensure_ascii=False, indent=1), encoding="utf-8")
    print("标准答案写入", out)
    for q, v in k.items():
        print(q, json.dumps(v, ensure_ascii=False)[:160])
