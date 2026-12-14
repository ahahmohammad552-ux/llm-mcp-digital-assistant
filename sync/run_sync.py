"""数据同步：读 10 类单据 -> 建链 -> 九分类 -> 写 SQLite（data/warehouse.db）。

用法（项目根目录）：
    .venv\\Scripts\\python.exe -m sync.run_sync [--src data\\erp_mock] [--db data\\warehouse.db]

口径见 PRD 第 6 节：以"有没有下游单据"为准，不看关闭状态；
唯一例外是 ③/④（无订单时看需求关闭状态）和 ⑤/⑥（有订单、无应付时看订单是否全部关闭），这是 PRD 九分类表本身的定义。
缺失值约定：日期、单号列表缺失时存 NULL；金额缺失存 0；标志存 0/1。
"""
import argparse
import json
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .sources import MockCsvSource

CLASS_NAMES = {
    1: "暂存未提交", 2: "审批中", 3: "未到订单", 4: "已终止·需求关闭",
    5: "订单执行中·未到应付", 6: "已终止·订单关闭", 7: "已到应付·待申请付款",
    8: "付款申请中", 9: "已闭环·已付款",
}

REQ_FACT_DDL = """
CREATE TABLE req_fact (
  req_no TEXT PRIMARY KEY, company TEXT, dept TEXT, applicant TEXT, biz_type TEXT,
  apply_date TEXT, approve_date TEXT, req_status TEXT, req_closed INT, est_amount REAL,
  pr_nos TEXT, ct_nos TEXT, po_nos TEXT, po_date TEXT, po_all_closed INT, po_amount REAL,
  recv_flag INT, ins_flag INT, acc_flag INT, ins_acc_date TEXT,
  ap_nos TEXT, ap_date TEXT, ap_amount REAL,
  fpr_nos TEXT, fpr_date TEXT, fpr_amount REAL,
  pay_nos TEXT, paid_date TEXT, paid_amount REAL,
  prepaid INT, to_order INT, to_payable INT, closed_loop INT,
  class_code INT, class_name TEXT, key_date TEXT, stop_stage TEXT, buyer TEXT,
  last_upstream_stage TEXT, last_upstream_date TEXT, note TEXT
)"""
REQ_COLS = [
    "req_no", "company", "dept", "applicant", "biz_type", "apply_date", "approve_date", "req_status",
    "req_closed", "est_amount", "pr_nos", "ct_nos", "po_nos", "po_date", "po_all_closed", "po_amount",
    "recv_flag", "ins_flag", "acc_flag", "ins_acc_date", "ap_nos", "ap_date", "ap_amount",
    "fpr_nos", "fpr_date", "fpr_amount", "pay_nos", "paid_date", "paid_amount",
    "prepaid", "to_order", "to_payable", "closed_loop", "class_code", "class_name", "key_date",
    "stop_stage", "buyer", "last_upstream_stage", "last_upstream_date", "note",
]
UNLINKED_DDL = """
CREATE TABLE orders_unlinked (
  po_no TEXT PRIMARY KEY, company TEXT, order_date TEXT, biz_type TEXT, status TEXT, closed INT,
  supplier TEXT, amount REAL, source_category TEXT, source_no TEXT
)"""
META_DDL = "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)"


def _records(df):
    return df.to_dict("records")


def _num(s):
    try:
        return float(s) if s not in ("", None) else 0.0
    except ValueError:
        return 0.0


def _nz(s):
    """空串 -> None"""
    return s if s not in ("", None) else None


def _join(items):
    """items: [(date, no)] -> 按日期、单号排序后用分号连接；空则 None。"""
    if not items:
        return None
    return ";".join(no for _, no in sorted(items))


def _earliest(dates):
    ds = [d for d in dates if d]
    return min(ds) if ds else None


def build_facts(tables):
    """返回 (req_fact 行列表, orders_unlinked 行列表)。"""
    xq = _records(tables["需求申请单"])
    pr_rows = _records(tables["采购申请单"])
    ct_rows = _records(tables["采购合同"])
    dd_rows = _records(tables["采购订单"])
    sl_set = {r["单据编号"] for r in _records(tables["收料通知单"])}
    rk_rows = _records(tables["采购入库单"])
    ys_rows = _records(tables["采购验收单"])
    ap_rows = _records(tables["财务应付单"])
    fpr_rows = _records(tables["付款申请单"])
    pay_all = tables["付款单"]
    pay_rows = _records(pay_all[pay_all["单据编号"].str.startswith("FK")])  # 排除 ER 出纳单

    xq_set = {r["单据编号"] for r in xq}
    pr_by_no = {r["单据编号"]: r for r in pr_rows}
    ct_by_no = {r["合同编号"]: r for r in ct_rows}

    prs_by_req = defaultdict(list)
    for r in pr_rows:
        prs_by_req[r["来源单据编号"]].append(r)
    cts_by_req = defaultdict(list)       # 合同 -> 采购申请 -> 需求
    for r in ct_rows:
        pr = pr_by_no.get(r["来源单据编号"])
        if pr and pr["来源单据编号"] in xq_set:
            cts_by_req[pr["来源单据编号"]].append(r)

    # 订单 -> 需求
    dd_by_req = defaultdict(list)
    unlinked = []
    for r in dd_rows:
        src = r["来源单据编号"]
        req = None
        if src.startswith("SQ"):
            pr = pr_by_no.get(src)
            req = pr["来源单据编号"] if pr else None
        elif src.startswith("HT"):
            ct = ct_by_no.get(src)
            pr = pr_by_no.get(ct["来源单据编号"]) if ct else None
            req = pr["来源单据编号"] if pr else None
        if req in xq_set:
            dd_by_req[req].append(r)
        else:
            if src.startswith("HIS-"):
                cat = "历史迁移"
            elif src.startswith("HT"):
                cat = "独立合同链"
            else:
                cat = "手工无来源"
            unlinked.append({
                "po_no": r["单据编号"], "company": r["采购组织"], "order_date": r["订单日期"],
                "biz_type": r["业务类型"], "status": r["单据状态"], "closed": 1 if r["关闭状态"] == "已关闭" else 0,
                "supplier": r["供应商"], "amount": _num(r["价税合计"]), "source_category": cat,
                "source_no": _nz(src),
            })

    def by_key(rows, key):
        d = defaultdict(list)
        for r in rows:
            d[r[key]].append(r)
        return d

    rk_by_dd = by_key(rk_rows, "核心单据编号")
    ys_by_dd = by_key(ys_rows, "核心单据编号")
    ap_by_dd = by_key(ap_rows, "核心单据号")
    fpr_by_dd = by_key(fpr_rows, "核心单据号")
    pay_by_dd = by_key(pay_rows, "核心单据号")

    facts = []
    for x in xq:
        rn = x["单据编号"]
        prs = prs_by_req.get(rn, [])
        cts = cts_by_req.get(rn, [])
        dds = dd_by_req.get(rn, [])
        dd_nos = [d["单据编号"] for d in dds]
        rks = [r for n in dd_nos for r in rk_by_dd.get(n, [])]
        yss = [r for n in dd_nos for r in ys_by_dd.get(n, [])]
        aps = [r for n in dd_nos for r in ap_by_dd.get(n, [])]
        fprs = [r for n in dd_nos for r in fpr_by_dd.get(n, [])]
        pays = [r for n in dd_nos for r in pay_by_dd.get(n, [])]
        paid = [p for p in pays if p["付款状态"] == "已付款"]

        status = x["单据状态"]
        req_closed = 1 if x["关闭状态"] == "已关闭" else 0
        po_all_closed = 1 if dds and all(d["关闭状态"] == "已关闭" for d in dds) else 0

        # ---- 九分类 ----
        if status == "暂存":
            cls = 1
        elif status == "已提交":
            cls = 2
        elif paid:
            cls = 9
        elif fprs:
            cls = 8
        elif aps:
            cls = 7
        elif dds:
            cls = 6 if po_all_closed else 5
        elif req_closed:
            cls = 4
        else:
            cls = 3

        ins_dates = [r["业务日期"] for r in rks] + [r["验收日期"] for r in yss]
        recv_flag = 1 if any(r["来源单据编号"] in sl_set for r in rks) else 0
        key_date = None
        if cls == 3:
            key_date = x["申请日期"]
        elif cls == 5:
            key_date = _earliest(d["订单日期"] for d in dds)
        elif cls == 7:
            key_date = _earliest(r["业务日期"] for r in aps)

        stop_stage = None
        if cls == 4:
            stop_stage = "合同" if cts else ("采购申请" if prs else "需求")

        last_stage = last_date = None
        if cls == 3:
            cands = []
            if x["审核日期"]:
                cands.append((x["审核日期"], 0, "需求"))
            if prs:
                cands.append((max(p["审核日期"] for p in prs), 1, "采购申请"))
            if cts:
                cands.append((max(c["签订日期"] for c in cts), 2, "合同"))
            if cands:
                last_date, _, last_stage = max(cands)

        prepaid = 1 if (paid and not aps) else 0
        buyer = None
        if prs:
            buyer = sorted(prs, key=lambda p: (p["申请日期"], p["单据编号"]))[0]["采购员"]

        notes = []
        if cls == 4:
            notes.append("人为终止，停在" + stop_stage)
        if req_closed and cls >= 5:
            notes.append("需求显示已关闭但存在下游单据")
        if po_all_closed and cls >= 7:
            notes.append("订单显示已关闭但存在应付或付款")
        if cls == 6 and ins_dates:
            notes.append("订单已关闭但已入库或验收且无应付，待人工核对")
        if prepaid:
            notes.append("预付款，无应付单")

        facts.append({
            "req_no": rn, "company": x["需求组织"], "dept": x["需求部门"], "applicant": x["申请人"],
            "biz_type": x["业务类型"], "apply_date": x["申请日期"], "approve_date": _nz(x["审核日期"]),
            "req_status": status, "req_closed": req_closed, "est_amount": _num(x["预估金额"]),
            "pr_nos": _join([(p["申请日期"], p["单据编号"]) for p in prs]),
            "ct_nos": _join([(c["签订日期"], c["合同编号"]) for c in cts]),
            "po_nos": _join([(d["订单日期"], d["单据编号"]) for d in dds]),
            "po_date": _earliest(d["订单日期"] for d in dds),
            "po_all_closed": po_all_closed,
            "po_amount": round(sum(_num(d["价税合计"]) for d in dds), 2),
            "recv_flag": recv_flag, "ins_flag": 1 if rks else 0, "acc_flag": 1 if yss else 0,
            "ins_acc_date": _earliest(ins_dates),
            "ap_nos": _join([(r["业务日期"], r["单据编号"]) for r in aps]),
            "ap_date": _earliest(r["业务日期"] for r in aps),
            "ap_amount": round(sum(_num(r["应付金额"]) for r in aps), 2),
            "fpr_nos": _join([(r["申请日期"], r["单据编号"]) for r in fprs]),
            "fpr_date": _earliest(r["申请日期"] for r in fprs),
            "fpr_amount": round(sum(_num(r["申请金额"]) for r in fprs), 2),
            "pay_nos": _join([(r["业务日期"], r["单据编号"]) for r in paid]),   # 只列已付款的付款单
            "paid_date": _earliest(r["业务日期"] for r in paid),
            "paid_amount": round(sum(_num(r["实付金额"]) for r in paid), 2),
            "prepaid": prepaid, "to_order": 1 if dds else 0, "to_payable": 1 if aps else 0,
            "closed_loop": 1 if paid else 0, "class_code": cls, "class_name": CLASS_NAMES[cls],
            "key_date": key_date, "stop_stage": stop_stage, "buyer": buyer,
            "last_upstream_stage": last_stage, "last_upstream_date": last_date,
            "note": "；".join(notes) if notes else None,
        })
    return facts, unlinked, len(pay_rows)


def write_db(db_path, facts, unlinked, meta):
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    con = sqlite3.connect(db_path)
    try:
        con.execute(REQ_FACT_DDL)
        con.execute(UNLINKED_DDL)
        con.execute(META_DDL)
        con.executemany("INSERT INTO req_fact (%s) VALUES (%s)" % (",".join(REQ_COLS), ",".join("?" * len(REQ_COLS))),
                        [tuple(f[c] for c in REQ_COLS) for f in facts])
        ucols = ["po_no", "company", "order_date", "biz_type", "status", "closed", "supplier", "amount",
                 "source_category", "source_no"]
        con.executemany("INSERT INTO orders_unlinked (%s) VALUES (%s)" % (",".join(ucols), ",".join("?" * len(ucols))),
                        [tuple(u[c] for c in ucols) for u in unlinked])
        con.executemany("INSERT INTO meta VALUES (?,?)", list(meta.items()))
        con.commit()
    finally:
        con.close()


def run_sync(source=None, db_path="data/warehouse.db", ground_truth_path=None, verbose=True):
    """同步并校验。返回 dict：counts、seconds、errors（空=校验通过）、db_path、data_as_of。"""
    from .validate import validate

    if source is None:
        source = MockCsvSource(Path("data") / "erp_mock")
    t0 = time.time()
    tables = source.load()
    info = source.describe()
    facts, unlinked, n_fk = build_facts(tables)
    doc_counts = {k: int(len(v)) for k, v in tables.items()}
    doc_counts["付款单_仅FK"] = n_fk
    seconds = round(time.time() - t0, 2)
    meta = {
        "data_as_of": info["data_as_of"],
        "last_sync_at": datetime.now().isoformat(timespec="seconds"),
        "source": info["source"],
        "sync_seconds": str(seconds),
        "doc_counts": json.dumps(doc_counts, ensure_ascii=False),
        "requirement_total": str(len(facts)),
    }
    write_db(db_path, facts, unlinked, meta)
    seconds = round(time.time() - t0, 2)
    con = sqlite3.connect(db_path)
    con.execute("UPDATE meta SET value=? WHERE key='sync_seconds'", (str(seconds),))
    con.commit()
    con.close()

    if ground_truth_path is None and isinstance(source, MockCsvSource):
        gt = source.folder / "_ground_truth.csv"
        ground_truth_path = gt if gt.exists() else None
    errors = validate(db_path, ground_truth_path)

    counts = defaultdict(int)
    for f in facts:
        counts[f["class_code"]] += 1
    result = {"counts": dict(sorted(counts.items())), "seconds": seconds, "errors": errors,
              "db_path": str(db_path), "data_as_of": info["data_as_of"], "requirement_total": len(facts),
              "orders_unlinked": len(unlinked)}
    if verbose:
        print("数据截至 %s，需求 %d 条，非需求订单 %d 张，耗时 %.2f 秒" % (
            info["data_as_of"], len(facts), len(unlinked), seconds))
        for k in range(1, 10):
            print("  %d %-14s %5d %5.1f%%" % (k, CLASS_NAMES[k], counts[k], 100 * counts[k] / max(len(facts), 1)))
        if errors:
            print("校验失败（%d 项）：" % len(errors))
            for e in errors[:50]:
                print("  -", e)
        else:
            print("校验通过：0 差异")
    return result


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="同步 ERP 单据到 warehouse.db")
    ap.add_argument("--src", default=str(Path("data") / "erp_mock"))
    ap.add_argument("--db", default=str(Path("data") / "warehouse.db"))
    a = ap.parse_args(argv)
    res = run_sync(MockCsvSource(a.src), a.db)
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
