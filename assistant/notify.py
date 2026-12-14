"""推送：群消息配置了飞书群机器人 webhook 就发飞书；私信配置了飞书自建应用就发飞书；都没配置时写进 outbox/ 供演示。

环境变量（由用户自己设置，不写进文件）：
  FEISHU_WEBHOOK     飞书群"自定义机器人"的 webhook 地址（群消息：部门通知）
  FEISHU_SECRET      可选，机器人开启"签名校验"时的密钥
  FEISHU_APP_ID      飞书自建应用（机器人）的 App ID（私信：工单通知、到期提醒，V1.5）
  FEISHU_APP_SECRET  对应的 App Secret
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import time
import urllib.request

from .paths import OUTBOX


def _sign(secret: str) -> tuple[str, str]:
    ts = str(int(time.time()))
    string_to_sign = f"{ts}\n{secret}"
    code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return ts, base64.b64encode(code).decode("utf-8")


def send(title: str, text: str, kind: str = "通知") -> dict:
    hook = os.environ.get("FEISHU_WEBHOOK", "").strip()
    full = f"【{title}】\n{text}"
    if hook:
        body = {"msg_type": "text", "content": {"text": full}}
        secret = os.environ.get("FEISHU_SECRET", "").strip()
        if secret:
            body["timestamp"], body["sign"] = _sign(secret)
        req = urllib.request.Request(hook, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                resp = json.loads(r.read().decode("utf-8") or "{}")
            ok = resp.get("code", resp.get("StatusCode", 0)) == 0
            return {"channel": "飞书群", "ok": ok, "detail": resp.get("msg", "")}
        except Exception as e:  # 网络异常时退回 outbox，保证不丢
            fallback = _to_outbox(title, full, kind)
            return {"channel": "outbox", "ok": False, "detail": f"飞书发送失败：{e}", "file": fallback}
    return {"channel": "outbox", "ok": True, "detail": "未配置 FEISHU_WEBHOOK，已写入本地 outbox 供演示",
            "file": _to_outbox(title, full, kind)}


def _to_outbox(title: str, text: str, kind: str) -> str:
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title)[:30]
    path = OUTBOX / f"{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}_{kind}_{safe}.md"
    path.write_text(text + "\n", encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------- 私信（D18：工单只单独通知老师，不打扰部门群）
APPLINK = "https://applink.feishu.cn/client/chat/open?openId={open_id}"  # 【未核实】飞书 AppLink：打开与某人的单聊


def chat_link(open_id: str) -> str:
    return APPLINK.format(open_id=open_id) if open_id else ""


def _tenant_token(app_id: str, secret: str) -> str:
    req = urllib.request.Request("https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
                                 data=json.dumps({"app_id": app_id, "app_secret": secret}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))["tenant_access_token"]


def send_private(person: dict, title: str, text: str, kind: str = "私信") -> dict:
    """给某位老师发飞书私信。配置了自建应用且 open_id 为真实值时调用飞书接口；否则写 outbox 供演示。"""
    app_id, secret = os.environ.get("FEISHU_APP_ID", ""), os.environ.get("FEISHU_APP_SECRET", "")
    oid = person.get("open_id", "")
    full = f"【{title}】\n{text}"
    if app_id and secret and oid and not oid.startswith("ou_demo"):
        try:
            token = _tenant_token(app_id, secret)
            body = {"receive_id": oid, "msg_type": "text", "content": json.dumps({"text": full}, ensure_ascii=False)}
            req = urllib.request.Request("https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=open_id",
                                         data=json.dumps(body).encode("utf-8"),
                                         headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=10) as r:
                resp = json.loads(r.read().decode("utf-8") or "{}")
            return {"channel": f"飞书私信·{person['name']}", "ok": resp.get("code") == 0, "detail": resp.get("msg", "")}
        except Exception as e:
            return {"channel": "outbox", "ok": False, "detail": f"飞书私信失败：{e}",
                    "file": _to_outbox(f"私信{person['name']}_{title}", full, kind)}
    return {"channel": f"飞书私信·{person['name']}", "ok": True, "detail": "演示：未配置飞书应用，私信内容写入 outbox",
            "file": _to_outbox(f"私信{person['name']}_{title}", full, kind)}
