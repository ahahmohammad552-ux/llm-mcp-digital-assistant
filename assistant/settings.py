"""运行开关（环境变量）：
  ASSISTANT_DEMO=1    演示模式：回答、图表、数据状态里不出现“模拟数据”“mock”等技术字样。
                      仅改变展示措辞；项目本身始终是模拟数据上的原型，对外介绍时须说明。
  ASSISTANT_FREEZE=1  冻结数据：不自动推进模拟数据的日期（评测时用，保证可复现）。
"""
import os

DEMO = os.environ.get("ASSISTANT_DEMO", "") == "1"
FREEZE = os.environ.get("ASSISTANT_FREEZE", "") == "1"
INLINE_CHART = os.environ.get("ASSISTANT_INLINE_CHART", "") == "1"  # 附带对话内可交互图表（HTML）
