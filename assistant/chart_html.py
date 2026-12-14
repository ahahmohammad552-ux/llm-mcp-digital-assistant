"""对话内可交互图表（HTML + Chart.js），供支持 HTML 小部件的客户端在回答里直接展示。

与 charts.py（PNG，给飞书、DeepSeek Harness 等客户端）用同一份数据、同一套配色：
dataviz 参考调色板；结果分类按 蓝/橙/青/黄 固定顺序；账龄用同一蓝色由浅到深；
图例带合计；悬停显示数值；不用双坐标轴；未满月份加 *。
只在环境变量 ASSISTANT_INLINE_CHART=1 时由 server 附带返回（试问模式），评测时不返回以节省 token。
"""
from __future__ import annotations

import calendar
import datetime as dt
import html
import json
import itertools

from .charts import AGING_COLORS, NAME_GROUP, OUTCOME_COLORS, BLUE, ORANGE

_seq = itertools.count(1)
LIGHT_BLUE = "#d6e6f9"


def _months(months: list[str], data_as_of: str | None) -> tuple[list[str], str | None]:
    labels = [f"{int(m[5:])}月" for m in months]
    note = None
    if data_as_of and months:
        d = dt.date.fromisoformat(data_as_of)
        if months[-1] == d.strftime("%Y-%m") and d.day < calendar.monthrange(d.year, d.month)[1]:
            labels[-1] += "*"
            note = f"*{d.month} 月仅含 1–{d.day} 日"
    return labels, note


def _legend(items: list[tuple[str, str]]) -> str:
    spans = "".join(
        f'<span style="display:flex;align-items:center;gap:4px;"><span style="width:10px;height:10px;'
        f'border-radius:2px;background:{c};"></span>{html.escape(t)}</span>' for t, c in items)
    return (f'<div style="display:flex;flex-wrap:wrap;gap:14px;margin:0 0 8px;font-size:12px;'
            f'color:var(--text-secondary);">{spans}</div>')


def _ds(label, data, color, **kw):
    d = {"label": label, "data": data, "backgroundColor": color, "borderColor": "SURF",
         "borderWidth": 1.5, "maxBarThickness": 26, "borderRadius": 2}
    d.update(kw)
    return d


def _bar(labels, datasets, horizontal=False, stacked=False, y_max=None, unit="", pct=False):
    vax, cax = ("x", "y") if horizontal else ("y", "x")
    opts = {
        "indexAxis": "y" if horizontal else "x", "responsive": True, "maintainAspectRatio": False,
        "interaction": {"mode": "index", "intersect": False},
        "plugins": {"legend": {"display": False}, "tooltip": {"callbacks": {}}},
        "scales": {
            cax: {"stacked": stacked, "grid": {"display": False}, "ticks": {"autoSkip": False}},
            vax: {"stacked": stacked, "beginAtZero": True, "border": {"display": False}},
        },
    }
    if y_max:
        opts["scales"][vax]["max"] = y_max
    return {"type": "bar", "data": {"labels": labels, "datasets": datasets}, "options": opts,
            "_unit": unit, "_stacked": stacked, "_pct": pct}


def _panel(title: str, legend: list[tuple[str, str]] | None, cfg: dict, height: int, alt: str,
           first: bool) -> tuple[str, tuple[str, dict]]:
    cid = f"c{next(_seq)}_{dt.datetime.now().strftime('%H%M%S%f')}"
    top = "0" if first else "1.5rem"
    part = (f'<p style="font-size:14px;font-weight:500;margin:{top} 0 4px;color:var(--text-primary);">'
            f'{html.escape(title)}</p>' + (_legend(legend) if legend else "") +
            f'<div style="position:relative;width:100%;height:{height}px;">'
            f'<canvas id="{cid}" role="img" aria-label="{html.escape(alt)}">{html.escape(alt)}</canvas></div>')
    return part, (cid, cfg)


_JS = """
const cs=getComputedStyle(document.documentElement);const mode=document.documentElement.dataset.mode;
const dark=mode?mode==='dark':matchMedia('(prefers-color-scheme: dark)').matches;
const surf=(cs.getPropertyValue('--surface-1')||'').trim()||(dark?'#191919':'#ffffff');
const ink2=(cs.getPropertyValue('--text-secondary')||'').trim()||(dark?'#9c9c9c':'#666666');
const grid=dark?'#303030':'#e7e7e7',axis=dark?'#474747':'#c2c2c2';
const DK={'#257de0':'#338ced','#f47230':'#e76624','#00b894':'#00a888','#f2a600':'#d28e05','#0f4a96':'#5a9be8','#d6e6f9':'#2a3f5c'};
CFGS.forEach(([id,cfg])=>{const unit=cfg._unit||'',st=cfg._stacked,pct=cfg._pct;
 cfg.data.datasets.forEach(ds=>{if(dark&&DK[ds.backgroundColor])ds.backgroundColor=DK[ds.backgroundColor];
  if(ds.borderColor==='SURF')ds.borderColor=surf;if(ds.type==='line'){ds.borderColor=ds.backgroundColor;ds.pointBorderColor=surf;}});
 for(const k in cfg.options.scales){const a=cfg.options.scales[k];a.grid=Object.assign({color:grid},a.grid||{});
  a.border=Object.assign({color:axis},a.border||{});a.ticks=Object.assign({color:ink2,font:{size:12}},a.ticks||{});}
 const fmt=v=>v==null?'—':(pct?v.toFixed(1)+'%':(Math.round(v*10)/10).toLocaleString()+unit);
 cfg.options.plugins.tooltip.callbacks.label=c=>' '+c.dataset.label+'：'+fmt(cfg.options.indexAxis==='y'?c.parsed.x:c.parsed.y);
 if(st)cfg.options.plugins.tooltip.callbacks.footer=items=>'合计 '+fmt(items.reduce((s,i)=>s+(cfg.options.indexAxis==='y'?i.parsed.x:i.parsed.y),0));
 delete cfg._unit;delete cfg._stacked;delete cfg._pct;new Chart(document.getElementById(id),cfg);});
"""


def _widget(summary: str, panels: list[tuple[str, tuple[str, dict]]], caption: str) -> str:
    body = "".join(p for p, _ in panels)
    cfgs = json.dumps([c for _, c in panels], ensure_ascii=False, separators=(",", ":"))
    return (f'<h2 class="sr-only">{html.escape(summary)}</h2><div style="padding:0.5rem 0 0;">{body}'
            f'<p style="font-size:12px;color:var(--text-muted);margin:10px 0 0;">{html.escape(caption)}</p></div>'
            '<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js"></script>'
            f"<script>const CFGS={cfgs};{_JS}</script>")


def _cap(caption: str, *notes) -> str:
    return " · ".join([caption.replace("｜", " · ")] + [n for n in notes if n])


# ---------------------------------------------------------------- 各类图
def funnel_html(rows, group_label, caption, data_as_of=None) -> str:
    body = [r for r in rows if r.get(group_label or "范围") != "合计"] if group_label else []
    if not group_label or not body:
        r = rows[-1]
        cfg = _bar(["需求总数", "到订单", "到应付", "闭环"],
                   [_ds("需求数", [r["需求总数"], r["到订单"], r["到应付"], r["闭环"]], BLUE)],
                   horizontal=True, unit=" 条")
        alt = f"需求 {r['需求总数']}，到订单 {r['到订单']}，到应付 {r['到应付']}，闭环 {r['闭环']}"
        return _widget("三存档点漏斗", [_panel("三存档点漏斗（需求数）", None, cfg, 200, alt, True)], _cap(caption))
    if group_label == "月份":
        labels, note = _months([r["月份"] for r in body], data_as_of)
        c1 = _bar(labels, [_ds("需求数", [r["需求总数"] for r in body], BLUE)], unit=" 条")
        c2 = {"type": "line", "data": {"labels": labels, "datasets": [
            {"type": "line", "label": "全口径", "data": [r["订单落实率_全口径%"] for r in body],
             "backgroundColor": BLUE, "borderWidth": 2, "pointRadius": 3, "tension": 0},
            {"type": "line", "label": "已审核口径", "data": [r["订单落实率_已审核口径%"] for r in body],
             "backgroundColor": ORANGE, "borderWidth": 2, "pointRadius": 3, "tension": 0}]},
            "options": {"responsive": True, "maintainAspectRatio": False,
                        "interaction": {"mode": "index", "intersect": False},
                        "plugins": {"legend": {"display": False}, "tooltip": {"callbacks": {}}},
                        "scales": {"x": {"grid": {"display": False}}, "y": {"min": 0, "max": 100,
                                                                              "border": {"display": False}}}},
            "_pct": True}
        total = sum(r["需求总数"] for r in body)
        return _widget("各月需求数与订单落实率", [
            _panel(f"各月需求数（合计 {total} 条）", None, c1, 200, "各月需求数柱状图", True),
            _panel("订单落实率（%）", [("全口径", BLUE), ("已审核口径", ORANGE)], c2, 200,
                   "各月订单落实率折线图", False)],
            _cap(caption, note, "近期月份多仍在流程中，落实率偏低属正常"))
    body = sorted(body, key=lambda r: -(r["订单落实率_全口径%"] or 0))
    labels = [r[group_label] for r in body]
    cfg = _bar(labels, [_ds("订单落实率", [r["订单落实率_全口径%"] for r in body], BLUE),
                        _ds("闭环率", [r["闭环率_全口径%"] for r in body], ORANGE)],
               horizontal=True, y_max=100, pct=True)
    return _widget(f"按{group_label}的订单落实率与闭环率", [
        _panel(f"按{group_label}：订单落实率与闭环率（全口径，%）", [("订单落实率", BLUE), ("闭环率", ORANGE)],
               cfg, 60 + 34 * len(labels), "分组条形图", True)], _cap(caption))


def status_html(rows, group_label, caption, data_as_of=None) -> str:
    body = [r for r in rows if r.get(group_label or "范围") != "合计"] if group_label else []
    if not group_label or not body:
        r = rows[-1]
        labels = list(r["当前状态"].keys())
        colors = [OUTCOME_COLORS[NAME_GROUP[n]] for n in labels]
        cfg = _bar(labels, [_ds("需求数", list(r["当前状态"].values()), colors)], horizontal=True, unit=" 条")
        m = r["结果"]
        leg = [(f"{k} {m[k]}", OUTCOME_COLORS[k]) for k in OUTCOME_COLORS]
        return _widget("需求当前状态", [_panel("需求当前状态", leg, cfg, 300, "需求状态条形图", True)],
                       _cap(caption))
    if group_label == "月份":
        labels, note = _months([r["月份"] for r in body], data_as_of)
        outc = {k: [r["结果"][k] for r in body] for k in OUTCOME_COLORS}
        aging = {lvl: [sum(a[lvl] for a in r["账龄"].values()) for r in body] for lvl in AGING_COLORS}
        c1 = _bar(labels, [_ds(k, v, OUTCOME_COLORS[k]) for k, v in outc.items()], stacked=True, unit=" 条")
        c2 = _bar(labels, [_ds(k, v, AGING_COLORS[k]) for k, v in aging.items()], stacked=True, unit=" 条")
        names = {"在途": "在途 ≤30天", "关注": "关注 30–120天", "停滞": "停滞 >120天"}
        return _widget("各月需求按结果分类与账龄分布", [
            _panel("各月需求数（按申请月份），按当前结果", [(f"{k} {sum(v)}", OUTCOME_COLORS[k]) for k, v in outc.items()],
                   c1, 250, "各月需求数堆叠柱状图", True),
            _panel("进行中需求的账龄（待下单、待挂应付、待申请付款），按申请月份",
                   [(f"{names[k]} · {sum(v)}", AGING_COLORS[k]) for k, v in aging.items()], c2, 230,
                   "各月推进中需求账龄堆叠柱状图", False)],
            _cap(caption, note, "账龄图不含审批中、待付款"))
    body = sorted(body, key=lambda r: -sum(sum(a.values()) for a in r["账龄"].values()))
    labels = [r[group_label] for r in body]
    aging = {lvl: [sum(a[lvl] for a in r["账龄"].values()) for r in body] for lvl in AGING_COLORS}
    cfg = _bar(labels, [_ds(k, v, AGING_COLORS[k]) for k, v in aging.items()], horizontal=True,
               stacked=True, unit=" 条")
    return _widget(f"按{group_label}的进行中需求账龄", [
        _panel(f"按{group_label}：进行中需求的账龄",
               [(f"{k} {sum(v)}", AGING_COLORS[k]) for k, v in aging.items()], cfg, 60 + 32 * len(labels),
               "分组账龄堆叠条形图", True)], _cap(caption))


def amounts_html(rows, group_label, caption, data_as_of=None) -> str:
    body = [r for r in rows if r.get(group_label or "范围") != "合计"] if group_label else []
    w = lambda v: round(v / 1e4, 1)  # noqa: E731
    if not group_label or not body:
        r = rows[-1]
        cfg = _bar(["需求预估金额", "订单金额", "实付金额", "其中预付款"],
                   [_ds("金额", [w(r["需求预估金额"]), w(r["订单金额"]), w(r["实付金额"]), w(r["其中预付款"])], BLUE)],
                   horizontal=True, unit=" 万元")
        return _widget("各环节金额", [_panel("各环节金额（万元）", None, cfg, 200, "金额条形图", True)], _cap(caption))
    if group_label == "月份":
        labels, note = _months([r["月份"] for r in body], data_as_of)
        cfg = _bar(labels, [_ds("需求预估金额", [w(r["需求预估金额"]) for r in body], BLUE),
                            _ds("实付金额", [w(r["实付金额"]) for r in body], ORANGE)], unit=" 万元")
        return _widget("各月需求预估金额与实付金额", [
            _panel("各月需求预估金额与实付金额（万元）", [("需求预估金额", BLUE), ("实付金额", ORANGE)], cfg, 240,
                   "各月金额分组柱状图", True)], _cap(caption, note))
    body = sorted(body, key=lambda r: -r["需求预估金额"])
    labels = [r[group_label] for r in body]
    cfg = _bar(labels, [_ds("需求预估金额", [w(r["需求预估金额"]) for r in body], BLUE),
                        _ds("实付金额", [w(r["实付金额"]) for r in body], ORANGE)], horizontal=True, unit=" 万元")
    return _widget(f"按{group_label}的金额", [
        _panel(f"按{group_label}：需求预估金额与实付金额（万元）", [("需求预估金额", BLUE), ("实付金额", ORANGE)],
               cfg, 60 + 34 * len(labels), "分组金额条形图", True)], _cap(caption))


def cycle_html(res: dict, caption: str) -> str:
    rows = res["rows"]
    if res.get("group_by"):
        g = res["group_by"]
        body = sorted([r for r in rows if r[g] != "合计"], key=lambda r: -(r.get("全程中位天数") or 0))
        cfg = _bar([r[g] for r in body], [_ds("全程中位天数", [r.get("全程中位天数") for r in body], BLUE)],
                   horizontal=True, unit=" 天")
        return _widget(f"按{g}的全程周期", [_panel(f"按{g}：需求审核到付款的中位天数", None, cfg,
                                                 60 + 34 * len(body), "全程周期条形图", True)], _cap(caption))
    st = rows[-1]["环节"]
    cfg = _bar([s["环节"] for s in st],
               [_ds("P80 天数", [s["P80天数"] for s in st], LIGHT_BLUE, grouped=False, order=2),
                _ds("中位天数", [s["中位天数"] for s in st], BLUE, grouped=False, order=1)],
               horizontal=True, unit=" 天")
    slow = res.get("最慢环节")
    return _widget("各环节用时", [_panel("各环节用时（天）", [("中位天数", BLUE), ("80% 的单据在此天数内", LIGHT_BLUE)],
                                        cfg, 230, f"各环节用时条形图，最慢环节：{slow}", True)], _cap(caption))
