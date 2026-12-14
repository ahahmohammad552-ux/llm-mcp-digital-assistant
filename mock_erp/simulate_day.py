"""模拟"每天有新单据"：把数据截至日往后推一天，追加当天的新需求和进度，并同步更新
_meta.json 与 _ground_truth.csv。只用标准库。

用法（项目根目录）：
    .venv\\Scripts\\python.exe -m mock_erp.simulate_day [--out data\\erp_mock]
然后重跑 .venv\\Scripts\\python.exe -m sync.run_sync，校验应仍为 0 差异。

标准答案的类别变化由本脚本"自己安排的进度动作"直接推出（例如 ⑦ 里新开了付款申请 -> 变 ⑧），
不调用同步层逻辑；R1/R2 标志依据原始单据日期用独立的简易逻辑重算。
"""
import argparse
import csv
import json
import random
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from .generator import CLASS_NAMES, TABLE_COLS, TABLE_ORDER


def td(n):
    return timedelta(days=int(n))


def _load(out):
    tables = {}
    for t in TABLE_ORDER:
        with open(out / (t + ".csv"), encoding="utf-8-sig", newline="") as f:
            tables[t] = list(csv.DictReader(f))
    return tables


def _save(out, tables):
    for t in TABLE_ORDER:
        cols = TABLE_COLS[t]
        with open(out / (t + ".csv"), "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(cols)
            for r in tables[t]:
                w.writerow([r.get(c, "") for c in cols])


class Sim:
    def __init__(self, out):
        self.out = Path(out)
        meta = json.loads((self.out / "_meta.json").read_text(encoding="utf-8"))
        self.meta = meta
        self.old = date.fromisoformat(meta["as_of"])
        self.today = self.old + td(1)
        self.rnd = random.Random(meta.get("seed", 42) * 1000 + self.today.toordinal())
        self.T = _load(self.out)
        with open(self.out / "_ground_truth.csv", encoding="utf-8-sig", newline="") as f:
            self.truth = {r["req_no"]: r for r in csv.DictReader(f)}
        self.log = defaultdict(int)

    # ---------- 编号 ----------
    def next_no(self, table, prefix):
        mx = 0
        for r in self.T[table]:
            no = r["单据编号"] if "单据编号" in r else r["合同编号"]
            if no.startswith(prefix + "-"):
                mx = max(mx, int(no.split("-")[-1]))
        return "%s-%d-%05d" % (prefix, self.today.year, mx + 1)

    def add(self, table, prefix, **row):
        nocol = "合同编号" if table == "采购合同" else "单据编号"
        row[nocol] = self.next_no(table, prefix)
        self.T[table].append(row)
        return row

    # ---------- 索引 ----------
    def index(self):
        T = self.T
        self.xq = {r["单据编号"]: r for r in T["需求申请单"]}
        self.pr_by_xq = defaultdict(list)
        for r in T["采购申请单"]:
            self.pr_by_xq[r["来源单据编号"]].append(r)
        self.pr = {r["单据编号"]: r for r in T["采购申请单"]}
        self.ct = {r["合同编号"]: r for r in T["采购合同"]}
        self.ct_by_pr = defaultdict(list)
        for r in T["采购合同"]:
            self.ct_by_pr[r["来源单据编号"]].append(r)
        self.dd_by_xq = defaultdict(list)
        for r in T["采购订单"]:
            s = r["来源单据编号"]
            pr = self.pr.get(s) if s.startswith("SQ") else (self.pr.get(self.ct[s]["来源单据编号"]) if s in self.ct else None)
            if pr and pr["来源单据编号"] in self.xq:
                self.dd_by_xq[pr["来源单据编号"]].append(r)
        self.rk_by_dd = defaultdict(list)
        for r in T["采购入库单"]:
            self.rk_by_dd[r["核心单据编号"]].append(r)
        self.ys_by_dd = defaultdict(list)
        for r in T["采购验收单"]:
            self.ys_by_dd[r["核心单据编号"]].append(r)
        self.ap_by_dd = defaultdict(list)
        for r in T["财务应付单"]:
            self.ap_by_dd[r["核心单据号"]].append(r)
        self.fpr_by_dd = defaultdict(list)
        for r in T["付款申请单"]:
            self.fpr_by_dd[r["核心单据号"]].append(r)
        self.fk_by_fpr = defaultdict(list)
        for r in T["付款单"]:
            if r["单据编号"].startswith("FK"):
                self.fk_by_fpr[r["源单编码"]].append(r)

    def reqs_of_class(self, c):
        return sorted(k for k, v in self.truth.items() if int(v["class_code"]) == c)

    def set_class(self, rn, c, key=None):
        t = self.truth[rn]
        t["class_code"] = str(c)
        t["class_name"] = CLASS_NAMES[c]
        t["key_date"] = key.isoformat() if key else ""

    # ---------- 动作 ----------
    def run(self):
        rnd, today = self.rnd, self.today
        iso = today.isoformat()
        self.index()

        # 1) 审批流转：暂存 -> 已提交；已提交 -> 已审核（落 ③）
        for rn in rnd.sample(self.reqs_of_class(1), min(2, len(self.reqs_of_class(1)))):
            self.xq[rn]["单据状态"] = "已提交"
            self.set_class(rn, 2)
            self.log["暂存->审批中"] += 1
        sub = [r for r in self.reqs_of_class(2) if self.xq[r]["单据状态"] == "已提交"]
        for rn in rnd.sample(sub, min(3, len(sub))):
            self.xq[rn]["单据状态"] = "已审核"
            self.xq[rn]["审核日期"] = iso
            self.set_class(rn, 3, date.fromisoformat(self.xq[rn]["申请日期"]))
            self.log["审批中->未到订单"] += 1

        # 2) ③ 提采购申请并下推订单 -> ⑤
        c3 = [r for r in self.reqs_of_class(3)]
        for rn in rnd.sample(c3, min(3, len(c3))):
            x = self.xq[rn]
            if x["关闭状态"] == "已关闭":
                continue
            prs = self.pr_by_xq.get(rn, [])
            cts = [c for p in prs for c in self.ct_by_pr.get(p["单据编号"], [])]
            if cts:
                src = cts[0]["合同编号"]
            elif prs:
                src = prs[0]["单据编号"]
            else:
                p = self.add("采购申请单", "SQ", 申请日期=iso, 审核日期=iso, 单据状态="已审核", 关闭状态="正常",
                             申请组织=x["需求组织"], 来源单据编号=rn, 采购员="采购员%02d" % rnd.randint(1, 12))
                src = p["单据编号"]
            amt = round(float(x["预估金额"]) * rnd.uniform(0.85, 1.1), 2)
            self.add("采购订单", "DD", 订单日期=iso, 审核日期=iso, 单据状态="已审核", 关闭状态="正常",
                     采购组织=x["需求组织"], 来源单据编号=src, 业务类型=x["业务类型"],
                     供应商="供应商A%03d" % rnd.randint(1, 120), 价税合计="%.2f" % amt)
            self.set_class(rn, 5, today)
            self.log["未到订单->订单执行中"] += 1

        self.index()
        # 3) ⑤ 当日收料入库/验收；部分已有收货的开应付 -> ⑦
        c5 = self.reqs_of_class(5)
        has_recv, no_recv = [], []
        for rn in c5:
            dds = [d for d in self.dd_by_xq[rn] if d["关闭状态"] != "已关闭"]
            if not dds:
                continue
            dd = dds[0]
            got = self.rk_by_dd[dd["单据编号"]] or self.ys_by_dd[dd["单据编号"]]
            (has_recv if got else no_recv).append((rn, dd))
        for rn, dd in rnd.sample(no_recv, min(4, len(no_recv))):
            comp = dd["采购组织"]
            if dd["业务类型"] in ("物料类", "资产类"):
                sl = self.add("收料通知单", "SL", 业务日期=iso, 单据状态="已审核", 采购组织=comp)
                self.add("采购入库单", "RK", 业务日期=iso, 单据状态="已审核", 采购组织=comp,
                         来源单据编号=sl["单据编号"], 核心单据编号=dd["单据编号"])
            else:
                self.add("采购验收单", "YS", 验收日期=iso, 单据状态="已审核", 采购组织=comp,
                         来源单据编号=dd["单据编号"], 核心单据编号=dd["单据编号"])
            self.log["⑤新增收货/验收"] += 1
        for rn, dd in rnd.sample(has_recv, min(3, len(has_recv))):
            src = (self.rk_by_dd[dd["单据编号"]] or self.ys_by_dd[dd["单据编号"]])[0]["单据编号"]
            amt = round(float(dd["价税合计"]) * 0.5, 2)
            self.add("财务应付单", "AP", 业务日期=iso, 单据状态="已审核", 结算组织=dd["采购组织"],
                     核心单据号=dd["单据编号"], 源单单据编号=src, 应付金额="%.2f" % amt)
            self.set_class(rn, 7, today)
            self.log["订单执行中->待申请付款"] += 1

        self.index()
        # 4) ⑦ 开付款申请 -> ⑧
        c7 = self.reqs_of_class(7)
        for rn in rnd.sample(c7, min(3, len(c7))):
            dds = self.dd_by_xq[rn]
            done = False
            for dd in dds:
                aps = self.ap_by_dd[dd["单据编号"]]
                if aps and not done:
                    ap = aps[0]
                    self.add("付款申请单", "FKSQ", 申请日期=iso, 单据状态="已审核", 申请组织=dd["采购组织"],
                             核心单据号=dd["单据编号"], 源单编码=ap["单据编号"], 申请金额=ap["应付金额"])
                    done = True
            if done:
                self.set_class(rn, 8)
                self.log["待申请付款->付款申请中"] += 1

        self.index()
        # 5) ⑧ 付款 -> ⑨（只选源单为应付的付款申请，避免变成预付款）
        c8 = self.reqs_of_class(8)
        picked = 0
        for rn in rnd.sample(c8, len(c8)):
            if picked >= 3:
                break
            for dd in self.dd_by_xq[rn]:
                fprs = [f for f in self.fpr_by_dd[dd["单据编号"]] if f["源单编码"] and not self.fk_by_fpr[f["单据编号"]]]
                if fprs:
                    f = fprs[0]
                    self.add("付款单", "FK", 业务日期=iso, 单据状态="已审核", 付款状态="已付款", 付款组织=dd["采购组织"],
                             业务类型="采购付款", 来源系统="金蝶", 源单编码=f["单据编号"], 核心单据号=dd["单据编号"],
                             应付单单号=f["源单编码"], 实付金额=f["申请金额"])
                    self.set_class(rn, 9)
                    self.truth[rn]["prepaid"] = "0"
                    self.log["付款申请中->已闭环"] += 1
                    picked += 1
                    break

        # 6) 当天新需求
        depts = ["研发部", "生产部", "质量部", "市场部", "信息化部", "综合管理部", "采购部", "财务部"]
        comps = ["华北公司", "华东公司", "西北公司"]
        bizs = ["物料类", "服务类", "费用类", "资产类"]
        for _ in range(rnd.randint(4, 8)):
            st = rnd.choices(["暂存", "已提交", "已审核"], [2, 2, 6])[0]
            row = self.add("需求申请单", "XQ", 申请日期=iso, 审核日期=iso if st == "已审核" else "", 单据状态=st,
                           关闭状态="正常", 需求组织=rnd.choice(comps), 需求部门=rnd.choice(depts),
                           申请人="申请人%03d" % rnd.randint(1, 80), 业务类型=rnd.choice(bizs),
                           预估金额="%.2f" % float(max(500, round(rnd.lognormvariate(9.8, 0.9), -2))))
            c = {"暂存": 1, "已提交": 2, "已审核": 3}[st]
            self.truth[row["单据编号"]] = {"req_no": row["单据编号"], "class_code": str(c), "class_name": CLASS_NAMES[c],
                                            "prepaid": "0", "key_date": iso if c == 3 else "",
                                            "r1_candidate": "0", "r2_candidate": "0"}
            self.log["新需求"] += 1

        # 7) 以 today 为截至日，重算 R1/R2 标志（用原始单据日期的独立简易逻辑）
        self.index()
        for rn, t in self.truth.items():
            c = int(t["class_code"])
            r1 = r2 = 0
            if c == 3:
                x = self.xq[rn]
                ds = [x["审核日期"]] if x["审核日期"] else []
                for p in self.pr_by_xq.get(rn, []):
                    ds.append(p["审核日期"])
                    ds += [ct["签订日期"] for ct in self.ct_by_pr.get(p["单据编号"], [])]
                if ds:
                    r1 = 1 if (today - date.fromisoformat(max(ds))).days >= 7 else 0
            if c in (5, 6):
                ds = []
                for dd in self.dd_by_xq.get(rn, []):
                    ds += [r["业务日期"] for r in self.rk_by_dd[dd["单据编号"]]]
                    ds += [r["验收日期"] for r in self.ys_by_dd[dd["单据编号"]]]
                if ds:
                    r2 = 1 if (today - date.fromisoformat(min(ds))).days >= 15 else 0
            t["r1_candidate"], t["r2_candidate"] = str(r1), str(r2)

        # 8) 落盘
        _save(self.out, self.T)
        rows = sorted(self.truth.values(), key=lambda r: r["req_no"])
        with open(self.out / "_ground_truth.csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["req_no", "class_code", "class_name", "prepaid", "key_date",
                                              "r1_candidate", "r2_candidate"])
            w.writeheader()
            w.writerows(rows)
        self.meta["as_of"] = iso
        (self.out / "_meta.json").write_text(json.dumps(self.meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return dict(self.log)


def simulate(out=Path("data") / "erp_mock"):
    return Sim(out).run()


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="把模拟 ERP 数据截至日推后一天并追加新单据")
    ap.add_argument("--out", default=str(Path("data") / "erp_mock"))
    a = ap.parse_args(argv)
    log = simulate(a.out)
    print("已推进一天：")
    for k, v in log.items():
        print("  %s: %d" % (k, v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
