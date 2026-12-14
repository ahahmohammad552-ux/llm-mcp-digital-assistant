"""数据源适配器：同步层只认"10 类单据表"这个接口。

  MockCsvSource(folder).load()  -> {表名: DataFrame}
  KingdeeWebApiSource(...)      -> V1.5，只留接口

每个适配器还提供 describe()，返回 {"source": 来源名, "data_as_of": 'YYYY-MM-DD'}。
"""
import json
from datetime import date
from pathlib import Path

import pandas as pd

TABLE_NAMES = [
    "需求申请单", "采购申请单", "采购合同", "采购订单", "收料通知单",
    "采购入库单", "采购验收单", "财务应付单", "付款申请单", "付款单",
]


class MockCsvSource:
    """读取 mock_erp.generator 写出的 10 张 CSV（UTF-8 with BOM，中文列名）。全部按文本读入。"""

    name = "mock_csv"

    def __init__(self, folder):
        self.folder = Path(folder)

    def load(self):
        tables = {}
        for t in TABLE_NAMES:
            path = self.folder / (t + ".csv")
            if not path.exists():
                raise FileNotFoundError("缺少数据表：%s" % path)
            tables[t] = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        return tables

    def describe(self):
        meta_path = self.folder / "_meta.json"
        if not meta_path.exists():
            raise FileNotFoundError("缺少 %s，无法确定数据截至日" % meta_path)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return {"source": "mock_csv:%s" % self.folder.as_posix(), "data_as_of": meta["as_of"]}


class KingdeeWebApiSource:
    """金蝶云星空 WebAPI 数据源（V1.5，本版本只留接口，不实现）。

    计划做法：
      * 通过金蝶云星空 WebAPI 的"单据查询"接口，按表单 ID 和字段清单分页拉取 10 类单据，
        字段取月度复算 SOP 列出的必含列（与 MockCsvSource 的中文列名对齐）；
      * 按修改日期做增量拉取；每日 2:00 同步一次，"现查"走同一个适配器、只拉增量；
      * 授权：由信息化部管理员在"第三方系统登录授权"里新建应用，生成应用 ID 和密钥，
        绑定一个只读集成用户；密钥只放服务器环境变量，不写进代码或文件；
      * 兜底：IT 不开放接口时，用 RPA 定时导出 CSV，接到 MockCsvSource 同一格式上。
    各单据的表单 ID、SDK 用法、认证方式以金蝶开放平台官方文档为准（未核实）。
    """

    name = "kingdee_webapi"

    def __init__(self, base_url=None, app_id=None, app_secret_env="KINGDEE_APP_SECRET", db_id=None):
        self.base_url = base_url
        self.app_id = app_id
        self.app_secret_env = app_secret_env
        self.db_id = db_id

    def load(self):
        raise NotImplementedError("KingdeeWebApiSource 为 V1.5 接口占位，尚未实现")

    def describe(self):
        # 真实数据源的数据截至日 = 同步当天
        return {"source": "kingdee_webapi", "data_as_of": date.today().isoformat()}
