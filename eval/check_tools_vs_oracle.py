"""口径工具 vs 独立标准答案：不经过大模型，直接比对工具层的数字（M2 的上限）。"""
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.stdout.reconfigure(encoding="utf-8")
from assistant import metrics as m
K = json.loads((ROOT / "eval" / "answer_key.json").read_text(encoding="utf-8"))
F = lambda **kw: m.funnel(**kw)["rows"][-1]
S = lambda **kw: m.status(**kw)["rows"][-1]
A = lambda **kw: m.amounts(**kw)["rows"][-1]
got = {
 "D01": {"total": F(dept="研发部")["需求总数"], "to_order": F(dept="研发部")["到订单"]},
 "D02": {"order_rate_all": F(dept="研发部")["订单落实率_全口径%"], "order_rate_approved": F(dept="研发部")["订单落实率_已审核口径%"]},
 "D03": {"close_rate_all": F(company="华东公司")["闭环率_全口径%"], "close_rate_approved": F(company="华东公司")["闭环率_已审核口径%"]},
 "D04": {k: F(biz_type="服务类")[v] for k, v in (("total","需求总数"),("to_order","到订单"),("to_payable","到应付"),("closed","闭环"))},
 "D04_alt": {f"class{c}": S(biz_type="服务类")["当前状态"][n] for c, n in ((2,"审批中"),(3,"待下单"),(5,"待挂应付"),(7,"待申请付款"),(8,"待付款"))},
 "D05": {"to_order": F(date_from="2026-10-01", date_to="2026-10-31")["到订单"]},
 "D06": {"class3": S(dept="研发部")["当前状态"]["待下单"]},
 "D07": {"stalled": S()["停滞合计"], "stalled_by_stage": {k: v["停滞"] for k, v in S()["账龄"].items()}},
 "D08": {"stalled_count": m.list_items("停滞", dept="研发部")["total"]},
 "D09": {"r2_count": m.list_items("入库未应付")["total"]},
 "D10": {"class7": S()["当前状态"]["待申请付款"], "class7_ap_amount": A()["已到应付待申请付款_应付金额"]},
 "D11": {"terminated": S()["结果"]["已终止"]},
 "D12": {"class2": S()["当前状态"]["审批中"]},
 "D13": {"paid_amount": A()["实付金额"], "prepaid_amount": A()["其中预付款"]},
 "D14": {"est_amount_by_dept": {r["部门"]: r["需求预估金额"] for r in m.amounts(group_by="部门")["rows"] if r["部门"] != "合计"}},
 "D15": {"po_amount": A(biz_type="物料类")["订单金额"]},
 "D16": (lambda v: {"peak": max(v), "low": min(v)})([r["需求总数"] for r in m.funnel(group_by="月份")["rows"] if r["月份"] not in ("合计", m.data_status()["data_as_of"][:7])]),
 "D17": {"order_rate_all_by_company": {r["公司"]: r["订单落实率_全口径%"] for r in m.funnel(group_by="公司")["rows"] if r["公司"] != "合计"}},
 "D19": {"close_rate_all_by_biz": {r["业务类型"]: r["闭环率_全口径%"] for r in m.funnel(group_by="业务类型")["rows"] if r["业务类型"] != "合计"}},
 "D23": {"stalled_count": m.list_items("停滞", dept="研发部")["total"]},
 "D24": {"data_as_of": m.data_status()["data_as_of"]},
}
st = {r["部门"]: r["停滞合计"] for r in m.status(group_by="部门")["rows"] if r["部门"] != "合计"}
got["D18"] = {"top_stalled_dept": max(st, key=st.get), "top_stalled_count": max(st.values())}
def close(a, b):
    if isinstance(a, dict): return all(close(a[k], b.get(k)) for k in a)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)): return abs(a - b) < 0.011
    return a == b
ok = 0
for q, exp in K.items():
    g = got.get(q); good = g is not None and close(exp, g)
    ok += good
    if not good: print("DIFF", q, "标准", exp, "工具", g)
print(f"工具层与独立标准答案一致：{ok}/{len(K)}")
