"""数字化智能助手 · 采购到付款 —— MCP Server（官方 Python SDK 2.x / MCPServer，即 1.x 的 FastMCP）。

启动：
  stdio（Claude Code / Claude Desktop / 评测脚本）：
      .venv\\Scripts\\python.exe assistant\\server.py
  网络（Streamable HTTP，部署或 V1.5 飞书用）：
      .venv\\Scripts\\python.exe assistant\\server.py --http --port 8765

工具说明文字就是模型选工具的依据，写清“什么时候用我、什么时候别用我”。
stdio 模式下 stdout 是协议通道，代码里不要 print。
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import time
import datetime as dt
from pathlib import Path

if __package__ in (None, ""):  # 支持直接按文件路径启动
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "assistant"

from mcp.server.mcpserver import MCPServer  # noqa: E402

from assistant import auth, charts, datafeed, glossary, kb_search, metrics, ops  # noqa: E402
from assistant import chart_html  # noqa: E402
from assistant.settings import DEMO, INLINE_CHART  # noqa: E402
from assistant.paths import LOGS, ROOT  # noqa: E402
import os  # noqa: E402

os.chdir(ROOT)

INSTRUCTIONS = (
    ("数字化智能助手（目前已接入采购到付款模块）。" if DEMO else
     "数字化智能助手（目前已接入采购到付款模块；模拟数据原型）。") +
    "能力：按月报口径查采购数据、解释口径、"
    "查系统操作知识库、登记需求或转人工、记录反馈、部门同事发布通知。"
    "数字只能来自工具结果；操作答案只能来自知识库并附链接；不修改任何 ERP 数据。"
)
mcp = MCPServer("数字化智能助手", instructions=INSTRUCTIONS)


# ---------------------------------------------------------------- 公共
def _log(tool: str, args: dict, result, t0: float):
    try:
        summary = result if isinstance(result, dict) else {"content": str(result)[:200]}
        line = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "tool": tool,
                "user": auth.current_user().get("name"), "args": args,
                "ok": not (isinstance(summary, dict) and summary.get("error")),
                "ms": int((time.time() - t0) * 1000),
                "summary": json.dumps(summary, ensure_ascii=False, default=str)[:300]}
        with (LOGS / "tool_calls.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _filters(dept, company, biz_type, date_from, date_to):
    scoped, err = auth.scope_dept(dept)
    return dict(dept=scoped, company=company, biz_type=biz_type,
                date_from=date_from, date_to=date_to), err


def _caption(res: dict) -> str:
    f = res.get("filters_applied", {})
    parts = [f"{k}" for k in (f.get("dept"), f.get("company"), f.get("biz_type")) if k and k != "全部"]
    rng = f"{f.get('date_from')}~{f.get('date_to')}" if f.get("date_from") else ""
    head = "" if DEMO else "模拟数据｜"
    return f"{head}截至 {res.get('data_as_of')}｜{'、'.join(parts) or '全部范围'}｜申请日期 {rng}"


def _hl(res: dict, cols: list[str]) -> dict:
    """分组结果附“最高最低”：由工具挑好，模型不用自己在表里找（12-11 v2.9 复测：模型把最低月份找错）。
    按月份分组时，未满的当月不参与比较。"""
    if not isinstance(res, dict) or res.get("error") or not res.get("group_by"):
        return res
    g = res["group_by"]
    cur = str(res.get("data_as_of", ""))[:7]
    rows = [r for r in res.get("rows", []) if r.get(g) not in ("合计", None) and not (g == "月份" and r.get(g) == cur)]
    if len(rows) < 2:
        return res
    out = {}
    for c in cols:
        vals = [(r[g], r[c]) for r in rows if isinstance(r.get(c), (int, float))]
        if len(vals) < 2:
            continue
        hi, lo = max(vals, key=lambda x: x[1]), min(vals, key=lambda x: x[1])
        out[c] = {"最高": f"{hi[0]}：{hi[1]}", "最低": f"{lo[0]}：{lo[1]}"}
    if out:
        res["最高最低"] = out
        if g == "月份":
            res["最高最低_说明"] = f"只比较完整月份，{cur} 未满月不参与"
    return res


def _run(tool: str, args: dict, fn, chart_fn=None, chart: bool = False, html_fn=None):
    """执行工具：记日志；chart=True 时生成 PNG（给飞书等客户端，返回路径），
    试问模式（ASSISTANT_INLINE_CHART=1）再附带一段可直接在对话里展示的 HTML 图表。"""
    t0 = time.time()
    try:
        res = fn()
    except metrics.QueryError as e:
        res = {"error": str(e)}
    except Exception as e:  # 不把内部异常栈暴露给模型
        res = {"error": f"工具执行失败：{type(e).__name__}: {e}"}
    if isinstance(res, dict) and res.get("data_as_of") and res.get("filters_applied") and not res.get("error"):
        res["footnote"] = "（" + _caption(res).replace("模拟数据｜", "").replace("｜", "，") + "）"
    _log(tool, args, res, t0)
    if res.get("error") or not (chart and chart_fn):
        return res
    try:
        res["chart_file"] = chart_fn(res)
        # 12-11 v2.8 复测发现模型把本地路径写进了回答：图由客户端单独发送，回答里不引用
        res["chart_note"] = "图会由系统单独展示给对方；回答里不要写图片、链接或文件路径"
    except Exception as e:
        res["chart_error"] = str(e)
    if INLINE_CHART and html_fn:
        try:
            widget = html_fn(res)
            res["chart_inline"] = "见下一段 CHART_HTML，原样交给 show_widget 在对话里展示"
            return [json.dumps(res, ensure_ascii=False, default=str), "CHART_HTML\n" + widget]
        except Exception as e:
            res["chart_inline_error"] = str(e)
    return res


# ---------------------------------------------------------------- 身份与数据状态
@mcp.tool()
def whoami():
    """返回当前用户的姓名、部门、角色和可用功能。
    什么时候用：对话开始时先调一次，了解当前用户能看哪些部门的数据、能否发布通知。"""
    t0 = time.time()
    u = auth.current_user()
    res = {**u, "可用功能": auth.capabilities(),
           "数据权限": f"仅{u['dept']}" if u.get("role") == "业务同事" else "全部部门",
           # 对方问“该找谁”时直接说出老师，不必先建工单（12-11 满意度备注 KF-16）
           "已接入的数据": "采购到付款；销售、委外等业务的数据建设中",
           "转人工分派": {"、".join(x["负责"]): {"老师": f"{x['name']}（{x['岗位']}）", "飞书私聊": ops._link(x)}
                     for x in ops.roster()}}
    _log("whoami", {}, res, t0)
    return res


@mcp.tool()
def get_data_status():
    """返回数据截至日期、上次同步时间、数据来源、各类单据数量，以及“常用时间范围”（今年以来、本月、上个月的起止日期）。
    什么时候用：用户问“数据是截至哪天的”“多久更新一次”；问题里有“上个月”“本月”等相对时间时，先用它拿到准确的日期范围。"""
    return _run("get_data_status", {}, metrics.data_status)


@mcp.tool()
def refresh_data(confirm: bool = False):
    """现查：立即重新从 ERP 拉取全部单据并重算口径（默认每天自动同步一次）。
    什么时候用：用户明确要求“最新的数”“现在查一下”。
    必须两步：先用 confirm=false 调用，拿到预计耗时和提醒，原样告诉用户；
    用户明确同意后，再用 confirm=true 调用。不要自作主张直接 confirm=true。"""
    def do():
        st = metrics.data_status()
        if not confirm:
            return {"need_confirm": True, "data_as_of": st["data_as_of"],
                    "estimate_seconds": 15,
                    "message": f"当前数据截至 {st['data_as_of']}（每日自动同步）。现查要重新拉取全部单据并重算，"
                               "约 10–20 秒，会占用 ERP 资源。确认现查吗？"}
        t = time.time()
        before = st["requirement_total"]
        datafeed.refresh_now()
        after = metrics.data_status()
        return {"refreshed": True, "data_as_of": after["data_as_of"],
                "duration_seconds": round(time.time() - t, 1),
                "requirement_total": after["requirement_total"],
                "new_requirements": after["requirement_total"] - before,
                "note": "已拉取到最新单据并重算，请用同样的工具重新查询刚才的问题。"}
    return _run("refresh_data", {"confirm": confirm}, do)


# ---------------------------------------------------------------- 问数
FILTER_DOC = """
    筛选参数（都可省略）：dept 需求部门，如“研发部”；company 华北公司/华东公司/西北公司；
    biz_type 物料类/服务类/费用类/资产类；date_from、date_to 按需求申请日期，YYYY-MM-DD，
    默认本年 1 月 1 日到数据截至日；用户没说年份时，用数据截至日所在的年份（不是上一年）。group_by：无/部门/公司/业务类型/月份，用于对比或趋势。
    chart=true 时附图。业务同事只能看本部门，查别的部门会返回无权限。"""


_D_QUERY_FUNNEL = """三存档点漏斗：需求总数、已审核、到订单、到应付、闭环，以及订单落实率和闭环率（各给全口径、已审核口径）。
    什么时候用：问“提了多少需求、下了多少订单”“落实率/闭环率多少”“各部门/各公司/各月对比或趋势”。
    不要用于：卡在哪个环节、停滞多少（用 query_status）；金额（用 query_amounts）。""" + FILTER_DOC


@mcp.tool(description=_D_QUERY_FUNNEL)
def query_funnel(dept: str | None = None, company: str | None = None, biz_type: str | None = None,
                 date_from: str | None = None, date_to: str | None = None,
                 group_by: str | None = None, chart: bool = True):
    args = dict(dept=dept, company=company, biz_type=biz_type, date_from=date_from,
                date_to=date_to, group_by=group_by, chart=chart)
    f, err = _filters(dept, company, biz_type, date_from, date_to)
    if err:
        return _run("query_funnel", args, lambda: {"error": err})
    return _run("query_funnel", args, lambda: _hl(metrics.funnel(**f, group_by=group_by),
                                                ["需求总数", "订单落实率_全口径%", "闭环率_全口径%"]),
                lambda r: charts.funnel_chart(r["rows"], r["group_by"], _caption(r), r["data_as_of"]), chart,
                lambda r: chart_html.funnel_html(r["rows"], r["group_by"], _caption(r), r["data_as_of"]))


_D_QUERY_STATUS = """需求当前状态：每条需求归入一个状态——草稿未提交、审批中、待下单、待挂应付、待申请付款、待付款、
    已付款、下单前终止、下单后终止；按结果汇总为已完成/进行中/已终止/草稿；
    待下单、待挂应付、待申请付款三步的账龄（在途/关注/停滞），以及待人工核对数。
    什么时候用：问“卡在哪个环节”“还没下单的有多少”“停滞多少”“终止了多少”“审批中几个”“哪个部门停滞最多”。
    要看具体是哪些单子，用 list_items。""" + FILTER_DOC


@mcp.tool(description=_D_QUERY_STATUS)
def query_status(dept: str | None = None, company: str | None = None, biz_type: str | None = None,
                 date_from: str | None = None, date_to: str | None = None,
                 group_by: str | None = None, chart: bool = True):
    args = dict(dept=dept, company=company, biz_type=biz_type, date_from=date_from,
                date_to=date_to, group_by=group_by, chart=chart)
    f, err = _filters(dept, company, biz_type, date_from, date_to)
    if err:
        return _run("query_status", args, lambda: {"error": err})
    return _run("query_status", args, lambda: _hl(metrics.status(**f, group_by=group_by), ["停滞合计"]),
                lambda r: charts.status_chart(r["rows"], r["group_by"], _caption(r), r["data_as_of"]), chart,
                lambda r: chart_html.status_html(r["rows"], r["group_by"], _caption(r), r["data_as_of"]))


_D_QUERY_AMOUNTS = """金额：需求预估金额、订单金额、实付金额（单列其中预付款）、已到应付待申请付款的应付金额，单位元。
    什么时候用：问“花了多少钱”“实付多少”“预付款多少”“预估金额”“还有多少应付没申请付款”。""" + FILTER_DOC


@mcp.tool(description=_D_QUERY_AMOUNTS)
def query_amounts(dept: str | None = None, company: str | None = None, biz_type: str | None = None,
                  date_from: str | None = None, date_to: str | None = None,
                  group_by: str | None = None, chart: bool = True):
    args = dict(dept=dept, company=company, biz_type=biz_type, date_from=date_from,
                date_to=date_to, group_by=group_by, chart=chart)
    f, err = _filters(dept, company, biz_type, date_from, date_to)
    if err:
        return _run("query_amounts", args, lambda: {"error": err})
    return _run("query_amounts", args, lambda: _hl(metrics.amounts(**f, group_by=group_by), ["需求预估金额", "实付金额"]),
                lambda r: charts.amounts_chart(r["rows"], r["group_by"], _caption(r), r["data_as_of"]), chart,
                lambda r: chart_html.amounts_html(r["rows"], r["group_by"], _caption(r), r["data_as_of"]))


_D_LIST_ITEMS = """列出具体单据明细。
    kind：停滞 / 关注 / 待人工核对 / 待提单（已审核超 7 天未下推到订单）/ 入库未应付（入库或验收超 15 天无应付）/ 非需求订单 / 预付款。
    stage（仅停滞、关注时可用）：待下单 / 待挂应付 / 待申请付款。
    export=true 时导出完整明细 CSV 并返回文件路径。
    什么时候用：用户要“列出来”“是哪些单子”“导出明细”。不要用它按单号查单据进度——那在金蝶里用联查/单据关系图更方便，应引导用户查知识库。""" + FILTER_DOC


@mcp.tool(description=_D_LIST_ITEMS)
def list_items(kind: str, stage: str | None = None, dept: str | None = None,
               company: str | None = None, biz_type: str | None = None,
               date_from: str | None = None, date_to: str | None = None,
               limit: int = 20, export: bool = False):
    args = dict(kind=kind, stage=stage, dept=dept, company=company, biz_type=biz_type,
                date_from=date_from, date_to=date_to, limit=limit, export=export)
    f, err = _filters(dept, company, biz_type, date_from, date_to)
    if err:
        return _run("list_items", args, lambda: {"error": err})
    return _run("list_items", args,
                lambda: metrics.list_items(kind, stage, **f, limit=limit, export=export))


_D_QUERY_CYCLE = """各环节用时（周期）：需求审核→下单、下单→到货或验收、到货或验收→应付、应付→付款申请、付款申请→付款，
给出中位天数和 P80 天数，以及全程（审核到付款）周期和最慢环节。
什么时候用：问“哪个环节最慢”“从审核到付款一般要多久”“下单后多久能到货”“各公司/业务类型谁更快”。""" + FILTER_DOC


@mcp.tool(description=_D_QUERY_CYCLE)
def query_cycle_time(dept: str | None = None, company: str | None = None, biz_type: str | None = None,
                     date_from: str | None = None, date_to: str | None = None,
                     group_by: str | None = None, chart: bool = True):
    args = dict(dept=dept, company=company, biz_type=biz_type, date_from=date_from,
                date_to=date_to, group_by=group_by, chart=chart)
    f, err = _filters(dept, company, biz_type, date_from, date_to)
    if err:
        return _run("query_cycle_time", args, lambda: {"error": err})
    return _run("query_cycle_time", args, lambda: metrics.cycle_time(**f, group_by=group_by),
                lambda r: charts.cycle_chart(r, _caption(r)), chart,
                lambda r: chart_html.cycle_html(r, _caption(r)))


@mcp.tool()
def explain_metric(term: str):
    """解释统计口径和术语，例如：停滞、关注、在途、落实率、全口径与已审核口径、闭环、状态分类、存档点、
    已终止、预付款、截止日、待提单、非需求下推订单、数据更新方式。
    什么时候用：用户问“XX 是什么意思/怎么算的”，或回答数字时需要解释口径。"""
    return _run("explain_metric", {"term": term}, lambda: glossary.lookup(term))


# ---------------------------------------------------------------- 知识库
@mcp.tool()
def search_kb(query: str, top_k: int = 3):
    """检索部门知识库（金蝶 ERP 采购到付款的操作指南、常见问题，以及 PLM、云电脑等通用 IT 问题）。
    什么时候用：用户问“怎么操作”“为什么报错”“XX 和 YY 有什么区别”“在哪里查”等系统使用问题，
    包括“我的单子审批到哪一步了怎么看”（答案是用联查/单据关系图）。
    检索前先把口语俗称改写成金蝶的规范叫法再查，比如 挂账/挂账那张单→财务应付单、要钱/请款→付款申请、
    票/对上发票→发票勾稽、往下走/转到下一步→下推、花钱上限→预算控制、远程电脑→云电脑；没命中可以换个说法再查一次（最多 3 次）。
    回答只能依据返回的片段，并附上文档链接（有视频就附视频）；没有命中就如实说查不到，
    并询问是否登记问题或转人工，不要自己编操作步骤。"""
    return _run("search_kb", {"query": query, "top_k": top_k},
                lambda: kb_search.search(query, max(1, min(int(top_k), 5))))


@mcp.tool()
def get_kb_doc(doc_id: str):
    """读取知识库某篇文档全文（如 KB-012）。什么时候用：search_kb 的片段不足以回答时。"""
    return _run("get_kb_doc", {"doc_id": doc_id},
                lambda: kb_search.get_doc(doc_id) or {"error": f"没有文档 {doc_id}"})


# ---------------------------------------------------------------- 工单、反馈、通知
@mcp.tool()
def create_ticket(kind: str, description: str, category: str = "其他", level: str = "普通",
                  priority: str = "中", original_question: str = "", confirm: bool = False, draft_id: str = "",
                  assignee: str = ""):
    """登记需求或问题、转人工。分两步，提交前必须由申请人确认草稿（D29）：
    第 1 步，不带 confirm：生成工单草稿，返回 draft_id、preview 和“可以补充的信息”，不提交、不通知任何人。
      把 preview 原样给申请人看；只提最要紧的一两项缺失信息，并说明不补也能直接提交（D31）。
      申请人补充了信息、或要换跟进老师，就用新内容再生成一次草稿。
    第 2 步，申请人明确确认后：confirm=true，draft_id 填草稿编号。提交的就是申请人确认过的那份草稿，其他参数不用再填。
    description：只写申请人说过的情况，不补充、不推测；缺的信息留给申请人补。
    kind：需求（希望系统或流程改进，一律进需求池，分类自动记为需求建议）/ 问题（遇到的故障或疑问）/ 转人工（需要老师直接处理）。
    category（决定分给谁）：流程（审批流、流程规范）/ 系统（ERP、PLM 的操作与报错）/ 权限 /
      硬件网络（电脑、打印机、网络、VPN、云电脑）/ 数据（统计口径、数字核对）/
      需求建议（含想查还没接入的业务数据）/ 其他。
    level（分级处理）：普通 = 按顺序处理；加急 = 用户说急、涉及付款截止或关账，优先级为高；
      重大 = 业务停摆、影响多人或可能造成重大损失，私信部门负责人并抄送该类老师。
    assignee：申请人点名要找的老师（如“赵老师”），不填就按 category 自动分派。
    提交后告诉用户工单号、跟进老师，并用 Markdown 链接给出飞书私聊链接。"""
    args = dict(kind=kind, description=description, category=category, level=level, priority=priority,
                original_question=original_question, confirm=confirm, draft_id=draft_id, assignee=assignee)
    return _run("create_ticket", args,
                lambda: ops.create_ticket(kind, description, category, priority, original_question, level,
                                          confirm=confirm, draft_id=draft_id, assignee=assignee))


@mcp.tool()
def transfer_ticket(ticket_id: str, to: str, reason: str = ""):
    """转交或重新匹配工单。to 填老师姓名（如“赵老师”）或问题类型（如“硬件网络”“流程”）。
    什么时候用：老师说“这个不归我，转给某老师”；用户说“找错人了”“这其实是网络问题”。直接改派，不出草稿。
    老师转交时，会私信告诉申请人新的跟进老师。
    部门同事可转交任何工单；业务同事只能为自己提交的工单重新匹配。转交后私信通知新的跟进老师，并返回其飞书私聊链接。"""
    return _run("transfer_ticket", {"ticket_id": ticket_id, "to": to, "reason": reason},
                lambda: ops.transfer_ticket(ticket_id, to, reason))


@mcp.tool()
def add_ticket_note(ticket_id: str, note: str):
    """给已提交、还在处理中的工单补充信息。一步完成，不出草稿。
    申请人补充（报错原文、截图说明、新情况）会私信跟进老师；老师补充进展会私信申请人。
    什么时候用：对方说的事已经有待处理工单，又补了新信息，比如“提示文件超过大小限制”；不要为此重复登记。
    先确认补到哪张：对方点明了工单，或者补充内容一看就是刚才那张工单的事，才直接补；
    对方有几张待处理工单、拿不准是哪张时，先用一句话问清，比如“这条补到 TK-xxx（某事）上，还是另一件事？”。"""
    return _run("add_ticket_note", {"ticket_id": ticket_id, "note": note},
                lambda: ops.add_ticket_note(ticket_id, note))


@mcp.tool()
def complete_ticket(ticket_id: str, result: str):
    """老师标记工单已完成：result 写一句处理结果，会私信给申请人。只有跟进老师和部门负责人能用。
    什么时候用：老师说“TK-xxx 处理完了”“这个已经解决”。"""
    return _run("complete_ticket", {"ticket_id": ticket_id, "result": result},
                lambda: ops.complete_ticket(ticket_id, result))


@mcp.tool()
def list_tickets(scope: str = "", status: str = "待处理", limit: int = 20):
    """查看工单。scope：我提交的 / 我负责的 / 全部（业务同事只能看自己提交的；老师默认看自己负责的）。
    status：待处理 / 全部。什么时候用：用户问“我提的问题处理到哪了”，老师问“我手上有哪些工单”。"""
    return _run("list_tickets", {"scope": scope, "status": status, "limit": limit},
                lambda: ops.list_tickets(scope, status, limit))


@mcp.tool()
def submit_feedback(rating: str, question: str, answer_summary: str = "", comment: str = ""):
    """记录用户对回答的评价。rating：有用 / 没用。
    什么时候用：用户说“有用/谢谢，解决了”或“不对/没用/答错了”。差评会进入测试集候选。
    用户说答错时，先记录，再问清哪里不对。"""
    args = dict(rating=rating, question=question, answer_summary=answer_summary, comment=comment)
    return _run("submit_feedback", args,
                lambda: ops.submit_feedback(rating, question, answer_summary, comment))


@mcp.tool()
def publish_notice(title: str, content: str, confirm: bool = False):
    """把通知发布到部门飞书群。只限流程与信息化部同事（部门同事、负责人）。
    必须两步：先 confirm=false 拿预览，原样给用户看；用户明确确认后，再 confirm=true 发布。
    业务同事调用会返回无权限。"""
    return _run("publish_notice", {"title": title, "content": content, "confirm": confirm},
                lambda: ops.publish_notice(title, content, confirm))


def main():
    try:  # 启动时补齐到昨天，模拟每日夜间同步
        datafeed.daily_sync()
    except Exception:
        pass
    if "--http" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8765
        mcp.run(transport="streamable-http", host="127.0.0.1", port=port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
