"""按本文件夹当前所在位置，生成 MCP 配置（迁移后运行一次即可）。

- .mcp.json：在项目根目录打开 Claude Code 做开发时用；也可以把其中 mcpServers 一段粘进 Claude Desktop 的配置。
- demo/.mcp.json：试问和演示用，打开演示模式和对话内图表。
- harness_mcp.yml：接 DeepSeek Harness 用的配置片段，并进桌面版的
  %USERPROFILE%\\.dsh\\profiles\\desktop\\cordis.patch.yml。12-13 按安装版自带的用户文档核实过，见 文档/07_迁移指南.md 第 2 节。

用法（在项目根目录）：
    .\\.venv\\Scripts\\python.exe scripts\\setup_mcp.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
SERVER = ROOT / "assistant" / "server.py"


def write(path: Path, extra_env: dict) -> None:
    cfg = {"mcpServers": {"dept-assistant": {
        "command": str(PY), "args": [str(SERVER)],
        "env": {"PYTHONIOENCODING": "utf-8", **extra_env}}}}
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入 {path}")


def write_harness(path: Path) -> None:
    """单引号里的反斜杠在 YAML 里原样保留，适合 Windows 路径。"""
    q = lambda p: "'" + str(p).replace("'", "''") + "'"
    text = (
        "# 数字化智能助手 · 接 DeepSeek Harness 的 MCP 配置片段（由 scripts/setup_mcp.py 生成）\n"
        "# 先备份，再并进桌面版的 %USERPROFILE%\\.dsh\\profiles\\desktop\\cordis.patch.yml，然后重启 Harness。\n"
        "# 演示模式：画面不出现“模拟数据”；不需要时删掉 ASSISTANT_DEMO 一行。\n"
        "- insert:\n"
        "    - id: mcp-digital-assistant\n"
        "      name: '@deepseek-ai/dsh-mcp-client'\n"
        "      config:\n"
        "        serverName: digital-assistant\n"
        "        transport: stdio\n"
        f"        command: {q(PY)}\n"
        f"        args: [{q(SERVER)}]\n"
        f"        cwd: {q(ROOT)}\n"
        "        env:\n"
        "          PYTHONIOENCODING: 'utf-8'\n"
        "          ASSISTANT_DEMO: '1'\n"
        "        toolCallTimeoutMs: 60000\n")
    path.write_text(text, encoding="utf-8")
    print(f"已写入 {path}")


if __name__ == "__main__":
    if not PY.exists():
        print(f"还没有虚拟环境：{PY}\n先按 README 的“快速开始”第 1 步建好 .venv，再运行本脚本。")
        sys.exit(1)
    write(ROOT / ".mcp.json", {})
    write(ROOT / "demo" / ".mcp.json", {"ASSISTANT_DEMO": "1", "ASSISTANT_INLINE_CHART": "1"})
    write_harness(ROOT / "harness_mcp.yml")
    if any(ord(c) > 127 for c in str(ROOT)):
        print("提示：项目路径里有中文。Claude 用起来没问题；接 Harness 时如果连不上，先把项目放到纯英文路径，比如 D:\\dsh_assistant，再运行一次本脚本。")
