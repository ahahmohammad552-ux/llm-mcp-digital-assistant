"""用 MCP 客户端连本项目 server，逐个调用工具做冒烟测试（不需要大模型）。"""
import asyncio, json, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8")
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CALLS = [
    ("whoami", {}), ("get_data_status", {}),
    ("query_funnel", {"chart": True}), ("query_funnel", {"dept": "财务部"}),
    ("query_status", {"chart": False}), ("query_amounts", {"chart": False}),
    ("list_items", {"kind": "停滞", "limit": 2, "export": True}),
    ("explain_metric", {"term": "停滞"}), ("search_kb", {"query": "已审核的应付单还能勾稽发票吗"}),
    ("refresh_data", {}),
]

async def main(role):
    env = {**os.environ, "ASSISTANT_USER": role, "PYTHONIOENCODING": "utf-8"}
    params = StdioServerParameters(command=str(ROOT/".venv/Scripts/python.exe"), args=[str(ROOT/"assistant/server.py")], env=env)
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = (await s.list_tools()).tools
        print(f"[{role}] 工具 {len(tools)} 个：", [t.name for t in tools])
        for name, args in CALLS:
            res = await s.call_tool(name, args)
            kinds = [c.type for c in res.content]
            text = next((c.text for c in res.content if c.type == "text"), "")
            print(f"- {name}{args if args else ''} → {kinds} {text[:150].replace(chr(10),' ')}")

asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "研发部业务同事"))
