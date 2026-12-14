"""模拟 ERP 单据生成器（只用标准库）。

用法（在项目根目录）：
    .venv\\Scripts\\python.exe -m mock_erp.generator --as-of 2026-12-09 --n 1200 --seed 42 --out data\\erp_mock

做法：每条需求先抽"命运"（九分类之一 + 业务类型 + 账龄档 + 是否预付款 + 是否跳过合同 ...），
再按各环节随机间隔天数推出各单据日期；晚于数据截至日的事件一律不生成。
标准答案 _ground_truth.csv 由本文件内部记录的"命运和已生成事件"直接得出，不读生成的 CSV，
也不使用同步层的逻辑。数据全部为模拟，不含任何真实公司、人名、供应商、单号。
"""
import argparse
import csv
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

CLASS_NAMES = {
    1: "暂存未提交", 2: "审批中", 3: "未到订单", 4: "已终止·需求关闭",
    5: "订单执行中·未到应付", 6: "已终止·订单关闭", 7: "已到应付·待申请付款",
    8: "付款申请中", 9: "已闭环·已付款",
}
CLASS_SHARE = {1: .03, 2: .04, 3: .10, 4: .05, 5: .12, 6: .03, 7: .07, 8: .04, 9: .52}
BIZ_SHARE = {"物料类": .50, "服务类": .25, "费用类": .15, "资产类": .10}
COMPANIES = [("华北公司", .40), ("华东公司", .35), ("西北公司", .25)]
DEPTS = [("研发部", .22), ("生产部", .20), ("质量部", .10), ("市场部", .10), ("信息化部", .10),
         ("综合管理部", .10), ("采购部", .08), ("财务部", .10)]
BUCKET_SHARE = {"transit": .45, "watch": .35, "stall": .20}  # 在途 / 关注 / 停滞

# 类型 -> (表名, 单号列, 排序日期列, 前缀)
SPEC = {
    "XQ": ("需求申请单", "单据编号", "申请日期", "XQ"),
    "SQ": ("采购申请单", "单据编号", "申请日期", "SQ"),
    "HT": ("采购合同", "合同编号", "签订日期", "HT"),
    "DD": ("采购订单", "单据编号", "订单日期", "DD"),
    "SL": ("收料通知单", "单据编号", "业务日期", "SL"),
    "RK": ("采购入库单", "单据编号", "业务日期", "RK"),
    "YS": ("采购验收单", "单据编号", "验收日期", "YS"),
    "AP": ("财务应付单", "单据编号", "业务日期", "AP"),
    "FKSQ": ("付款申请单", "单据编号", "申请日期", "FKSQ"),
    "FK": ("付款单", "单据编号", "业务日期", "FK"),
    "ER": ("付款单", "单据编号", "业务日期", "ER"),
}
TABLE_COLS = {
    "需求申请单": ["单据编号", "申请日期", "审核日期", "单据状态", "关闭状态", "需求组织", "需求部门", "申请人", "业务类型", "预估金额"],
    "采购申请单": ["单据编号", "申请日期", "审核日期", "单据状态", "关闭状态", "申请组织", "来源单据编号", "采购员"],
    "采购合同": ["合同编号", "签订日期", "单据状态", "关闭状态", "采购组织", "来源单据编号", "供应商", "合同金额"],
    "采购订单": ["单据编号", "订单日期", "审核日期", "单据状态", "关闭状态", "采购组织", "来源单据编号", "业务类型", "供应商", "价税合计"],
    "收料通知单": ["单据编号", "业务日期", "单据状态", "采购组织"],
    "采购入库单": ["单据编号", "业务日期", "单据状态", "采购组织", "来源单据编号", "核心单据编号"],
    "采购验收单": ["单据编号", "验收日期", "单据状态", "采购组织", "来源单据编号", "核心单据编号"],
    "财务应付单": ["单据编号", "业务日期", "单据状态", "结算组织", "核心单据号", "源单单据编号", "应付金额"],
    "付款申请单": ["单据编号", "申请日期", "单据状态", "申请组织", "核心单据号", "源单编码", "申请金额"],
    "付款单": ["单据编号", "业务日期", "单据状态", "付款状态", "付款组织", "业务类型", "来源系统", "源单编码", "核心单据号", "应付单单号", "实付金额"],
}
TABLE_ORDER = list(TABLE_COLS)


def td(n):
    return timedelta(days=int(n))


def quota(total, weights):
    raw = {k: total * w for k, w in weights.items()}
    base = {k: int(v) for k, v in raw.items()}
    rem = total - sum(base.values())
    for k in sorted(raw, key=lambda k: raw[k] - base[k], reverse=True)[:rem]:
        base[k] += 1
    return base


def split_amount(total, n, rnd):
    if n == 1:
        return [round(total, 2)]
    cuts = sorted(rnd.random() for _ in range(n - 1))
    parts = [b - a for a, b in zip([0] + cuts, cuts + [1])]
    parts = [max(p, 0.1) for p in parts]
    s = sum(parts)
    amts = [round(total * p / s, 2) for p in parts[:-1]]
    amts.append(round(total - sum(amts), 2))
    return amts


class World:
    def __init__(self, as_of, n, seed):
        self.D = as_of
        self.START = date(as_of.year, 1, 2)
        self.n = n
        self.rnd = random.Random(seed)
        self.docs = {k: [] for k in SPEC}
        self.recs = []
        self.standalone = []

    # ---------- 基础 ----------
    def mk(self, t, **row):
        row["_t"] = t
        row["_i"] = len(self.docs[t])
        self.docs[t].append(row)
        return row

    def tri(self, lo, hi, mode=None):
        if mode is None:
            mode = lo + (hi - lo) * 0.35
        return int(round(self.rnd.triangular(lo, hi, mode)))

    def wchoice(self, pairs):
        r = self.rnd.random() * sum(w for _, w in pairs)
        acc = 0
        for k, w in pairs:
            acc += w
            if r <= acc:
                return k
        return pairs[-1][0]

    def supplier(self):
        return "供应商A%03d" % self.rnd.randint(1, 120)

    def est_amount(self, biz):
        mu = {"物料类": 10.0, "服务类": 10.5, "费用类": 8.8, "资产类": 11.0}[biz]
        v = self.rnd.lognormvariate(mu, 0.9)
        return float(max(500, round(v, -2)))

    # ---------- 计划 ----------
    def pre_chain(self, force_ct=None):
        """从需求申请日起算到订单日的各环节偏移天数。"""
        tri, rnd = self.tri, self.rnd
        ra = tri(1, 5, 2)
        pa = tri(0, 4, 1)
        pap = tri(1, 4, 2)
        hasct = (rnd.random() < 0.60) if force_ct is None else force_ct
        ct = tri(3, 20, 8) if hasct else 0
        po = tri(1, 8, 3)
        o = {"ra": ra, "pra": ra + pa, "prp": ra + pa + pap}
        o["ct"] = o["prp"] + ct if hasct else None
        o["po"] = (o["ct"] if hasct else o["prp"]) + po
        return o

    def plan_batches(self, biz, nb, mode):
        """相对订单日的偏移。mode: recv 只到收料/入库/验收；ap 到应付；fpr 到付款申请；pay 到付款单。"""
        tri, rnd = self.tri, self.rnd
        goods = biz in ("物料类", "资产类")
        plan, prev_in, prev_ap = [], 0, 0
        for k in range(nb):
            b = {}
            base = tri(7, 45) if k == 0 else prev_in + tri(5, 30)
            if goods:
                b["recv"] = base
                b["rk"] = base + tri(0, 3, 1)
                inn = b["rk"]
            else:
                b["acc"] = base
                inn = base
            prev_in = inn
            if mode in ("ap", "fpr", "pay"):
                ap = max(inn + tri(1, 15), prev_ap)
                prev_ap = ap
                b["ap"] = ap
                if mode in ("fpr", "pay"):
                    b["fpr"] = ap + tri(1, 10)
                    b["pay"] = b["fpr"] + tri(2, 14)
                    if mode == "pay":
                        b["fk"] = True
                        b["paid"] = True if k == 0 else rnd.random() < 0.78
                    else:
                        b["fk"] = rnd.random() < 0.5
                        b["paid"] = False
            plan.append(b)
        return plan

    def pick_nb(self):
        r = self.rnd.random()
        return 1 if r < .62 else (2 if r < .89 else 3)

    def sample_orders(self, biz, mode, receipts=True, force_recv=False):
        """返回订单计划列表 [{off, plan}]；off 相对第一张订单日。"""
        rnd = self.rnd
        n_orders = 2 if rnd.random() < 0.08 else 1
        res = []
        for k in range(n_orders):
            off = 0 if k == 0 else self.tri(3, 40)
            has_recv = True if mode != "recv" else (receipts if k == 0 else rnd.random() < 0.3)
            plan = self.plan_batches(biz, self.pick_nb(), mode) if has_recv else []
            res.append({"off": off, "plan": plan})
        return res

    def key_offset(self, orders, field):
        """第一张订单第一批的某事件偏移（用于推算可行性）。"""
        return orders[0]["plan"][0][field]

    # ---------- 日期抽样 ----------
    def bucket_date(self, bucket, lo, transit_recent_bias=False):
        D = self.D
        ranges = {"transit": (D - td(30), D - td(1)), "watch": (D - td(120), D - td(31)),
                  "stall": (self.START, D - td(121))}
        a, b = ranges[bucket]
        if bucket == "transit" and transit_recent_bias and self.rnd.random() < 0.75:
            b = D - td(9)
        a = max(a, lo)
        if a > b:
            return None
        return a + td(self.rnd.randint(0, (b - a).days))

    def uniform_apply(self, need, tail=0):
        hi = self.D - td(need + tail)
        if hi < self.START:
            return None
        return self.START + td(self.rnd.randint(0, (hi - self.START).days))

    # ---------- 单据落地 ----------
    def materialize(self, order, odate, plan, biz, comp, amount, ev):
        D = self.D
        shares = split_amount(amount, max(len(plan), 1), self.rnd)
        for b, sh in zip(plan, shares):
            inn, ind = None, None
            if "recv" in b:
                rd = odate + td(b["recv"])
                if rd <= D:
                    sl = self.mk("SL", 业务日期=rd, 单据状态="已审核", 采购组织=comp)
                    rkd = odate + td(b["rk"])
                    if rkd <= D:
                        inn = self.mk("RK", 业务日期=rkd, 单据状态="已审核", 采购组织=comp,
                                      来源单据编号=sl, 核心单据编号=order)
                        ind = rkd
            elif "acc" in b:
                ad = odate + td(b["acc"])
                if ad <= D:
                    inn = self.mk("YS", 验收日期=ad, 单据状态="已审核", 采购组织=comp,
                                  来源单据编号=order, 核心单据编号=order)
                    ind = ad
            if inn is None:
                break
            ev["insacc"].append(ind)
            if "ap" not in b:
                continue
            apd = odate + td(b["ap"])
            if apd > D:
                continue
            ap = self.mk("AP", 业务日期=apd, 单据状态="已审核", 结算组织=comp, 核心单据号=order,
                         源单单据编号=inn, 应付金额=sh)
            ev["ap"].append(apd)
            if "fpr" not in b:
                continue
            fd = odate + td(b["fpr"])
            if fd > D:
                continue
            fpr = self.mk("FKSQ", 申请日期=fd, 单据状态="已审核", 申请组织=comp, 核心单据号=order,
                          源单编码=ap, 申请金额=sh)
            ev["fpr"].append(fd)
            if not b.get("fk"):
                continue
            pd_ = odate + td(b["pay"])
            if pd_ > D:
                continue
            paid = b["paid"]
            self.mk("FK", 业务日期=pd_, 单据状态="已审核" if paid else "已提交",
                    付款状态="已付款" if paid else "未付款", 付款组织=comp, 业务类型="采购付款",
                    来源系统="金蝶", 源单编码=fpr, 核心单据号=order, 应付单单号=ap, 实付金额=sh)
            if paid:
                ev["paid"].append(pd_)

    def prepaid_chain(self, order, odate, comp, amount, paid, ev, gaps):
        D = self.D
        fd = odate + td(gaps[0])
        if fd > D:
            return
        ratio = self.rnd.choice([0.3, 0.5, 1.0])
        amt = round(amount * ratio, 2)
        fpr = self.mk("FKSQ", 申请日期=fd, 单据状态="已审核", 申请组织=comp, 核心单据号=order,
                      源单编码=None, 申请金额=amt)
        ev["fpr"].append(fd)
        if not paid:
            return
        pdt = fd + td(gaps[1])
        if pdt > D:
            return
        self.mk("FK", 业务日期=pdt, 单据状态="已审核", 付款状态="已付款", 付款组织=comp, 业务类型="预付款",
                来源系统="金蝶", 源单编码=fpr, 核心单据号=order, 应付单单号=None, 实付金额=amt)
        ev["paid"].append(pdt)

    # ---------- 一条需求 ----------
    def build_req(self, cls, biz, bucket=None, prepaid=False, prepaid_pending=False, want_recv=False):
        rnd, D, tri = self.rnd, self.D, self.tri
        comp = self.wchoice(COMPANIES)
        dept = self.wchoice(DEPTS)
        est = self.est_amount(biz)
        po_total = round(est * rnd.uniform(0.85, 1.10), 2)
        buyer = "采购员%02d" % rnd.randint(1, 12)
        applicant = "申请人%03d" % rnd.randint(1, 80)
        supplier = self.supplier()
        rec = {"cls": cls, "prepaid": 1 if prepaid else 0, "ev": {"insacc": [], "ap": [], "fpr": [], "paid": []},
               "prs": [], "cts": [], "dds": [], "biz": biz}
        o = None
        upto = "req"          # req / pr / ct / po
        orders = []
        pp_gaps = None
        apply = None

        for _ in range(500):
            upto = "req"
            orders = []
            pp_gaps = None
            if cls in (1, 2):
                apply = self.START + td(rnd.randint(0, (D - self.START).days))
                o = None
                break
            if cls in (3, 4):
                stage = self.wchoice([("none", 40), ("pr", 35), ("ct", 25)]) if cls == 4 else \
                    self.wchoice([("none", 45), ("pr", 30), ("ct", 25)])
                o = self.pre_chain(force_ct=True if stage == "ct" else None)
                if cls == 3:
                    apply = self.bucket_date(bucket, self.START, transit_recent_bias=True)
                else:
                    apply = self.uniform_apply(0, 15)
                if apply is None:
                    continue
                span = (D - apply).days
                stall = 0
                if stage != "none":
                    if cls == 3 and bucket in ("watch", "stall"):
                        stall = rnd.randint(0, max(0, min(span - 40, 90)))
                    elif cls == 4:
                        stall = rnd.randint(0, 30)
                for k in ("pra", "prp", "ct", "po"):
                    if o[k] is not None:
                        o[k] += stall
                if stage == "ct" and not (o["ct"] is not None and o["ct"] <= span):
                    stage = "pr"
                if stage == "pr" and not (o["prp"] <= span):
                    stage = "none"
                if stage == "none":
                    o["ra"] = min(o["ra"], span)
                upto = {"none": "req", "pr": "pr", "ct": "ct"}[stage]
                rec["stop_stage"] = {"none": "需求", "pr": "采购申请", "ct": "合同"}[stage]
                break
            # ---- 有订单的类别 ----
            o = self.pre_chain()
            upto = "po"
            if cls == 5:
                orders = self.sample_orders(biz, "recv", receipts=rnd.random() < 0.45)
                lo = self.START + td(o["po"])
                key = self.bucket_date(bucket, lo)
                if key is None:
                    continue
                apply = key - td(o["po"])
            elif cls == 6:
                want = want_recv
                orders = self.sample_orders(biz, "recv", receipts=want, force_recv=True)
                need = o["po"]
                if want:
                    b0 = orders[0]["plan"][0]
                    need += b0.get("rk", b0.get("acc"))
                apply = self.uniform_apply(need, 3)
            elif cls == 7:
                orders = self.sample_orders(biz, "ap")
                need = o["po"] + orders[0]["plan"][0]["ap"]
                key = self.bucket_date(bucket, self.START + td(need))
                if key is None:
                    continue
                apply = key - td(need)
            elif cls == 8:
                if prepaid_pending:
                    pp_gaps = (tri(3, 20), 0)
                    orders = [{"off": 0, "plan": []}]
                    apply = self.uniform_apply(o["po"] + pp_gaps[0])
                else:
                    orders = self.sample_orders(biz, "fpr")
                    apply = self.uniform_apply(o["po"] + orders[0]["plan"][0]["fpr"])
            elif cls == 9:
                if prepaid:
                    pp_gaps = (tri(3, 20), tri(2, 14))
                    orders = [{"off": 0, "plan": self.plan_batches(biz, 1, "recv") if rnd.random() < 0.4 else []}]
                    apply = self.uniform_apply(o["po"] + sum(pp_gaps))
                else:
                    orders = self.sample_orders(biz, "pay")
                    apply = self.uniform_apply(o["po"] + orders[0]["plan"][0]["pay"])
            if apply is None:
                continue
            break
        else:
            raise RuntimeError("无法为类别 %s 生成可行时间线" % cls)

        # ---------- 落地：需求 / 申请 / 合同 ----------
        xq_status = {1: "暂存", 2: "已提交"}.get(cls, "已审核")
        xq = self.mk("XQ", 申请日期=apply, 审核日期=(apply + td(o["ra"]) if cls >= 3 else None),
                     单据状态=xq_status, 关闭状态="已关闭" if cls == 4 else "正常", 需求组织=comp,
                     需求部门=dept, 申请人=applicant, 业务类型=biz, 预估金额=est)
        rec["xq"] = xq
        rec["comp"] = comp
        pr = ct = None
        if cls >= 3 and upto in ("pr", "ct", "po"):
            pr = self.mk("SQ", 申请日期=apply + td(o["pra"]), 审核日期=apply + td(o["prp"]), 单据状态="已审核",
                         关闭状态="正常", 申请组织=comp, 来源单据编号=xq, 采购员=buyer)
            rec["prs"].append(pr)
            if upto in ("ct", "po") and o["ct"] is not None:
                ct = self.mk("HT", 签订日期=apply + td(o["ct"]), 单据状态="已审核", 关闭状态="正常",
                             采购组织=comp, 来源单据编号=pr, 供应商=supplier, 合同金额=po_total)
                rec["cts"].append(ct)
        if cls == 4:
            # 停在采购申请/合同：这些单据多数没跟着关（反向不一致），少数跟着关
            for d_ in rec["prs"] + rec["cts"]:
                if rnd.random() < 0.4:
                    d_["关闭状态"] = "已关闭"
        if upto != "po":
            return rec

        # ---------- 订单及下游 ----------
        src = ct if ct is not None else pr
        odate0 = apply + td(o["po"])
        amts = split_amount(po_total, len(orders), rnd)
        for k, (od, amt) in enumerate(zip(orders, amts)):
            odate = odate0 + td(od["off"])
            if odate > D:
                continue  # 第二张订单晚于截至日则不生成
            adate = min(odate + td(self.tri(0, 2, 0)), D)
            closed = "已关闭" if cls == 6 else "正常"
            dd = self.mk("DD", 订单日期=odate, 审核日期=adate, 单据状态="已审核", 关闭状态=closed,
                         采购组织=comp, 来源单据编号=src, 业务类型=biz, 供应商=supplier, 价税合计=amt)
            rec["dds"].append(dd)
            if pp_gaps is not None:
                paid = (cls == 9)
                self.prepaid_chain(dd, odate, comp, amt, paid, rec["ev"], pp_gaps)
                if od["plan"]:
                    self.materialize(dd, odate, od["plan"], biz, comp, amt, rec["ev"])
            else:
                self.materialize(dd, odate, od["plan"], biz, comp, amt, rec["ev"])
        return rec

    # ---------- 非需求下推订单 ----------
    def build_standalone(self, kind, idx):
        rnd, D = self.rnd, self.D
        biz = self.wchoice(list(BIZ_SHARE.items()))
        comp = self.wchoice(COMPANIES)
        odate = self.START + td(rnd.randint(0, (D - self.START).days - 40))
        amt = round(self.est_amount(biz) * rnd.uniform(0.9, 1.1), 2)
        sup = self.supplier()
        if kind == "his":
            src = "HIS-%06d" % rnd.randint(100, 99999)
        elif kind == "manual":
            src = None
        else:
            ct = self.mk("HT", 签订日期=odate - td(rnd.randint(2, 15)), 单据状态="已审核", 关闭状态="正常",
                         采购组织=comp, 来源单据编号=None, 供应商=sup, 合同金额=amt)
            src = ct
        closed = "已关闭" if rnd.random() < 0.35 else "正常"
        dd = self.mk("DD", 订单日期=odate, 审核日期=odate + td(1), 单据状态="已审核", 关闭状态=closed,
                     采购组织=comp, 来源单据编号=src, 业务类型=biz, 供应商=sup, 价税合计=amt)
        mode = self.wchoice([("recv", 30), ("ap", 20), ("fpr", 10), ("pay", 40)])
        plan = self.plan_batches(biz, self.pick_nb(), mode)
        ev = {"insacc": [], "ap": [], "fpr": [], "paid": []}
        self.materialize(dd, odate, plan, biz, comp, amt, ev)
        self.standalone.append((kind, dd))

    def build_er(self, k):
        rnd = self.rnd
        self.mk("ER", 业务日期=self.START + td(rnd.randint(0, (self.D - self.START).days)), 单据状态="已审核",
                付款状态="已付款", 付款组织=self.wchoice(COMPANIES), 业务类型="现金取款", 来源系统="出纳",
                源单编码=None, 核心单据号=None, 应付单单号=None, 实付金额=float(rnd.choice([500, 1000, 2000, 3000, 5000])))

    # ---------- 主流程 ----------
    def run(self):
        rnd, n = self.rnd, self.n
        cq = quota(n, CLASS_SHARE)
        classes = [c for c, k in cq.items() for _ in range(k)]
        rnd.shuffle(classes)
        bizq = quota(n, BIZ_SHARE)
        bizs = [b for b, k in bizq.items() for _ in range(k)]
        rnd.shuffle(bizs)
        # 账龄档配额：③⑤⑦
        buckets = {}
        for c in (3, 5, 7):
            bq = quota(cq[c], BUCKET_SHARE)
            lst = [b for b, k in bq.items() for _ in range(k)]
            rnd.shuffle(lst)
            buckets[c] = lst
        n_prepaid = max(1, round(n * 25 / 1200)) if n >= 100 else 0
        n_pending = max(1, round(n * 3 / 1200)) if n >= 100 else 0
        prepaid_left, pending_left = n_prepaid, n_pending
        six_recv_left = round(cq[6] / 3)
        for cls in classes:
            biz = bizs.pop()
            kw = {}
            if cls in buckets:
                kw["bucket"] = buckets[cls].pop()
            if cls == 9 and prepaid_left > 0:
                kw["prepaid"] = True
                prepaid_left -= 1
            if cls == 6 and six_recv_left > 0:
                kw["want_recv"] = True
                six_recv_left -= 1
            if cls == 8 and pending_left > 0:
                kw["prepaid_pending"] = True
                pending_left -= 1
            self.recs.append(self.build_req(cls, biz, **kw))
        rnd.shuffle(self.recs)  # 预付款落在随机位置：classes 本身已随机，此处仅保险
        for kind, k in (("his", 15), ("manual", 10), ("indep", 5)):
            for i in range(k):
                self.build_standalone(kind, i)
        for k in range(20):
            self.build_er(k)
        self.inject_inconsistency()

    def inject_inconsistency(self):
        """有下游却显示已关闭（约 5%）。只改不影响九分类判定的单据。"""
        rnd = self.rnd
        self.flipped = 0
        self.closed_total_docs = 0
        for rec in self.recs:
            cls = rec["cls"]
            cands = []
            if cls >= 5:
                cands.append(rec["xq"])
            for pr in rec["prs"]:
                if rec["cts"] or rec["dds"]:
                    cands.append(pr)
            for ct in rec["cts"]:
                if rec["dds"]:
                    cands.append(ct)
            if cls >= 7:
                cands.extend(rec["dds"])
            for d_ in cands:
                if d_["关闭状态"] == "正常" and rnd.random() < 0.055:
                    d_["关闭状态"] = "已关闭"
                    self.flipped += 1

    # ---------- 编号与输出 ----------
    def number(self):
        year = self.D.year
        for t, (table, nocol, datecol, prefix) in SPEC.items():
            lst = sorted(self.docs[t], key=lambda d_: (d_[datecol], d_["_i"]))
            for seq, d_ in enumerate(lst, 1):
                d_["_no"] = "%s-%d-%05d" % (prefix, year, seq)
                d_[nocol] = d_["_no"]

    @staticmethod
    def fmt(v):
        if v is None:
            return ""
        if isinstance(v, date):
            return v.isoformat()
        if isinstance(v, dict):
            return v["_no"]
        if isinstance(v, float):
            return "%.2f" % v
        return str(v)

    def write_tables(self, out):
        counts = {}
        for table in TABLE_ORDER:
            cols = TABLE_COLS[table]
            rows = []
            for t, (tb, nocol, datecol, prefix) in SPEC.items():
                if tb == table:
                    rows.extend(self.docs[t])
            rows.sort(key=lambda d_: (d_["_t"] != "FK", d_["_no"]))
            with open(out / (table + ".csv"), "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                for d_ in rows:
                    w.writerow([self.fmt(d_.get(c)) for c in cols])
            counts[table] = len(rows)
        return counts

    def truth_rows(self):
        D = self.D
        rows = []
        for rec in self.recs:
            cls, xq, ev = rec["cls"], rec["xq"], rec["ev"]
            key = ""
            if cls == 3:
                key = xq["申请日期"]
            elif cls == 5:
                key = min(d_["订单日期"] for d_ in rec["dds"])
            elif cls == 7:
                key = min(ev["ap"])
            r1 = r2 = 0
            if cls == 3:
                lu = [xq["审核日期"]] + [p["审核日期"] for p in rec["prs"]] + [c["签订日期"] for c in rec["cts"]]
                rec["last_up"] = max(lu)
                r1 = 1 if (D - rec["last_up"]).days >= 7 else 0
                rec["r1_window"] = 1 if 7 <= (D - rec["last_up"]).days <= 30 else 0
            if cls in (5, 6) and ev["insacc"]:
                r2 = 1 if (D - min(ev["insacc"])).days >= 15 else 0
            rows.append({
                "req_no": xq["_no"], "class_code": cls, "class_name": CLASS_NAMES[cls],
                "prepaid": rec["prepaid"], "key_date": key.isoformat() if key else "",
                "r1_candidate": r1, "r2_candidate": r2,
            })
        rows.sort(key=lambda r: r["req_no"])
        return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="模拟 ERP 单据生成器")
    ap.add_argument("--as-of", default="2026-12-09")
    ap.add_argument("--n", type=int, default=1200)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default=str(Path("data") / "erp_mock"))
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    as_of = date.fromisoformat(a.as_of)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    w = World(as_of, a.n, a.seed)
    w.run()
    w.number()
    counts = w.write_tables(out)
    truth = w.truth_rows()
    with open(out / "_ground_truth.csv", "w", encoding="utf-8-sig", newline="") as f:
        cw = csv.DictWriter(f, fieldnames=["req_no", "class_code", "class_name", "prepaid", "key_date",
                                           "r1_candidate", "r2_candidate"])
        cw.writeheader()
        cw.writerows(truth)
    (out / "_meta.json").write_text(json.dumps({"as_of": as_of.isoformat(), "n": a.n, "seed": a.seed},
                                               ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- 概要 ----
    print("as_of =", as_of, " n =", a.n, " seed =", a.seed, " out =", out)
    for t, c in counts.items():
        print("  %-8s %6d" % (t, c))
    downstream = sum(c for t, c in counts.items() if t != "需求申请单")
    print("  下游单据合计 %d" % downstream)
    from collections import Counter
    cc = Counter(r["class_code"] for r in truth)
    for k in range(1, 10):
        print("  类 %d %-14s %5d %5.1f%%" % (k, CLASS_NAMES[k], cc[k], 100 * cc[k] / len(truth)))
    closed_docs = sum(1 for t in ("XQ", "SQ", "HT", "DD") for d_ in w.docs[t])
    print("  关闭状态与实际不一致（有下游却已关闭）%d 张，占带关闭状态单据 %.1f%%" % (w.flipped, 100 * w.flipped / closed_docs))
    print("  预付款 %d  R1(>=7天) %d  其中7-30天 %d  R2 %d" % (
        sum(r["prepaid"] for r in truth), sum(r["r1_candidate"] for r in truth),
        sum(rec.get("r1_window", 0) for rec in w.recs), sum(r["r2_candidate"] for r in truth)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
