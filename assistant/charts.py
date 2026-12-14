"""图表：问数工具在 chart=True 时调用，生成 PNG（v2，12-11 按第 1 轮试问反馈升级）。

规范（dataviz 参考调色板，浅色底）：
- 结果分类（已完成/进行中/已终止/草稿）是身份类别，按固定顺序用 蓝/橙/青/黄；
- 账龄（在途/关注/停滞）是有序分级，用同一蓝色由浅到深；
- 不用双坐标轴，数量和比率拆成上下两张小图；
- 图例写上合计数；堆叠段之间留白缝；柱状图不画竖网格，只留浅色横网格；
- 标题写“图里是什么”，不写结论；当月未满时月份加 * 并在底注说明。
"""
from __future__ import annotations

import calendar
import datetime as dt

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from .paths import CHARTS  # noqa: E402

BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
OUTCOME_COLORS = {"已完成": BLUE, "进行中": ORANGE, "已终止": AQUA, "草稿": YELLOW}
AGING_COLORS = {"在途": "#84b9f3", "关注": "#257de0", "停滞": "#0f4a96"}
NAME_GROUP = {"草稿未提交": "草稿", "审批中": "进行中", "待下单": "进行中", "待挂应付": "进行中",
              "待申请付款": "进行中", "待付款": "进行中", "已付款": "已完成", "下单前终止": "已终止",
              "下单后终止": "已终止"}
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"

plt.rcParams.update({
    "font.sans-serif": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
    "axes.unicode_minus": False, "font.size": 7.5, "axes.edgecolor": AXIS,
    "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2, "text.color": INK,
    "axes.titlesize": 8.5, "axes.titleweight": "bold", "axes.titlelocation": "left",
})


# ---------------------------------------------------------------- 公共
def _style(ax, grid: str = "y"):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.spines["left" if grid == "x" else "left"].set_visible(grid == "x")
    ax.grid(axis=grid, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.tick_params(length=0)


def _finish(fig, title: str | None, caption: str, name: str) -> str:
    if title:
        fig.suptitle(title, x=0.02, ha="left", fontsize=9.5, color=INK, fontweight="bold")
    lines = []  # 底注按“｜”分段折行，避免被裁掉
    for seg in caption.split("｜"):
        if lines and len(lines[-1]) + len(seg) + 1 <= 42:
            lines[-1] += "｜" + seg
        else:
            lines.append(seg)
    h = fig.get_size_inches()[1]
    fig.text(0.02, 0.012, "\n".join(lines), fontsize=6.3, color=INK2, ha="left", va="bottom",
             linespacing=1.35)
    bottom = min(0.03 + 0.11 * len(lines) / h, 0.3)
    fig.tight_layout(rect=(0, bottom, 1, 0.95 if title else 1))
    path = CHARTS / f"{name}_{dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
    fig.savefig(path, facecolor="white")
    plt.close(fig)
    return str(path)


def _legend(ax, items: dict[str, tuple[str, int | None]], ncol: int | None = None):
    """图例：色块 + 名称 + 合计数，放在图上方一行。"""
    from matplotlib.patches import Patch
    handles = [Patch(facecolor=c, edgecolor="none", label=f"{k} {v}" if v is not None else k)
               for k, (c, v) in items.items()]
    ax.legend(handles=handles, frameon=False, fontsize=6.6, ncol=ncol or len(handles),
              loc="lower left", bbox_to_anchor=(0, 1.0), handlelength=0.9, handleheight=0.9,
              columnspacing=1.0, borderaxespad=0.3)


def _month_labels(months: list[str], data_as_of: str | None) -> tuple[list[str], str | None]:
    """'2026-03' -> '3月'；截至日所在月未满则加 *，并返回底注说明。"""
    note = None
    labels = [f"{int(m[5:])}月" for m in months]
    if data_as_of and months:
        d = dt.date.fromisoformat(data_as_of)
        if months[-1] == d.strftime("%Y-%m") and d.day < calendar.monthrange(d.year, d.month)[1]:
            labels[-1] += "*"
            note = f"*{d.month} 月仅含 1–{d.day} 日"
    return labels, note


def _stacked_columns(ax, labels, series: dict[str, list[int]], colors: dict[str, str]):
    bottom = [0] * len(labels)
    for name, vals in series.items():
        ax.bar(labels, vals, bottom=bottom, color=colors[name], width=0.62,
               edgecolor="white", linewidth=1.2)
        bottom = [a + b for a, b in zip(bottom, vals)]
    _style(ax, "y")
    ax.margins(x=0.01)
    return bottom


def _barh(ax, labels, values, color=BLUE, fmt="{:,.0f}", extra: list[str] | None = None):
    y = list(range(len(labels)))
    ax.barh(y, values, color=color, height=0.58, edgecolor="white", linewidth=1)
    ax.set_yticks(y, labels)
    ax.tick_params(axis="y", labelcolor=INK)
    ax.invert_yaxis()
    _style(ax, "x")
    vmax = max([v for v in values if v is not None] + [1e-9]) or 1
    vmax = vmax if vmax > 1e-9 else 1
    for i, v in enumerate(values):
        if v is None:
            continue
        txt = fmt.format(v) + (f"  {extra[i]}" if extra and extra[i] else "")
        ax.text(v + vmax * 0.015, i, txt, va="center", fontsize=6.8, color=INK)
    ax.set_xlim(0, vmax * 1.28)


def _cap(caption: str, *notes: str | None) -> str:
    return "｜".join([caption] + [n for n in notes if n])


# ---------------------------------------------------------------- 漏斗
def funnel_chart(rows: list[dict], group_label: str | None, caption: str,
                 data_as_of: str | None = None) -> str:
    body = [r for r in rows if r.get(group_label or "范围") != "合计"] if group_label else []
    if not group_label or not body:
        r = rows[-1]
        vals = [r["需求总数"], r["到订单"], r["到应付"], r["闭环"]]
        pct = [None] + [f"{v / r['需求总数'] * 100:.0f}%" if r["需求总数"] else "" for v in vals[1:]]
        fig, ax = plt.subplots(figsize=(4.0, 2.3), dpi=300)
        _barh(ax, ["需求总数", "到订单", "到应付", "闭环"], vals, extra=pct)
        ax.set_xlabel("需求数（条），右侧百分比为占需求总数")
        return _finish(fig, "三存档点漏斗", caption, "funnel")
    if group_label == "月份":
        labels, note = _month_labels([r["月份"] for r in body], data_as_of)
        fig, (a1, a2) = plt.subplots(2, 1, figsize=(4.0, 3.5), dpi=300, sharex=True,
                                     gridspec_kw={"height_ratios": [1, 1]})
        a1.bar(labels, [r["需求总数"] for r in body], color=BLUE, width=0.62, edgecolor="white")
        _style(a1, "y")
        a1.set_title("各月需求数（条）", color=INK)
        for ser, color, key in (("全口径", BLUE, "订单落实率_全口径%"), ("已审核口径", ORANGE, "订单落实率_已审核口径%")):
            a2.plot(labels, [r[key] for r in body], color=color, linewidth=1.6, marker="o", markersize=3.2,
                    markeredgecolor="white", markeredgewidth=0.6)
        _style(a2, "y")
        a2.set_ylim(0, 105)
        a2.set_title("订单落实率（%）", color=INK)
        _legend(a2, {"全口径": (BLUE, None), "已审核口径": (ORANGE, None)})
        a2.legend_.set_bbox_to_anchor((0.55, 1.0))
        return _finish(fig, None, _cap(caption, note, "近期月份多仍在流程中，落实率偏低属正常"), "trend")
    body = sorted(body, key=lambda r: -(r["订单落实率_全口径%"] or 0))
    labels = [r[group_label] for r in body]
    fig, ax = plt.subplots(figsize=(4.0, 0.95 + 0.33 * len(labels)), dpi=300)
    y = list(range(len(labels)))
    v1 = [r["订单落实率_全口径%"] or 0 for r in body]
    v2 = [r["闭环率_全口径%"] or 0 for r in body]
    ax.barh([i - 0.19 for i in y], v1, height=0.36, color=BLUE, edgecolor="white")
    ax.barh([i + 0.19 for i in y], v2, height=0.36, color=ORANGE, edgecolor="white")
    for i in y:
        ax.text(v1[i] + 1, i - 0.19, f"{v1[i]:.1f}", va="center", fontsize=6.2, color=INK)
        ax.text(v2[i] + 1, i + 0.19, f"{v2[i]:.1f}", va="center", fontsize=6.2, color=INK)
    ax.set_yticks(y, labels)
    ax.tick_params(axis="y", labelcolor=INK)
    ax.invert_yaxis()
    ax.set_xlim(0, 112)
    _style(ax, "x")
    _legend(ax, {"订单落实率": (BLUE, None), "闭环率": (ORANGE, None)})
    return _finish(fig, f"按{group_label}：订单落实率与闭环率（全口径，%）", caption, "funnel_by")


# ---------------------------------------------------------------- 状态
def status_chart(rows: list[dict], group_label: str | None, caption: str,
                 data_as_of: str | None = None) -> str:
    body = [r for r in rows if r.get(group_label or "范围") != "合计"] if group_label else []
    if not group_label or not body:
        r = rows[-1]
        labels = list(r["当前状态"].keys())
        vals = list(r["当前状态"].values())
        colors = [OUTCOME_COLORS[NAME_GROUP[n]] for n in labels]
        fig, ax = plt.subplots(figsize=(4.0, 3.0), dpi=300)
        y = list(range(9))
        ax.barh(y, vals, color=colors, height=0.6, edgecolor="white")
        ax.set_yticks(y, labels)
        ax.tick_params(axis="y", labelcolor=INK)
        ax.invert_yaxis()
        _style(ax, "x")
        vmax = max(vals) or 1
        for i, v in enumerate(vals):
            ax.text(v + vmax * 0.015, i, f"{v}", va="center", fontsize=6.8, color=INK)
        ax.set_xlim(0, vmax * 1.15)
        m = r["结果"]
        _legend(ax, {k: (OUTCOME_COLORS[k], m[k]) for k in OUTCOME_COLORS})
        return _finish(fig, "需求当前状态", caption, "status")
    if group_label == "月份":
        labels, note = _month_labels([r["月份"] for r in body], data_as_of)
        fig, (a1, a2) = plt.subplots(2, 1, figsize=(4.0, 4.0), dpi=300, sharex=True)
        outc = {k: [r["结果"][k] for r in body] for k in OUTCOME_COLORS}
        _stacked_columns(a1, labels, outc, OUTCOME_COLORS)
        a1.set_title("各月需求数，按当前结果", color=INK, pad=14)
        _legend(a1, {k: (OUTCOME_COLORS[k], sum(v)) for k, v in outc.items()})
        aging = {lvl: [sum(a[lvl] for a in r["账龄"].values()) for r in body] for lvl in AGING_COLORS}
        _stacked_columns(a2, labels, aging, AGING_COLORS)
        a2.set_title("进行中需求的账龄（待下单、待挂应付、待申请付款）", color=INK, pad=14)
        _legend(a2, {f"{k}{'≤30天' if k == '在途' else '30–120天' if k == '关注' else '>120天'}":
                     (AGING_COLORS[k], sum(v)) for k, v in aging.items()})
        return _finish(fig, None, _cap(caption, note, "账龄图不含审批中、待付款"), "status_month")
    body = sorted(body, key=lambda r: -sum(sum(a.values()) for a in r["账龄"].values()))
    labels = [r[group_label] for r in body]
    fig, ax = plt.subplots(figsize=(4.0, 0.95 + 0.31 * len(labels)), dpi=300)
    left = [0] * len(body)
    totals = {}
    for lvl, color in AGING_COLORS.items():
        vals = [sum(a[lvl] for a in r["账龄"].values()) for r in body]
        totals[lvl] = sum(vals)
        ax.barh(labels, vals, left=left, color=color, edgecolor="white", linewidth=1.2, height=0.6)
        left = [a + b for a, b in zip(left, vals)]
    for i, r in enumerate(body):
        ax.text(left[i] + max(left) * 0.015, i, f"{left[i]}（停滞 {r['停滞合计']}）", va="center",
                fontsize=6.2, color=INK)
    ax.invert_yaxis()
    ax.tick_params(axis="y", labelcolor=INK)
    ax.set_xlim(0, max(left) * 1.35 or 1)
    _style(ax, "x")
    _legend(ax, {k: (AGING_COLORS[k], v) for k, v in totals.items()})
    return _finish(fig, f"按{group_label}：进行中需求的账龄", caption, "status_by")


# ---------------------------------------------------------------- 金额
def amounts_chart(rows: list[dict], group_label: str | None, caption: str,
                  data_as_of: str | None = None) -> str:
    body = [r for r in rows if r.get(group_label or "范围") != "合计"] if group_label else []
    if not group_label or not body:
        r = rows[-1]
        fig, ax = plt.subplots(figsize=(4.0, 2.3), dpi=300)
        _barh(ax, ["需求预估金额", "订单金额", "实付金额", "其中预付款"],
              [r["需求预估金额"] / 1e4, r["订单金额"] / 1e4, r["实付金额"] / 1e4, r["其中预付款"] / 1e4],
              fmt="{:,.1f}")
        ax.set_xlabel("万元")
        return _finish(fig, "各环节金额（万元）", caption, "amounts")
    labels_key = "月份" if group_label == "月份" else group_label
    if group_label == "月份":
        labels, note = _month_labels([r["月份"] for r in body], data_as_of)
    else:
        body = sorted(body, key=lambda r: -r["需求预估金额"])
        labels, note = [r[labels_key] for r in body], None
    fig, ax = plt.subplots(figsize=(4.0, 0.95 + 0.33 * len(labels)), dpi=300)
    y = list(range(len(labels)))
    v1 = [r["需求预估金额"] / 1e4 for r in body]
    v2 = [r["实付金额"] / 1e4 for r in body]
    ax.barh([i - 0.19 for i in y], v1, height=0.36, color=BLUE, edgecolor="white")
    ax.barh([i + 0.19 for i in y], v2, height=0.36, color=ORANGE, edgecolor="white")
    vmax = max(v1 + [1])
    for i in y:
        ax.text(v1[i] + vmax * 0.015, i - 0.19, f"{v1[i]:,.0f}", va="center", fontsize=6.2, color=INK)
        ax.text(v2[i] + vmax * 0.015, i + 0.19, f"{v2[i]:,.0f}", va="center", fontsize=6.2, color=INK)
    ax.set_yticks(y, labels)
    ax.tick_params(axis="y", labelcolor=INK)
    ax.invert_yaxis()
    ax.set_xlim(0, vmax * 1.2)
    _style(ax, "x")
    _legend(ax, {"需求预估金额": (BLUE, None), "实付金额": (ORANGE, None)})
    return _finish(fig, f"按{group_label}：需求预估金额与实付金额（万元）", _cap(caption, note), "amounts_by")


# ---------------------------------------------------------------- 环节周期（新增）
def cycle_chart(res: dict, caption: str) -> str:
    rows = res["rows"]
    if res.get("group_by"):
        body = [r for r in rows if r[res["group_by"]] != "合计"]
        body = sorted(body, key=lambda r: -(r.get("全程中位天数") or 0))
        fig, ax = plt.subplots(figsize=(4.0, 0.95 + 0.31 * len(body)), dpi=300)
        _barh(ax, [r[res["group_by"]] for r in body], [r.get("全程中位天数") or 0 for r in body],
              fmt="{:.0f} 天")
        ax.set_xlabel("需求审核到付款的中位天数")
        return _finish(fig, f"按{res['group_by']}：全程周期（中位数）", caption, "cycle_by")
    st = rows[-1]["环节"]
    names = [s["环节"] for s in st]
    med = [s["中位天数"] or 0 for s in st]
    p80 = [s["P80天数"] or 0 for s in st]
    fig, ax = plt.subplots(figsize=(4.0, 2.6), dpi=300)
    y = list(range(len(names)))
    ax.barh(y, p80, color="#d6e6f9", height=0.58, edgecolor="white")
    ax.barh(y, med, color=BLUE, height=0.58, edgecolor="white")
    for i in y:
        ax.text(p80[i] + max(p80) * 0.015, i, f"中位 {med[i]:.0f}｜P80 {p80[i]:.0f}", va="center",
                fontsize=6.4, color=INK)
    ax.set_yticks(y, names)
    ax.tick_params(axis="y", labelcolor=INK)
    ax.invert_yaxis()
    ax.set_xlim(0, max(p80 + [1]) * 1.45)
    ax.set_xlabel("天")
    _style(ax, "x")
    _legend(ax, {"中位天数": (BLUE, None), "80% 的单据在此天数内": ("#d6e6f9", None)})
    return _finish(fig, "各环节用时", caption, "cycle")
