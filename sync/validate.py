"""同步后校验：返回错误信息列表，空列表 = 通过。CLI 失败时 exit 1。

    .venv\\Scripts\\python.exe -m sync.validate [--db data\\warehouse.db] [--truth data\\erp_mock\\_ground_truth.csv]
"""
import argparse
import csv
import sqlite3
import sys
from datetime import date
from pathlib import Path


def validate(db_path, ground_truth_path=None):
    errors = []
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
        total = con.execute("SELECT COUNT(*) FROM req_fact").fetchone()[0]
        by_cls = {r[0]: r[1] for r in con.execute("SELECT class_code, COUNT(*) FROM req_fact GROUP BY class_code")}

        if sum(by_cls.values()) != total:
            errors.append("九分类合计 %d != 需求总数 %d" % (sum(by_cls.values()), total))
        if set(by_cls) - set(range(1, 10)):
            errors.append("出现 1-9 之外的分类码：%s" % sorted(set(by_cls) - set(range(1, 10))))
        if str(total) != meta.get("requirement_total"):
            errors.append("meta.requirement_total=%s 与实际 %d 不一致" % (meta.get("requirement_total"), total))
        to_order = con.execute("SELECT COUNT(*) FROM req_fact WHERE to_order=1").fetchone()[0]
        s59 = sum(by_cls.get(k, 0) for k in (5, 6, 7, 8, 9))
        if to_order != s59:
            errors.append("到订单数 %d != ⑤+⑥+⑦+⑧+⑨ = %d" % (to_order, s59))
        n = con.execute("SELECT COUNT(*) FROM req_fact WHERE to_order=1 AND (po_nos IS NULL OR po_nos='')").fetchone()[0]
        if n:
            errors.append("%d 条 to_order=1 却无 po_nos" % n)
        n = con.execute("SELECT COUNT(*) FROM req_fact WHERE closed_loop=1 AND (pay_nos IS NULL OR pay_nos='')").fetchone()[0]
        if n:
            errors.append("%d 条 closed_loop=1 却无 pay_nos" % n)
        n = con.execute("SELECT COUNT(*) FROM req_fact WHERE to_payable=1 AND (ap_nos IS NULL OR ap_nos='')").fetchone()[0]
        if n:
            errors.append("%d 条 to_payable=1 却无 ap_nos" % n)

        if ground_truth_path is not None:
            facts = {r["req_no"]: r for r in con.execute("SELECT * FROM req_fact")}
            with open(ground_truth_path, encoding="utf-8-sig", newline="") as f:
                truth = list(csv.DictReader(f))
            as_of = date.fromisoformat(meta["data_as_of"])
            tnos = {t["req_no"] for t in truth}
            if tnos != set(facts):
                errors.append("标准答案与同步结果的需求集合不一致：仅标准答案有 %d 条，仅同步有 %d 条" % (
                    len(tnos - set(facts)), len(set(facts) - tnos)))
            diff_cls = diff_pre = diff_key = diff_r1 = diff_r2 = 0
            examples = []
            for t in truth:
                f = facts.get(t["req_no"])
                if f is None:
                    continue
                if f["class_code"] != int(t["class_code"]):
                    diff_cls += 1
                    if len(examples) < 5:
                        examples.append("%s 同步=%s 标准=%s" % (t["req_no"], f["class_code"], t["class_code"]))
                if f["prepaid"] != int(t["prepaid"]):
                    diff_pre += 1
                    if len(examples) < 5:
                        examples.append("%s 预付款 同步=%s 标准=%s" % (t["req_no"], f["prepaid"], t["prepaid"]))
                if (f["key_date"] or "") != t["key_date"]:
                    diff_key += 1
                # R1/R2 由同步结果推算后与标准答案比对（提醒口径一致性）
                r1 = 0
                if f["class_code"] == 3 and f["last_upstream_date"]:
                    r1 = 1 if (as_of - date.fromisoformat(f["last_upstream_date"])).days >= 7 else 0
                r2 = 0
                if f["class_code"] in (5, 6) and f["ins_acc_date"]:
                    r2 = 1 if (as_of - date.fromisoformat(f["ins_acc_date"])).days >= 15 else 0
                if r1 != int(t["r1_candidate"]):
                    diff_r1 += 1
                if r2 != int(t["r2_candidate"]):
                    diff_r2 += 1
            if diff_cls:
                errors.append("class_code 与标准答案有 %d 条差异，例：%s" % (diff_cls, "；".join(examples)))
            if diff_pre:
                errors.append("prepaid 与标准答案有 %d 条差异" % diff_pre)
            if diff_key:
                errors.append("key_date 与标准答案有 %d 条差异" % diff_key)
            if diff_r1:
                errors.append("R1 候选与标准答案有 %d 条差异" % diff_r1)
            if diff_r2:
                errors.append("R2 候选与标准答案有 %d 条差异" % diff_r2)
    finally:
        con.close()
    return errors


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(Path("data") / "warehouse.db"))
    ap.add_argument("--truth", default=str(Path("data") / "erp_mock" / "_ground_truth.csv"))
    a = ap.parse_args(argv)
    truth = a.truth if Path(a.truth).exists() else None
    errs = validate(a.db, truth)
    if errs:
        print("校验失败：")
        for e in errs:
            print("  -", e)
        return 1
    print("校验通过：0 差异")
    return 0


if __name__ == "__main__":
    sys.exit(main())
