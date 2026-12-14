"""演示重置：每轮试问前、每次对外演示前运行一次，避免上一轮留下的工单干扰。

做三件事，都是先存档再清空，不丢数据：
1. 把 data/ops.db 复制一份到 data/_archive/<时间>/，再清空其中的工单、草稿、转交记录、反馈和通知；
   到期提醒的发送记录保留，免得第二天把提醒重发一遍；
2. 把 outbox/ 里的私信和通知文件挪到同一个存档文件夹；
3. 把演示身份改回研发部业务同事（config/user.json）。

用法：在项目根目录运行  .venv\\Scripts\\python.exe demo\\reset_demo.py
要找回上一轮的工单，把存档里的 ops.db 拷回 data/ 覆盖即可。
业务数据（data/warehouse.db 等）不受影响。
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA, OUTBOX, CONFIG = ROOT / "data", ROOT / "outbox", ROOT / "config"
DEFAULT_USER = {"name": "演示用户A", "dept": "研发部", "role": "业务同事"}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    arch = DATA / "_archive" / stamp
    moved = []
    ops = DATA / "ops.db"
    if ops.exists():
        arch.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(ops), str(arch / "ops.db"))
        con = sqlite3.connect(ops)
        have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        n = 0
        for t in ("tickets", "ticket_drafts", "ticket_log", "feedback", "notices"):
            if t in have:
                n += con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] if t == "tickets" else 0
                con.execute(f"DELETE FROM {t}")
        con.commit(); con.close()
        moved.append(f"工单库备份，已清空 {n} 张工单及草稿、反馈、通知")
    files = [f for f in OUTBOX.glob("*") if f.is_file()] if OUTBOX.exists() else []
    if files:
        (arch / "outbox").mkdir(parents=True, exist_ok=True)
        for f in files:
            shutil.move(str(f), str(arch / "outbox" / f.name))
        moved.append(f"outbox 里 {len(files)} 个文件")
    (CONFIG / "user.json").write_text(json.dumps(DEFAULT_USER, ensure_ascii=False), encoding="utf-8")
    print("已重置演示环境。")
    print("  存档：" + (f"{arch}（{'、'.join(moved)}）" if moved else "没有需要挪走的内容"))
    print("  身份：研发部业务同事（演示用户A）")
    print("  请用 demo 文件夹新开一个会话再试问。")


if __name__ == "__main__":
    main()
