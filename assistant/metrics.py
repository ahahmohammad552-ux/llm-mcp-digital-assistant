"""口径查询层：所有数字都从这里算。MCP 工具、提醒脚本、以后的飞书机器人共用。

数据来自同步层写好的 data/warehouse.db（req_fact 一条需求一行）。
账龄不入库，查询时按截止日 D = data_as_of 现算。口径见 PRD 第 6 节。
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3

import pandas as pd

from .paths import WAREHOUSE_DB, EXPORTS
from .settings import DEMO

COMPANIES = ("华北公司", "华东公司", "西北公司")
BIZ_TYPES = ("物料类", "服务类", "费用类", "资产类")
# 需求状态分类（D21，12-11 重新命名）：按“结果 → 当前卡在哪一步”两层组织。
# class_code 沿用月报的 ①–⑨ 编号（同步层与校验不变），只改名称和展示顺序。
CLASS_NAMES = {
    1: "草稿未提交", 2: "审批中", 3: "待下单", 4: "下单前终止", 5: "待挂应付",
    6: "下单后终止", 7: "待申请付款", 8: "待付款", 9: "已付款",
}
DISPLAY_ORDER = [1, 2, 3, 5, 7, 8, 9, 4, 6]  # 按流程先后：草稿 → 进行中五步 → 已付款 → 两类终止
MERGED = {"已完成": [9], "进行中": [2, 3, 5, 7, 8], "已终止": [4, 6], "草稿": [1]}
AGING_STAGES = {3: "待下单", 5: "待挂应付", 7: "待申请付款"}
STAGE_TO_CLASS = {v: k for k, v in AGING_STAGES.items()}
STUCK_DESC = {
    3: "已审批，还没下订单", 5: "已下单，还没挂应付", 7: "已挂应付，还没申请付款",
    6: "订单已关闭，但已入库或验收、没有应付",
}
GROUP_ALIASES = {
    None: None, "": None, "无": None, "dept": "dept", "部门": "dept", "需求部门": "dept",
    "company": "company", "公司": "company", "账套": "company", "biz_type": "biz_type",
    "业务类型": "biz_type", "month": "month", "月份": "month", "月": "month",
}
GROUP_LABEL = {"dept": "部门", "company": "公司", "biz_type": "业务类型", "month": "月份"}


class QueryError(ValueError):
    """参数不合法时抛出，信息会原样返回给模型，便于它自己纠正。"""


# ---------------------------------------------------------------- 读数
_cache: dict = {"mtime": None}


def load() -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    if not WAREHOUSE_DB.exists():
        raise QueryError("数仓尚未生成：请先运行数据同步（sync.run_sync）。")
    mtime = WAREHOUSE_DB.stat().st_mtime
    if _cache["mtime"] != mtime:
        with sqlite3.connect(WAREHOUSE_DB) as con:
            df = pd.read_sql("SELECT * FROM req_fact", con)
            unl = pd.read_sql("SELECT * FROM orders_unlinked", con)
            meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
        for c in ("apply_date", "approve_date", "key_date", "po_date", "ap_date",
                  "ins_acc_date", "paid_date", "fpr_date", "last_upstream_date"):
            if c in df:
                df[c] = pd.to_datetime(df[c], errors="coerce")
        df["month"] = df["apply_date"].dt.strftime("%Y-%m")
        _cache.update(mtime=mtime, df=df, unl=unl, meta=meta)
    return _cache["df"], _cache["unl"], _cache["meta"]


def cutoff_date() -> pd.Timestamp:
    _, _, meta = load()
    return pd.Timestamp(meta["data_as_of"])


def data_status() -> dict:
    df, unl, meta = load()
    return {
        "data_as_of": meta.get("data_as_of"),
        "last_sync_at": meta.get("last_sync_at"),
        "source": "金蝶云·星空 ERP（每日自动同步）" if DEMO else meta.get("source"),
        "sync_mode": "每日同步（可现查）",
        "requirement_total": int(len(df)),
        "unlinked_orders": int(len(unl)),
        "doc_counts": json.loads(meta.get("doc_counts", "{}")),
        "常用时间范围": _periods(meta.get("data_as_of")),
    }


def _periods(as_of: str | None) -> dict:
    """相对时间由代码算好给模型，避免模型自己推算“上个月”出错（v2.5，评测发现）。"""
    if not as_of:
        return {}
    d = dt.date.fromisoformat(as_of)
    first = d.replace(day=1)
    last_end = first - dt.timedelta(days=1)
    return {"今年以来": [f"{d.year}-01-01", as_of], "本月": [first.isoformat(), as_of],
            "上个月": [last_end.replace(day=1).isoformat(), last_end.isoformat()]}


# ---------------------------------------------------------------- 筛选与分组
def _parse_date(s: str | None, name: str) -> pd.Timestamp | None:
    if not s:
        return None
    try:
        return pd.Timestamp(dt.date.fromisoformat(str(s)[:10]))
    except ValueError as e:
        raise QueryError(f"{name} 日期格式应为 YYYY-MM-DD，收到：{s}") from e


def _norm(value, allowed, suffix):
    """容忍口语简称：华东→华东公司、物料→物料类、研发→研发部；“全部”视为不筛选。"""
    if value is None:
        return None
    v = str(value).strip()
    if v in ("", "全部", "所有", "全公司", "无"):
        return None
    if v in allowed:
        return v
    if v + suffix in allowed:
        return v + suffix
    return v


def apply_filters(df: pd.DataFrame, dept=None, company=None, biz_type=None,
                  date_from=None, date_to=None) -> tuple[pd.DataFrame, dict]:
    D = cutoff_date()
    depts = sorted(df["dept"].dropna().unique())
    company = _norm(company, COMPANIES, "公司")
    biz_type = _norm(biz_type, BIZ_TYPES, "类")
    dept = _norm(dept, depts, "部")
    if company and company not in COMPANIES:
        raise QueryError(f"company 只能是 {'、'.join(COMPANIES)}，收到：{company}")
    if biz_type and biz_type not in BIZ_TYPES:
        raise QueryError(f"biz_type 只能是 {'、'.join(BIZ_TYPES)}，收到：{biz_type}")
    if dept and dept not in depts:
        raise QueryError(f"没有名为“{dept}”的需求部门，可选：{'、'.join(depts)}")
    f = _parse_date(date_from, "date_from") or pd.Timestamp(D.year, 1, 1)
    t = _parse_date(date_to, "date_to") or D
    if f > t:
        raise QueryError("date_from 不能晚于 date_to")
    m = (df["apply_date"] >= f) & (df["apply_date"] <= t)
    if dept:
        m &= df["dept"] == dept
    if company:
        m &= df["company"] == company
    if biz_type:
        m &= df["biz_type"] == biz_type
    applied = {"dept": dept or "全部", "company": company or "全部",
               "biz_type": biz_type or "全部",
               "date_from": f.strftime("%Y-%m-%d"), "date_to": t.strftime("%Y-%m-%d")}
    return df[m].copy(), applied


def _group_key(group_by) -> str | None:
    if group_by not in GROUP_ALIASES:
        raise QueryError("group_by 只能是：无、部门、公司、业务类型、月份")
    return GROUP_ALIASES[group_by]


def _groups(df: pd.DataFrame, key: str | None):
    if key is None:
        yield "合计", df
        return
    for label, sub in df.groupby(key, sort=True):
        yield str(label), sub
    yield "合计", df


def _pct(a: int, b: int) -> float | None:
    return round(a / b * 100, 1) if b else None


def _pct_f(a: float, b: float) -> float | None:
    return round(float(a) / float(b) * 100, 1) if b else None


def aging_of(key_date: pd.Series, D: pd.Timestamp) -> pd.Series:
    days = (D - key_date).dt.days
    out = pd.Series("在途", index=key_date.index)
    out[days > 30] = "关注"
    out[days > 120] = "停滞"
    out[key_date.isna()] = None
    return out


def _with_aging(df: pd.DataFrame) -> pd.DataFrame:
    D = cutoff_date()
    df = df.copy()
    df["aging"] = None
    m = df["class_code"].isin(list(AGING_STAGES))
    df.loc[m, "aging"] = aging_of(df.loc[m, "key_date"], D)
    df["days"] = (D - df["key_date"]).dt.days
    return df


# ---------------------------------------------------------------- 指标
def funnel(dept=None, company=None, biz_type=None, date_from=None, date_to=None,
           group_by=None) -> dict:
    df, _, meta = load()
    sub, applied = apply_filters(df, dept, company, biz_type, date_from, date_to)
    key = _group_key(group_by)
    rows = []
    for label, g in _groups(sub, key):
        total = len(g)
        approved = int((g["req_status"] == "已审核").sum())
        to_order = int(g["to_order"].sum())
        to_pay = int(g["to_payable"].sum())
        closed = int(g["closed_loop"].sum())
        rows.append({
            GROUP_LABEL.get(key, "范围"): label, "需求总数": total, "已审核": approved,
            "到订单": to_order, "到应付": to_pay, "闭环": closed,
            "订单落实率_全口径%": _pct(to_order, total),
            "订单落实率_已审核口径%": _pct(to_order, approved),
            "闭环率_全口径%": _pct(closed, total),
            "闭环率_已审核口径%": _pct(closed, approved),
            "订单落实率_金额口径%": _pct_f(g.loc[g["to_order"] == 1, "est_amount"].sum(), g["est_amount"].sum()),
        })
    return {"data_as_of": meta["data_as_of"], "filters_applied": applied,
            "group_by": GROUP_LABEL.get(key), "rows": rows,
            "note": "存档点①到订单、②到应付、③闭环（含预付款）；落实率全口径分母为需求总数（含暂存、审批中），已审核口径分母为已审核需求数；金额口径 = 到订单需求的预估金额 ÷ 全部需求预估金额，大额需求权重更高。"}


def status(dept=None, company=None, biz_type=None, date_from=None, date_to=None,
           group_by=None) -> dict:
    df, _, meta = load()
    sub, applied = apply_filters(df, dept, company, biz_type, date_from, date_to)
    sub = _with_aging(sub)
    key = _group_key(group_by)
    rows = []
    for label, g in _groups(sub, key):
        cls = {CLASS_NAMES[c]: int((g["class_code"] == c).sum()) for c in DISPLAY_ORDER}
        merged = {k: int(g["class_code"].isin(v).sum()) for k, v in MERGED.items()}
        aging = {}
        for c, stage in AGING_STAGES.items():
            gc = g[g["class_code"] == c]
            aging[stage] = {lvl: int((gc["aging"] == lvl).sum()) for lvl in ("在途", "关注", "停滞")}
        stalled = int((g["aging"] == "停滞").sum())
        watch = int((g["aging"] == "关注").sum())
        anomaly6 = int(((g["class_code"] == 6) & ((g["ins_flag"] == 1) | (g["acc_flag"] == 1))).sum())
        rows.append({GROUP_LABEL.get(key, "范围"): label, "需求总数": len(g), "当前状态": cls,
                     "结果": merged, "账龄": aging, "停滞合计": stalled, "关注合计": watch,
                     "待人工核对": stalled + watch + anomaly6})
    return {"data_as_of": meta["data_as_of"], "filters_applied": applied,
            "group_by": GROUP_LABEL.get(key), "rows": rows,
            "note": "每条需求只归入一个状态，只看有无下游单据。结果分四类：已完成（已付款）、进行中（审批中、待下单、待挂应付、待申请付款、待付款）、已终止（下单前终止、下单后终止）、草稿。账龄只算待下单、待挂应付、待申请付款三步：在途≤30天、关注30–120天、停滞>120天（分别从申请日、订单日、应付日算起）。"}


def amounts(dept=None, company=None, biz_type=None, date_from=None, date_to=None,
            group_by=None) -> dict:
    df, _, meta = load()
    sub, applied = apply_filters(df, dept, company, biz_type, date_from, date_to)
    key = _group_key(group_by)
    rows = []
    for label, g in _groups(sub, key):
        closed = g[g["closed_loop"] == 1]
        rows.append({
            GROUP_LABEL.get(key, "范围"): label,
            "需求预估金额": round(float(g["est_amount"].fillna(0).sum()), 2),
            "订单金额": round(float(g.loc[g["to_order"] == 1, "po_amount"].fillna(0).sum()), 2),
            "实付金额": round(float(closed["paid_amount"].fillna(0).sum()), 2),
            "其中预付款": round(float(closed.loc[closed["prepaid"] == 1, "paid_amount"].fillna(0).sum()), 2),
            "已到应付待申请付款_应付金额": round(float(g.loc[g["class_code"] == 7, "ap_amount"].fillna(0).sum()), 2),
        })
    return {"data_as_of": meta["data_as_of"], "filters_applied": applied,
            "group_by": GROUP_LABEL.get(key), "rows": rows, "unit": "元",
            "note": "需求预估金额为区间内需求合计；订单金额为到订单需求的订单价税合计；实付金额为闭环需求的付款单实付合计，单列预付款。"}


# ---------------------------------------------------------------- 明细
LIST_KINDS = ("停滞", "关注", "待人工核对", "待提单", "入库未应付", "非需求订单", "预付款")


def reminder_r1(df: pd.DataFrame | None = None, days: int = 7, max_days: int | None = 30) -> pd.DataFrame:
    """R1 待提单：已审批还没下单（待下单），最近一次上游审核或签订距今 days~max_days 天。
    超过 max_days 的不再“提醒”，而是归入关注/停滞，走待人工核对。"""
    if df is None:
        df, _, _ = load()
    D = cutoff_date()
    g = df[df["class_code"] == 3].copy()
    g["days"] = (D - g["last_upstream_date"]).dt.days
    m = g["days"] >= days
    if max_days:
        m &= g["days"] <= max_days
    return g[m].sort_values("days", ascending=False)


def reminder_r2(df: pd.DataFrame | None = None, days: int = 15) -> pd.DataFrame:
    if df is None:
        df, _, _ = load()
    D = cutoff_date()
    g = df[(df["to_payable"] == 0) & (df["class_code"].isin([5, 6]))
           & ((df["ins_flag"] == 1) | (df["acc_flag"] == 1))].copy()
    g["days"] = (D - g["ins_acc_date"]).dt.days
    return g[g["days"] >= days].sort_values("days", ascending=False)


def _v(x):
    return None if x is None or (isinstance(x, float) and pd.isna(x)) or x == "" else x


def _fmt_items(g: pd.DataFrame) -> list[dict]:
    out = []
    for r in g.itertuples():
        out.append({
            "需求单号": r.req_no, "部门": r.dept, "公司": r.company, "业务类型": r.biz_type,
            "申请日期": r.apply_date.strftime("%Y-%m-%d") if pd.notna(r.apply_date) else None,
            "当前状态": CLASS_NAMES.get(r.class_code, r.class_name), "卡在": STUCK_DESC.get(r.class_code, r.class_name),
            "卡住天数": int(r.days) if pd.notna(getattr(r, "days", None)) else None,
            "订单号": _v(r.po_nos), "应付单号": _v(r.ap_nos), "采购员": _v(r.buyer),
        })
    return out


def list_items(kind: str, stage: str | None = None, dept=None, company=None, biz_type=None,
               date_from=None, date_to=None, limit: int = 20, export: bool = False) -> dict:
    if kind not in LIST_KINDS:
        raise QueryError(f"kind 只能是：{'、'.join(LIST_KINDS)}")
    df, unl, meta = load()
    limit = max(1, min(int(limit or 20), 200))
    if kind == "非需求订单":
        g = unl.copy()
        if company:
            g = g[g["company"] == company]
        if biz_type:
            g = g[g["biz_type"] == biz_type]
        items = [{k: _v(v) for k, v in rec.items()} for rec in g.head(limit).to_dict("records")]
        applied = {"company": company or "全部", "biz_type": biz_type or "全部",
                   "说明": "非需求订单不挂部门，部门筛选不适用"}
        export_path = _export(g, kind) if export else None
        return {"data_as_of": meta["data_as_of"], "kind": kind, "filters_applied": applied,
                "total": int(len(g)), "items": items, "export_file": export_path,
                "note": "追溯不到任何需求的订单，按来源分为历史迁移、独立合同链、手工无来源；单独列示，不计错误。"}
    sub, applied = apply_filters(df, dept, company, biz_type, date_from, date_to)
    sub = _with_aging(sub)
    if stage and stage not in STAGE_TO_CLASS:
        raise QueryError(f"stage 只能是：{'、'.join(STAGE_TO_CLASS)}")
    if kind in ("停滞", "关注"):
        g = sub[sub["aging"] == kind]
        if stage:
            g = g[g["class_code"] == STAGE_TO_CLASS[stage]]
        note = f"{kind}：待下单、待挂应付、待申请付款三步中，按截止日滚动的账龄为“{kind}”的需求。"
    elif kind == "待人工核对":
        g = sub[(sub["aging"].isin(["停滞", "关注"]))
                | ((sub["class_code"] == 6) & ((sub["ins_flag"] == 1) | (sub["acc_flag"] == 1)))]
        note = "待人工核对 = 停滞 + 关注 + 下单后终止但已入库或验收、没有应付的需求。"
    elif kind == "待提单":
        g = reminder_r1(sub)
        note = ("待提单（R1）：已审批还没下单，最近一次上游审核或签订距今 7–30 天；卡住天数从该日期算起。"
                "超过 30 天的已归入关注/停滞，可用 kind=待人工核对 查看。")
    elif kind == "入库未应付":
        g = reminder_r2(sub)
        note = "入库未提应付（R2）：已入库或验收、无应付，距入库或验收日 ≥ 15 天；卡住天数从该日期算起。"
    else:  # 预付款
        g = sub[sub["prepaid"] == 1]
        note = "预付款：订单直接付款、不生成应付单，合规例外，单独列示。"
    if kind not in ("待提单", "入库未应付"):
        g = g.sort_values("days", ascending=False, na_position="last")
    export_path = _export(g, kind) if export else None
    return {"data_as_of": meta["data_as_of"], "kind": kind, "stage": stage,
            "filters_applied": applied, "total": int(len(g)), "shown": min(limit, len(g)),
            "items": _fmt_items(g.head(limit)), "export_file": export_path, "note": note}


def _export(g: pd.DataFrame, kind: str) -> str:
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = EXPORTS / f"明细_{kind}_{ts}.csv"
    cols = [c for c in g.columns if c not in ("month",)]
    g[cols].to_csv(path, index=False, encoding="utf-8-sig", date_format="%Y-%m-%d")
    return str(path)


# ---------------------------------------------------------------- 环节周期（新增，12-11）
CYCLE_STAGES = [
    ("需求审核→下单", "approve_date", "po_date"),
    ("下单→到货或验收", "po_date", "ins_acc_date"),
    ("到货或验收→应付", "ins_acc_date", "ap_date"),
    ("应付→付款申请", "ap_date", "fpr_date"),
    ("付款申请→付款", "fpr_date", "paid_date"),
]


def _stats(days: pd.Series) -> dict:
    d = days.dropna()
    d = d[d >= 0]
    if d.empty:
        return {"样本数": 0, "中位天数": None, "P80天数": None, "平均天数": None}
    return {"样本数": int(len(d)), "中位天数": float(d.median()), "P80天数": float(d.quantile(0.8)),
            "平均天数": round(float(d.mean()), 1)}


def cycle_time(dept=None, company=None, biz_type=None, date_from=None, date_to=None,
               group_by=None) -> dict:
    """各环节用时：只统计已经走过该环节的需求；全程 = 需求审核到付款（已闭环且非预付款）。"""
    df, _, meta = load()
    sub, applied = apply_filters(df, dept, company, biz_type, date_from, date_to)
    key = _group_key(group_by)
    for c in ("fpr_date",):
        if c in sub and not pd.api.types.is_datetime64_any_dtype(sub[c]):
            sub[c] = pd.to_datetime(sub[c], errors="coerce")
    rows = []
    for label, g in _groups(sub, key):
        stages = []
        for name, a, b in CYCLE_STAGES:
            stages.append({"环节": name, **_stats((g[b] - g[a]).dt.days)})
        full = g[(g["closed_loop"] == 1) & (g["prepaid"] == 0)]
        fs = _stats((full["paid_date"] - full["approve_date"]).dt.days)
        rows.append({GROUP_LABEL.get(key, "范围"): label, "环节": stages,
                     "全程中位天数": fs["中位天数"], "全程P80天数": fs["P80天数"], "全程样本数": fs["样本数"]})
    slowest = max((s for s in rows[-1]["环节"] if s["中位天数"] is not None),
                  key=lambda s: s["中位天数"], default=None)
    return {"data_as_of": meta["data_as_of"], "filters_applied": applied,
            "group_by": GROUP_LABEL.get(key), "rows": rows,
            "最慢环节": slowest["环节"] if slowest else None,
            "note": "按需求追踪各环节的起止日期，只统计已走过该环节的需求；中位天数表示一半单据快于此，P80 表示 80% 的单据在此天数内完成。"}
