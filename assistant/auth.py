"""身份与权限：在工具层强制执行，不依赖提示词。

原型用 config/user.json 模拟当前用户；设置环境变量 ASSISTANT_USER 可切换到
config/users_demo.json 里的预置身份。V1.5 接飞书后，身份改由飞书 open_id 映射。

user.json 只在本进程第一次用到时读一次（D36）：每个试问会话各起一个工具服务，
会话开着时改 user.json，不会把已经开着的会话换成别人；新开会话才用新身份。
"""
import json
import os

from .paths import CONFIG

ROLES = ("业务同事", "部门同事", "负责人")


_PINNED: dict | None = None


def current_user() -> dict:
    global _PINNED
    key = os.environ.get("ASSISTANT_USER", "").strip()
    if key:
        demo = json.loads((CONFIG / "users_demo.json").read_text(encoding="utf-8"))
        if key in demo:
            return demo[key]
    if _PINNED is None:
        _PINNED = json.loads((CONFIG / "user.json").read_text(encoding="utf-8"))
    return dict(_PINNED)


def scope_dept(requested: str | None) -> tuple[str | None, str | None]:
    """返回 (实际使用的部门筛选, 错误信息)。业务同事只能看本部门。"""
    user = current_user()
    if requested in ("", "全部", "所有", "无"):
        requested = None
    if requested and not requested.endswith("部"):
        requested += "部"
    if user.get("role") == "业务同事":
        if requested and requested != user["dept"]:
            return None, (
                f"无权限：你的身份是{user['dept']}的业务同事，只能查看{user['dept']}的数据，"
                f"不能查看{requested}的数据。如确有需要，请联系流程与信息化部的同事。"
            )
        return user["dept"], None
    return requested, None


def can_publish() -> bool:
    return current_user().get("role") in ("部门同事", "负责人")


def capabilities() -> list[str]:
    user = current_user()
    caps = ["查询业务数据（按月报口径）", "解释统计口径", "查询系统操作知识库",
            "登记需求或问题、转人工，给已有工单补充信息", "反馈回答质量"]
    if user.get("role") == "业务同事":
        caps[0] += f"，仅限{user['dept']}"
    else:
        caps[0] += "，全部部门"
        caps.append("发布部门通知（需预览确认）")
        caps.append("处理工单：查看我负责的工单、转交给其他老师、标记完成（申请人会收到通知）")
    return caps
