"""到期提醒（D20）：每张单据按各自的到期时间提醒，私信给对应的责任人，不发部门群、不按固定星期推送。

规则（不经过大模型，规则能做好的事交给规则）：
  R1 待提单：已审批还没下单，从最近一次上游审核或签订算起
       满 7 天  → 私信采购员（没分配采购员的私信申请人）
       满 14 天 → 再私信一次
       满 30 天 → 告知需求部门负责人
  R2 入库未提应付：已入库或验收、没有应付，从入库或验收日算起
       满 15 天 → 私信采购员
       满 30 天 → 再私信一次
同一张单据的同一档只提醒一次；首次运行时，已超过多档的单据只发最高一档。
同一个人当天的多张单据合并成一条消息。

运行：每日同步完成后自动运行（assistant/datafeed.py）；也可手动：
  .venv\\Scripts\\python.exe reminders\\remind.py --dry-run   # 只打印，不发送、不记录
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import metrics, notify  # noqa: E402
from assistant.paths import OPS_DB  # noqa: E402

RULES = {
    "R1": {"名称": "待提单", "说明": "已审批还没下单", "档": [(7, "首次提醒", "责任人"), (14, "再次提醒", "责任人"),
                                                     (30, "上报", "部门负责人")]},
    "R2": {"名称": "入库未提应付", "说明": "已入库或验收、还没有应付单", "档": [(15, "首次提醒", "责任人"),
                                                                (30, "再次提醒", "责任人")]},
}
TOP = 8


def _con():
    con = sqlite3.connect(OPS_DB)
    con.execute("CREATE TABLE IF NOT EXISTS reminder_log (req_no TEXT, 规则 TEXT, 档 INTEGER, 发送时间 TEXT, 接收人 TEXT,"
                " PRIMARY KEY (req_no, 规则, 档))")
    return con


def _person(name: str) -> dict:
    return {"name": name, "open_id": "ou_demo_" + hashlib.md5(name.encode("utf-8")).hexdigest()[:8]}


def _owner(r) -> str:
    return r.buyer if isinstance(r.buyer, str) and r.buyer else r.applicant


def due_items() -> list[dict]:
    """找出今天到期、且这一档还没提醒过的单据。"""
    df, _, _ = metrics.load()
    cands = {"R1": metrics.reminder_r1(df, 7, None), "R2": metrics.reminder_r2(df, 15)}
    with _con() as con:
        sent = {(a, b): c for a, b, c in con.execute("SELECT req_no, 规则, MAX(档) FROM reminder_log GROUP BY req_no, 规则")}
    out = []
    for rule, g in cands.items():
        tiers = RULES[rule]["档"]
        for r in g.itertuples():
            days = int(r.days)
            reached = max(i for i, (d, _, _) in enumerate(tiers) if days >= d)
            if sent.get((r.req_no, rule), -1) >= reached:
                continue
            _, action, who = tiers[reached]
            to = f"{r.dept}负责人" if who == "部门负责人" else _owner(r)
            out.append({"req_no": r.req_no, "rule": rule, "tier": reached, "action": action, "to": to,
                        "dept": r.dept, "biz": r.biz_type, "days": days, "po": r.po_nos if isinstance(r.po_nos, str) else ""})
    return out


def build_messages(items: list[dict], as_of: str) -> dict[str, str]:
    by_to = defaultdict(list)
    for it in items:
        by_to[it["to"]].append(it)
    msgs = {}
    for to, its in by_to.items():
        head = (f"截至 {as_of}，本部门有 {len(its)} 张单据超期未处理，请督促跟进：" if to.endswith("负责人")
                else f"截至 {as_of}，有 {len(its)} 张单据需要你处理：")
        lines = [head]
        for rule in ("R1", "R2"):
            sub = sorted([i for i in its if i["rule"] == rule], key=lambda i: -i["days"])
            if not sub:
                continue
            lines.append(f"▶ {RULES[rule]['名称']} {len(sub)} 张（{RULES[rule]['说明']}）")
            for i in sub[:TOP]:
                extra = f"｜订单 {i['po']}" if rule == "R2" and i["po"] else ""
                lines.append(f"  · {i['req_no']}｜{i['dept']}｜{i['biz']}｜已 {i['days']} 天｜{i['action']}{extra}")
            if len(sub) > TOP:
                lines.append(f"  …另有 {len(sub) - TOP} 张，可以问数字化智能助手“列出{RULES[rule]['名称']}”")
        lines.append("已处理的请忽略；有疑问可以直接问数字化智能助手。")
        msgs[to] = "\n".join(lines)
    return msgs


def run(dry_run: bool = False) -> dict:
    as_of = metrics.data_status()["data_as_of"]
    items = due_items()
    msgs = build_messages(items, as_of)
    if dry_run:
        return {"due": len(items), "recipients": len(msgs), "messages": msgs}
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for to, text in msgs.items():
        notify.send_private(_person(to), "待办提醒", text, kind="到期提醒")
    with _con() as con:
        for it in items:  # 记录到达的档，以及低于它的档，避免重复提醒
            for t in range(it["tier"] + 1):
                con.execute("INSERT OR IGNORE INTO reminder_log VALUES (?,?,?,?,?)",
                            (it["req_no"], it["rule"], t, now, it["to"]))
    return {"due": len(items), "recipients": len(msgs)}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    res = run(a.dry_run)
    if a.dry_run:
        for to, text in list(res["messages"].items())[:3]:
            print(f"==== 私信 {to}\n{text}\n")
    print(f"到期单据 {res['due']} 张，涉及 {res['recipients']} 人。" + ("（仅预览，未发送）" if a.dry_run else "已私信。"))


if __name__ == "__main__":
    main()
