"""工单（需求登记、转人工）、反馈、通知的存取。存 data/ops.db。

工单字段照部门现有的《信息化需求收集表》：提出部门、提交人、需求描述、分类、
期望优先级、跟进人、完成情况、填写时间；另加来源和原始问题。
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import sqlite3

from . import notify
from .auth import current_user, can_publish
from .paths import OPS_DB, CONFIG, FEEDBACK_CANDIDATES

TICKET_KINDS = ("需求", "问题", "转人工")
CATEGORIES = ("流程", "系统", "权限", "硬件网络", "数据", "需求建议", "其他")
CATEGORY_ALIASES = {"系统操作": "系统", "故障": "系统", "报错": "系统", "硬件": "硬件网络", "网络": "硬件网络",
                    "电脑": "硬件网络", "审批流": "流程", "需求": "需求建议", "建议": "需求建议"}
LEVELS = ("普通", "加急", "重大")
# 每类工单最好写清的信息（D29）：草稿里提示申请人，补不补由申请人定，不补也能直接提交（D31：不消磨使用热情）
REQUIRED_INFO = {
    "系统": ["哪个系统，哪张单据或哪个菜单", "做到哪一步", "报错原文（截图可在私聊老师时附上）"],
    "权限": ["哪个系统，要什么权限（哪个菜单或单据）", "用来做什么"],
    "数据": ["哪个数字，在哪里看到的", "哪里不对，或者认为应该是多少"],
    "硬件网络": ["哪台设备，在哪里", "什么现象，比如报错、脱机"],
    "流程": ["哪个流程或单据", "想改什么，或遇到什么问题", "原因"],
    "需求建议": ["想要什么", "用在什么场景、解决什么问题", "多频繁，或影响多少人"],
    "其他": ["事情经过", "希望怎么处理"],
}
PRIORITIES = ("高", "中", "低")


def _con():
    con = sqlite3.connect(OPS_DB)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS tickets (id TEXT PRIMARY KEY, 填写时间 TEXT, 类型 TEXT, 提交人 TEXT,
      提出部门 TEXT, 需求描述 TEXT, 分类 TEXT, 期望优先级 TEXT, 跟进人 TEXT, 完成情况 TEXT,
      来源 TEXT, 原始问题 TEXT);
    CREATE TABLE IF NOT EXISTS ticket_log (ticket_id TEXT, 时间 TEXT, 动作 TEXT, 原跟进人 TEXT,
      新跟进人 TEXT, 操作人 TEXT, 说明 TEXT);
    CREATE TABLE IF NOT EXISTS feedback (id TEXT PRIMARY KEY, 时间 TEXT, 提交人 TEXT, 部门 TEXT,
      评价 TEXT, 问题 TEXT, 回答摘要 TEXT, 意见 TEXT);
    CREATE TABLE IF NOT EXISTS notices (id TEXT PRIMARY KEY, 时间 TEXT, 发布人 TEXT, 标题 TEXT,
      内容 TEXT, 渠道 TEXT, 结果 TEXT);
    CREATE TABLE IF NOT EXISTS ticket_drafts (id TEXT PRIMARY KEY, 时间 TEXT, 提交人 TEXT, 草稿 TEXT,
      状态 TEXT, ticket_id TEXT);
    """)
    cols = [r[1] for r in con.execute("PRAGMA table_info(tickets)")]
    if "级别" not in cols:
        con.execute("ALTER TABLE tickets ADD COLUMN 级别 TEXT DEFAULT '普通'")
    return con


def _next_id(con, table: str, prefix: str) -> str:
    day = dt.date.today().strftime("%Y%m%d")
    n = con.execute(f"SELECT COUNT(*) FROM {table} WHERE id LIKE ?", (f"{prefix}-{day}-%",)).fetchone()[0]
    return f"{prefix}-{day}-{n + 1:03d}"


# ---------------------------------------------------------------- 分派表
def roster() -> list[dict]:
    return json.loads((CONFIG / "roster.json").read_text(encoding="utf-8"))["people"]


def norm_category(c: str | None) -> str:
    c = (c or "").strip()
    c = CATEGORY_ALIASES.get(c, c)
    return c if c in CATEGORIES else "其他"


def owner_for(category: str) -> dict:
    people = roster()
    for p in people:
        if category in p["负责"]:
            return p
    return next(p for p in people if "其他" in p["负责"])


def person(name: str) -> dict | None:
    name = (name or "").strip()
    for p in roster():
        if name and (p["name"] == name or p["name"].rstrip("老师") == name.rstrip("老师")):
            return p
    return None


def _applicant(name: str) -> dict:
    """申请人作为私信对象。演示名单里同事没有 open_id，私信写入 outbox；接飞书后用账号的 open_id。"""
    return {"name": name, "open_id": ""}


TEACHER_HINT = "分错了：在助手里说“把 {tid} 转给某老师”；处理完：说“{tid} 已完成，结果是……”，申请人会收到通知。"


def _label(p: dict) -> str:
    return f"{p['name']}（{p['岗位']}）"


def _link(p: dict) -> str:
    return notify.chat_link(p.get("open_id", ""))


# ---------------------------------------------------------------- 工单
def _owners(category: str, level: str, named: dict | None = None) -> tuple[dict, dict, dict]:
    owner = named or owner_for(category)
    lead = owner_for("重大")
    return owner, lead, (lead if level == "重大" else owner)


def _cell(s: str) -> str:
    """表格单元格里不能有竖线和换行。"""
    return " ".join((s or "").replace("|", "｜").split())


def _draft_card(kind: str, category: str, level: str, follow: str, description: str) -> str:
    """工单草稿卡片（D37）：两列表格，回答里原样贴出；确认框只问一句“按这份草稿提交吗？”。"""
    lv = level if level == "普通" else f"**{level}**"
    return ("| **工单草稿** | 还没提交 |\n"
            "|---|---|\n"
            f"| 类型 | {kind} · {category} · {lv} |\n"
            f"| 跟进 | {_cell(follow)} |\n"
            f"| 内容 | {_cell(description)} |")


def create_ticket(kind: str, description: str, category: str = "其他", priority: str = "中",
                  original_question: str = "", level: str = "普通", urgent: bool = False,
                  confirm: bool = False, draft_id: str = "", assignee: str = "") -> dict:
    """登记工单，分两步（D29）：
    1. 不带 confirm：生成工单草稿，存档并返回草稿编号，不提交、不通知任何人；
    2. 申请人看过草稿、点了确认后，带 confirm=True 和 draft_id 提交。提交的就是申请人确认过的那份草稿，
       中途要改内容，就重新生成草稿。
    分派：按类型分给具体老师（D16）；申请人点名某位老师时，用 assignee 指定（D31）。
    普通私信该老师，加急优先级为高，重大私信部门负责人并抄送该类老师（D12、D18）。"""
    user = current_user()
    if confirm:
        return _submit_draft(draft_id, user)
    if kind not in TICKET_KINDS:
        return {"ok": False, "error": f"kind 只能是：{'、'.join(TICKET_KINDS)}"}
    if not description.strip():
        return {"ok": False, "error": "description 不能为空，请先向用户问清楚要登记的内容。"}
    category = norm_category(category)
    if kind == "需求" and category != "流程":  # 需求统一进需求池，由负责需求收集的老师跟进（第 5 轮试问发现被分到“系统”）
        category = "需求建议"
    level = level if level in LEVELS else "普通"
    if urgent and level == "普通":
        level = "加急"
    priority = "高" if level != "普通" else (priority if priority in PRIORITIES else "中")
    named = None
    if (assignee or "").strip():
        named = person(assignee)
        if named is None:
            names = "、".join(p["name"] for p in roster())
            return {"ok": False, "error": f"没有这位老师：“{assignee}”。可选：{names}。不指定就按问题类型自动分派。"}
    owner, lead, main = _owners(category, level, named)
    draft = {"类型": kind, "分类": category, "级别": level, "期望优先级": priority,
             "内容": description.strip(), "原始问题": original_question, "指定老师": named["name"] if named else ""}
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _con() as con:
        did = _next_id(con, "ticket_drafts", "DR")
        con.execute("INSERT INTO ticket_drafts VALUES (?,?,?,?,?,?)",
                    (did, now, user["name"], json.dumps(draft, ensure_ascii=False), "待确认", ""))
        same = con.execute("SELECT id, 需求描述, 跟进人 FROM tickets WHERE 提交人=? AND 分类=? AND 完成情况='待处理'"
                           " ORDER BY 填写时间 DESC LIMIT 3", (user["name"], category)).fetchall()
    follow = _label(main)
    if level == "重大" and owner is not lead:
        follow = f"{_label(lead)}，并抄送{_label(owner)}"
    preview = _draft_card(kind, category, level, follow, description)
    if level in ("加急", "重大"):  # 着急或重大：联系老师那句放在卡片最前面，原样贴出就是第一句（D30、D37）
        lead = "着急的话" if level == "加急" else "影响面大"
        preview = (f"{lead}，建议现在直接私聊{main['name']}："
                   f"[飞书联系{main['name']}]({_link(main)})，草稿先留个记录。\n\n" + preview)
    res = {"ok": True, "need_confirm": True, "draft_id": did, "preview": preview,
           "可以补充的信息": REQUIRED_INFO.get(category, REQUIRED_INFO["其他"]),
           "跟进老师飞书私聊链接": _link(main),
           "note": ("这是草稿，还没提交，也没有通知任何人。把 preview 这张表格原样贴在回答里，不要改成一行或拆开；"
                    "表格每行单独一行，不要把换行写成字面上的 \\n。对照“可以补充的信息”，"
                    "只提申请人还没说、又最要紧的一两项，并说明不补也可以直接提交；信息已经够了就不提。"
                    "申请人觉得跟进老师不对，可以按问题类型或点名老师重新生成草稿。"
                    "申请人补充了信息，就用新内容重新生成草稿；明确确认后，再用 confirm=true 和 draft_id 提交。"
                    "不要替申请人确认，确认前不要说“已登记”。")}
    if level in ("加急", "重大"):
        res["note"] += (f" {level}：preview 第一行已经是建议直接私聊{main['name']}的那句和链接，"
                        "把整个 preview 放在回答最前面原样贴出，前面不要再加别的话，也不要另写一遍链接；对方确认后再提交（D30）。")
    if named:
        default = owner_for(category)
        if default["name"] != named["name"]:
            res["按问题类型的负责老师"] = _label(default)
            res["note"] += (f" 申请人点名的{named['name']}不负责“{category}”类问题，按类型应由{_label(default)}负责："
                            f"说出{default['name']}的全称，问对方按点名提交还是改派，不要只说“管这类的老师”。")
    if same:
        res["申请人已有的同类待处理工单"] = [{"工单号": t, "内容": d, "跟进人": o} for t, d, o in same]
        res["note"] += (" 申请人已有同类待处理工单，先问是不是同一件事；是的话不重复登记，告诉对方原工单号和跟进老师，"
                        "有新情况就用 add_ticket_note 补充到原工单。")
    return res


def _submit_draft(draft_id: str, user: dict) -> dict:
    if not (draft_id or "").strip():
        return {"ok": False, "error": "提交工单要带 draft_id。请先不带 confirm 调用，生成草稿给申请人确认，确认后再提交。"}
    with _con() as con:
        row = con.execute("SELECT 提交人, 草稿, 状态, ticket_id FROM ticket_drafts WHERE id=?", (draft_id,)).fetchone()
    if not row:
        return {"ok": False, "error": f"没有草稿 {draft_id}，请重新生成草稿。"}
    submitter, raw, status, tid_done = row
    if submitter != user["name"]:
        return {"ok": False, "error": "只有申请人本人能确认提交自己的工单草稿。"}
    if status == "已提交":
        return {"ok": False, "error": f"这份草稿已经提交过了，工单号 {tid_done}，不要重复提交。"}
    d = json.loads(raw)
    kind, category, level, priority = d["类型"], d["分类"], d["级别"], d["期望优先级"]
    description, original_question = d["内容"], d["原始问题"]
    owner, lead, main = _owners(category, level, person(d.get("指定老师", "")) if d.get("指定老师") else None)
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _con() as con:
        tid = _next_id(con, "tickets", "TK")
        con.execute("INSERT INTO tickets (id, 填写时间, 类型, 提交人, 提出部门, 需求描述, 分类, 期望优先级, 跟进人,"
                    " 完成情况, 来源, 原始问题, 级别) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, now, kind, user["name"], user["dept"], description, category, priority,
                     main["name"], "待处理", "智能助手", original_question, level))
        con.execute("INSERT INTO ticket_log VALUES (?,?,?,?,?,?,?)",
                    (tid, now, "创建", "", main["name"], user["name"], f"{level}｜{category}｜草稿{draft_id}经申请人确认"))
        con.execute("UPDATE ticket_drafts SET 状态='已提交', ticket_id=? WHERE id=?", (tid, draft_id))
    body = f"{user['name']}（{user['dept']}）｜{category}｜优先级{priority}\n{description}"
    tag = {"普通": "新工单", "加急": "加急工单", "重大": "重大工单"}[level]
    notify.send_private(main, f"{tag} {tid}", body + ("\n请尽快处理" if level != "普通" else "")
                        + "\n" + TEACHER_HINT.format(tid=tid), kind=tag)
    if level == "重大" and owner is not lead:
        notify.send_private(owner, f"{tag} {tid}（抄送）", body, kind=tag)
    res = {"ok": True, "ticket_id": tid, "级别": level, "类型": kind, "分类": category,
           "期望优先级": priority, "跟进人": _label(main), "完成情况": "待处理",
           "通知方式": f"已飞书私信{main['name']}" + (f"，并抄送{owner['name']}" if level == "重大" and owner is not lead else ""),
           "飞书私聊链接": _link(main)}
    if level == "普通":
        res["note"] = (f"告诉用户：工单号，已交给{_label(main)}并私信通知，老师会按工单跟进；"
                       "给出飞书私聊链接，有补充或情况变急可以直接私聊。称呼老师用全称，不用他或她。")
    else:
        res["note"] = (f"告诉用户：工单号；已单独私信通知{main['name']}；急的话点飞书私聊链接直接联系，报上工单号。"
                       "用 Markdown 链接给出，例如 [飞书联系" + main["name"] + "](链接)。称呼老师用全称，不用他或她。")
    return res


def transfer_ticket(ticket_id: str, to: str, reason: str = "") -> dict:
    """转交或重新匹配：to 可以是老师姓名（如“赵老师”）或问题类型（如“硬件网络”）。
    部门同事和负责人可转交任何工单；业务同事只能为自己提交的工单重新匹配。"""
    user = current_user()
    target = person(to)
    new_cat = None
    if target is None:
        c = norm_category(to)
        if c == "其他" and (to or "").strip() not in ("其他",):
            names = "、".join(p["name"] for p in roster())
            return {"ok": False, "error": f"不知道转给谁：“{to}”。可填老师姓名（{names}）或问题类型（{'、'.join(CATEGORIES)}）。"}
        new_cat, target = c, owner_for(c)
    with _con() as con:
        row = con.execute("SELECT 提交人, 跟进人, 分类, 完成情况, 需求描述, 提出部门 FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row:
            return {"ok": False, "error": f"没有工单 {ticket_id}"}
        submitter, old_owner, cat, status, desc, dept = row
        if status != "待处理":
            return {"ok": False, "error": f"工单 {ticket_id} 已经是“{status}”，不能再转交。"}
        if user.get("role") == "业务同事" and submitter != user["name"]:
            return {"ok": False, "error": "无权限：业务同事只能为自己提交的工单重新匹配。"}
        if old_owner == target["name"]:
            return {"ok": False, "error": f"工单已经在{_label(target)}手上。"}
        cat = new_cat or (target["负责"][0] if target["负责"][0] in CATEGORIES else cat)
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con.execute("UPDATE tickets SET 跟进人=?, 分类=? WHERE id=?", (target["name"], cat, ticket_id))
        con.execute("INSERT INTO ticket_log VALUES (?,?,?,?,?,?,?)",
                    (ticket_id, now, "转交", old_owner, target["name"], user["name"], reason))
    notify.send_private(target, f"工单转交 {ticket_id}",
                        f"{user['name']} 把工单转给你\n申请人：{submitter}（{dept}）\n内容：{desc}\n"
                        f"原跟进人：{old_owner}｜原因：{reason or '未填写'}\n"
                        + TEACHER_HINT.format(tid=ticket_id), kind="转交")
    told = ""
    if submitter != user["name"]:  # 老师转交时，告诉申请人现在谁在跟进
        notify.send_private(_applicant(submitter), f"你的工单 {ticket_id} 换了跟进老师",
                            f"已由{old_owner}转给{_label(target)}跟进。原因：{reason or '未填写'}\n"
                            f"有补充可以直接私聊：{_link(target)}", kind="转交")
        told = f"，并已私信告诉申请人{submitter}"
    return {"ok": True, "ticket_id": ticket_id, "原跟进人": old_owner, "新跟进人": _label(target),
            "分类": cat, "飞书私聊链接": _link(target),
            "note": f"告诉用户：已转给{_label(target)}，已私信通知{told}；给出飞书私聊链接。"}


def add_ticket_note(ticket_id: str, note: str) -> dict:
    """给已提交的工单补充信息（D33）：申请人补充报错、截图说明等，私信跟进老师；老师补充进展，私信申请人。
    一步完成，不出草稿：内容是对方刚说的原话，补充本身就是确认。"""
    user = current_user()
    if not (note or "").strip():
        return {"ok": False, "error": "补充内容不能为空。"}
    with _con() as con:
        row = con.execute("SELECT 提交人, 跟进人, 完成情况, 需求描述 FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row:
            return {"ok": False, "error": f"没有工单 {ticket_id}"}
        submitter, owner, status, desc = row
        staff = user.get("role") in ("部门同事", "负责人")
        if user["name"] != submitter and not staff:
            return {"ok": False, "error": "只能给自己提交的工单补充信息。"}
        if status != "待处理":
            return {"ok": False, "error": f"工单 {ticket_id} 已经是“{status}”，有新问题请重新登记。"}
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con.execute("INSERT INTO ticket_log VALUES (?,?,?,?,?,?,?)",
                    (ticket_id, now, "补充", owner, owner, user["name"], note.strip()))
    told = []
    if user["name"] != owner:  # 申请人或其他老师补充：跟进老师要知道
        target = person(owner) or {"name": owner, "open_id": ""}
        who = "申请人补充" if user["name"] == submitter else f"{user['name']}补充"
        notify.send_private(target, f"工单 {ticket_id} 有补充", f"{desc}\n{who}：{note.strip()}\n"
                            + TEACHER_HINT.format(tid=ticket_id), kind="补充")
        told.append(f"跟进老师{owner}")
    if user["name"] != submitter:  # 老师补充：申请人要知道
        notify.send_private(_applicant(submitter), f"你的工单 {ticket_id} 有新进展",
                            f"{desc}\n{user['name']}：{note.strip()}", kind="补充")
        told.append(f"申请人{submitter}")
    told = "已私信" + "和".join(told) if told else "没有需要通知的人"
    return {"ok": True, "ticket_id": ticket_id, "跟进人": owner,
            "飞书私聊链接": _link(person(owner)) if person(owner) else "",
            "note": f"告诉对方：补充已记到工单 {ticket_id}，{told}。称呼老师用全称，不用他或她。"}


def complete_ticket(ticket_id: str, result: str) -> dict:
    """老师标记工单已完成，并私信申请人处理结果（D31）。只有跟进老师和部门负责人能操作。"""
    user = current_user()
    if not (result or "").strip():
        return {"ok": False, "error": "请写一句处理结果，申请人会收到这句话。"}
    with _con() as con:
        row = con.execute("SELECT 提交人, 跟进人, 完成情况, 需求描述 FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row:
            return {"ok": False, "error": f"没有工单 {ticket_id}"}
        submitter, owner, status, desc = row
        if user["name"] != owner and user.get("role") != "负责人":
            return {"ok": False, "error": f"只有跟进老师（{owner}）或部门负责人能标记完成。不归你处理的话，可以转交。"}
        if status != "待处理":
            return {"ok": False, "error": f"工单 {ticket_id} 已经是“{status}”。"}
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con.execute("UPDATE tickets SET 完成情况='已完成' WHERE id=?", (ticket_id,))
        con.execute("INSERT INTO ticket_log VALUES (?,?,?,?,?,?,?)",
                    (ticket_id, now, "完成", owner, owner, user["name"], result))
    notify.send_private(_applicant(submitter), f"你的工单 {ticket_id} 已处理完",
                        f"{desc}\n处理结果：{result}\n——{user['name']}", kind="完成")
    return {"ok": True, "ticket_id": ticket_id, "完成情况": "已完成",
            "note": f"告诉老师：已标记完成，并已私信申请人{submitter}处理结果。"}


def list_tickets(scope: str = "", status: str = "待处理", limit: int = 20) -> dict:
    """查工单。业务同事只看自己提交的；部门同事默认看“我负责的”，也可看“全部”。"""
    user = current_user()
    if user.get("role") == "业务同事":
        scope = "我提交的"
    scope = scope or "我负责的"
    sql, args = "SELECT id, 填写时间, 级别, 类型, 提出部门, 需求描述, 分类, 跟进人, 完成情况 FROM tickets WHERE 1=1", []
    if scope == "我提交的":
        sql += " AND 提交人=?"; args.append(user["name"])
    elif scope == "我负责的":
        sql += " AND 跟进人=?"; args.append(user["name"])
    if status and status != "全部":
        sql += " AND 完成情况=?"; args.append(status)
    sql += " ORDER BY 填写时间 DESC LIMIT ?"; args.append(int(limit))
    with _con() as con:
        cur = con.execute(sql, args)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return {"scope": scope, "status": status, "total": len(rows), "tickets": rows}


def submit_feedback(rating: str, question: str, answer_summary: str = "", comment: str = "") -> dict:
    if rating not in ("有用", "没用"):
        return {"ok": False, "error": "rating 只能是：有用、没用"}
    user = current_user()
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _con() as con:
        fid = _next_id(con, "feedback", "FB")
        con.execute("INSERT INTO feedback VALUES (?,?,?,?,?,?,?,?)",
                    (fid, now, user["name"], user["dept"], rating, question, answer_summary, comment))
    if rating == "没用":
        path = FEEDBACK_CANDIDATES
        new = not path.exists()
        with path.open("a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["feedback_id", "时间", "问题", "回答摘要", "意见"])
            w.writerow([fid, now, question, answer_summary, comment])
    return {"ok": True, "feedback_id": fid,
            "note": "差评已加入测试集候选，用于下一轮评测。" if rating == "没用" else "感谢反馈。"}


def publish_notice(title: str, content: str, confirm: bool = False) -> dict:
    user = current_user()
    if not can_publish():
        return {"ok": False, "error": f"无权限：发布通知只限流程与信息化部同事，你的身份是{user['dept']}的{user['role']}。"
                                      "如需发通知，可以登记需求请部门同事代发。"}
    if not title.strip() or not content.strip():
        return {"ok": False, "error": "标题和内容都不能为空。"}
    if not confirm:
        return {"ok": True, "need_confirm": True, "preview": f"【{title}】\n{content}\n——{user['dept']}",
                "note": "这是预览，尚未发布。请把预览原样给用户看，用户明确确认后，再用 confirm=true 调用一次。"}
    sent = notify.send(title, f"{content}\n——{user['dept']}", kind="通知")
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _con() as con:
        nid = _next_id(con, "notices", "NT")
        con.execute("INSERT INTO notices VALUES (?,?,?,?,?,?,?)",
                    (nid, now, user["name"], title, content, sent["channel"], json.dumps(sent, ensure_ascii=False)))
    return {"ok": sent["ok"], "notice_id": nid, "渠道": sent["channel"], "detail": sent.get("detail")}
