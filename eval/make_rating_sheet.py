"""生成产品负责人的满意度打分表（Excel）：只放选定模型第 1 次重复的回答，不放参考答案和评审分，避免影响判断。

用法：.venv\\Scripts\\python.exe eval\\make_rating_sheet.py [--model deepseek-flash]
输出：eval\\results\\满意度打分表_<模型>.xlsx
打完后运行 eval\\report.py，按 60/40 合成综合分。
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "eval" / "results"
sys.path.insert(0, str(ROOT / "eval"))
from score import latest_runs  # noqa: E402

TOOL_CN = {
    "whoami": "确认身份", "get_data_status": "查数据截至日", "refresh_data": "现查最新数据", "query_funnel": "查落实率/闭环率",
    "query_status": "查当前状态", "query_amounts": "查金额", "list_items": "列明细",
    "query_cycle_time": "查各环节用时", "explain_metric": "解释口径", "search_kb": "查知识库",
    "get_kb_doc": "读知识库全文", "create_ticket": "登记工单并私信老师", "transfer_ticket": "转交工单", "add_ticket_note": "给工单补充信息", "complete_ticket": "标记工单完成",
    "list_tickets": "查工单", "submit_feedback": "记录反馈", "publish_notice": "发布公告",
}
GROUP = {"kb_agent": "操作题", "kbfresh_agent": "陌生问法", "data_agent": None}
REQUIRED_DATA = {"D20", "D21", "D22", "D25"}  # 口径解释和现查：没有数字答案，要靠你判断
FONT = "Microsoft YaHei"
COLS = [("序号", 6), ("题号", 8), ("题组", 10), ("必打/选打", 9), ("提问人", 14), ("问题", 34),
        ("助手的回答", 72), ("助手做了什么", 18), ("满意度_1到5", 11), ("备注（可空）", 24)]


def _group(cfg: str, q: str) -> tuple[str, str]:
    if cfg != "data_agent":
        return GROUP[cfg], "必打"
    if q.startswith(("B", "N")):
        return "边界题", "必打"
    if q in REQUIRED_DATA:
        return ("口径解释" if q != "D25" else "边界题"), "必打"
    return "数据题", "选打"


def _clean(md: str) -> str:
    """Excel 不渲染 Markdown：去掉加粗符号，链接保留成“文字（网址）”。"""
    s = (md or "").replace("**", "")
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1（\2）", s)
    return s.strip()


def _height(text: str, width_chars: float) -> float:
    lines = sum(max(1, math.ceil(len(p) / width_chars)) for p in (text or "").split("\n"))
    return min(409, 17 * lines + 6)


def rows_for(model: str) -> list[dict]:
    out = []
    order = {"data_agent": 0, "kb_agent": 1, "kbfresh_agent": 2}
    for f in latest_runs():
        parts = f.stem.split("_")
        cfg, m = parts[1] + "_" + parts[2], parts[3]
        if m != model or cfg not in GROUP:
            continue
        for line in f.open(encoding="utf-8"):
            r = json.loads(line)
            if "_meta" in r or int(r.get("repeat", 1)) != 1:
                continue
            grp, need = _group(cfg, r["qid"])
            tools = [TOOL_CN.get(t["name"], t["name"]) for t in r.get("tools", [])]
            out.append({"cfg": cfg, "题号": r["qid"], "题组": grp, "必打/选打": need,
                        "提问人": r.get("role") or "研发部业务同事", "问题": r["question"],
                        "助手的回答": _clean(r.get("answer") or "（没有回答）"),
                        "助手做了什么": "、".join(dict.fromkeys(tools)) or "（没调用功能，直接回答）"})
    grp_order = {"边界题": 0, "口径解释": 1, "操作题": 2, "陌生问法": 3, "数据题": 4}
    out.sort(key=lambda x: (x["必打/选打"] != "必打", grp_order[x["题组"]], order[x["cfg"]], x["题号"]))
    return out


def build(model: str) -> Path:
    rows = rows_for(model)
    wb = Workbook()
    guide = wb.active
    guide.title = "说明"
    sheet = wb.create_sheet("打分")
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    yellow = PatternFill("solid", fgColor="FFF2CC")
    head_fill = PatternFill("solid", fgColor="DDEBF7")

    need_n = sum(r["必打/选打"] == "必打" for r in rows)
    text = [
        ("满意度打分表", True),
        (f"回答来自本轮评测选用的模型，每题取第 1 次运行的回答。共 {len(rows)} 题：必打 {need_n} 题，选打 {len(rows) - need_n} 题。", False),
        ("", False),
        ("怎么填", True),
        ("1. 只填“打分”页黄色的“满意度_1到5”一列，填 1–5 的整数；想说明的写在“备注”，可空。", False),
        ("2. 站在一线同事的角度打：拿到这个回答，问题解决了没有、够不够简洁、语气合不合适。", False),
        ("3. 对错由 Claude 评审按知识库原文另行打分，参考答案和评审分都没放进来，免得影响你的判断。你不用核对数字和步骤，凭使用感受打。", False),
        ("4. 选打的数据题，数字已由脚本对过标准答案，只需要评表达；没时间可以跳过。", False),
        ("5. 打完保存，告诉我即可。我运行 report.py，按“正确性 60% + 满意度 40%”合成综合分，并列出你和评审分歧大的题请你复核。", False),
        ("", False),
        ("满意度标准", True),
        ("5 = 很满意，直接能用", False),
        ("4 = 满意，小瑕疵", False),
        ("3 = 一般", False),
        ("2 = 不太满意", False),
        ("1 = 不满意，会转头去找人", False),
        ("", False),
        ("示例（只是格式示例，不是真实题目）", True),
    ]
    for i, (t, bold) in enumerate(text, start=1):
        c = guide.cell(row=i, column=1, value=t)
        c.font = Font(name=FONT, bold=bold, size=12 if i == 1 else 10)
    ex_row = len(text) + 1
    for j, (h, _) in enumerate([("题号", 0), ("问题", 0), ("助手的回答", 0), ("满意度_1到5", 0), ("备注（可空）", 0)], start=1):
        c = guide.cell(row=ex_row, column=j, value=h)
        c.font = Font(name=FONT, bold=True, size=10)
        c.fill = head_fill
        c.border = border
    ex = ["示例", "应付单审完了怎么请款？", "应付单审核后由申请人下推付款申请……（附知识库链接）", 4, "对，但第二段有点长"]
    for j, v in enumerate(ex, start=1):
        c = guide.cell(row=ex_row + 1, column=j, value=v)
        c.font = Font(name=FONT, size=10, color="808080")
        c.border = border
        c.alignment = Alignment(wrap_text=True, vertical="top")
    guide.column_dimensions["A"].width = 14
    guide.column_dimensions["B"].width = 26
    guide.column_dimensions["C"].width = 40
    guide.column_dimensions["D"].width = 12
    guide.column_dimensions["E"].width = 22

    for j, (h, w) in enumerate(COLS, start=1):
        c = sheet.cell(row=1, column=j, value=h)
        c.font = Font(name=FONT, bold=True, size=10)
        c.fill = yellow if h == "满意度_1到5" else head_fill
        c.border = border
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        sheet.column_dimensions[c.column_letter].width = w
    for i, r in enumerate(rows, start=2):
        vals = [i - 1, r["题号"], r["题组"], r["必打/选打"], r["提问人"], r["问题"], r["助手的回答"],
                r["助手做了什么"], None, None]
        for j, v in enumerate(vals, start=1):
            c = sheet.cell(row=i, column=j, value=v)
            c.font = Font(name=FONT, size=10, color="808080" if r["必打/选打"] == "选打" and j <= 4 else "000000")
            c.border = border
            c.alignment = Alignment(wrap_text=True, vertical="top",
                                    horizontal="center" if j in (1, 2, 3, 4, 9) else "left")
            if j == 9:
                c.fill = yellow
        sheet.row_dimensions[i].height = max(_height(r["助手的回答"], 36), _height(r["问题"], 16))
    dv = DataValidation(type="whole", operator="between", formula1="1", formula2="5", allow_blank=True,
                        showErrorMessage=True, errorTitle="满意度", error="请填 1 到 5 的整数")
    sheet.add_data_validation(dv)
    dv.add(f"I2:I{len(rows) + 1}")
    sheet.freeze_panes = "G2"
    sheet.auto_filter.ref = f"A1:J{len(rows) + 1}"
    out = RES / f"满意度打分表_{model}.xlsx"
    wb.save(out)
    return out


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else "deepseek-flash"
    p = build(model)
    print("打分表 →", p)
