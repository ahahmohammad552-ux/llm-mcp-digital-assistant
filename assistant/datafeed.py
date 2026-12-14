"""让模拟数据“活”起来：把模拟 ERP 的数据截至日推进到目标日期，再同步到数仓。

- 服务启动时：补齐到“昨天”，模拟每天夜里的自动同步（T+1）。
- 现查（refresh_data 确认后）：推进到“今天”，模拟拉取当天最新单据。
真实接入金蝶后，这一层换成 sync 的 KingdeeWebApiSource，按修改日期增量拉取。
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import time

from .paths import ERP_MOCK, WAREHOUSE_DB, DATA
from .settings import FREEZE

LOCK = DATA / ".feed.lock"


def current_as_of() -> dt.date:
    meta = json.loads((ERP_MOCK / "_meta.json").read_text(encoding="utf-8"))
    return dt.date.fromisoformat(meta["as_of"])


def catch_up(target: dt.date, force_sync: bool = False) -> dict:
    """推进到 target 日期并同步；返回推进的天数。FREEZE 时只同步不推进。"""
    from mock_erp.simulate_day import simulate
    from sync.run_sync import run_sync

    # 简单文件锁，避免两个进程同时改模拟数据
    for _ in range(50):
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            if time.time() - LOCK.stat().st_mtime > 120:
                LOCK.unlink(missing_ok=True)
            time.sleep(0.2)
    try:
        days = 0
        with contextlib.redirect_stdout(io.StringIO()):
            if not FREEZE:
                while current_as_of() < target and days < 60:
                    simulate(ERP_MOCK)
                    days += 1
            if days or force_sync or not WAREHOUSE_DB.exists():
                run_sync(db_path=str(WAREHOUSE_DB), verbose=False)
        return {"advanced_days": days, "as_of": current_as_of().isoformat()}
    finally:
        LOCK.unlink(missing_ok=True)


def daily_sync() -> dict:
    """补齐到昨天；如果有新的一天同步进来，接着按到期规则私信提醒责任人（reminders/remind.py）。"""
    res = catch_up(dt.date.today() - dt.timedelta(days=1))
    if res["advanced_days"] and not FREEZE:
        try:
            import sys
            from pathlib import Path
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
            from reminders.remind import run
            with contextlib.redirect_stdout(io.StringIO()):
                res["reminders"] = run()
        except Exception as e:  # 提醒失败不影响问答
            res["reminders_error"] = str(e)
    return res


def refresh_now() -> dict:
    return catch_up(dt.date.today(), force_sync=True)
