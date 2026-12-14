"""项目内所有路径都从这里取，保证从任何工作目录启动都能找到文件。

评测时设置 ASSISTANT_SANDBOX_DIR，工单库、outbox、图表、日志都写进沙盒，不污染演示数据。
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
DATA = ROOT / "data"
WAREHOUSE_DB = DATA / "warehouse.db"
_SB = Path(os.environ["ASSISTANT_SANDBOX_DIR"]) if os.environ.get("ASSISTANT_SANDBOX_DIR") else None
OPS_DB = (_SB / "ops.db") if _SB else DATA / "ops.db"
ERP_MOCK = DATA / "erp_mock"
KB_DOCS = ROOT / "kb" / "docs"
CHARTS = (_SB / "charts") if _SB else ROOT / "outputs" / "charts"
EXPORTS = (_SB / "exports") if _SB else ROOT / "outputs" / "exports"
OUTBOX = (_SB / "outbox") if _SB else ROOT / "outbox"
LOGS = (_SB / "logs") if _SB else ROOT / "logs"
EVAL = ROOT / "eval"
# 差评进测试集候选；评测时写进沙盒，免得评测里的"你刚才说的不对"混进真实候选（12-12 整理时修正）
FEEDBACK_CANDIDATES = (_SB / "feedback_candidates.csv") if _SB else EVAL / "feedback_candidates.csv"

for _p in (CHARTS, EXPORTS, OUTBOX, LOGS) + ((_SB,) if _SB else ()):
    _p.mkdir(parents=True, exist_ok=True)
