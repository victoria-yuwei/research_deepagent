# -*- coding: utf-8 -*-
"""
长期记忆示例：让 Agent 拥有跨对话的记忆
=========================================

对应章节《长期记忆 — 让 Agent 拥有跨对话的记忆》，演示：

1. 短期记忆：Checkpointer（同一 thread_id 内有效，换线程即隔离）
2. 长期记忆：CompositeBackend + StoreBackend，把 /memories/ 路由到持久化 Store
3. 跨对话访问完整闭环：初始化 → 约定写入 → 校验 Store → 新线程读取
4. 从应用代码预填记忆文件与 Skill（store.put + create_file_data）
5. 生产环境升级路径：InMemoryStore → PostgresStore（见文件末尾注释）

依赖：
    pip install deepagents==0.7.10 langgraph langchain
    # 生产环境持久化另需：pip install langgraph-checkpoint-postgres

运行前请配置好支持工具调用的聊天模型（见下方 build_model()）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from uuid import uuid4

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, StateBackend, StoreBackend
from deepagents.backends.utils import create_file_data
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore


# ---------------------------------------------------------------------------
# 0. 模型与上下文
# ---------------------------------------------------------------------------

def build_model():
    """返回一个支持工具调用的聊天模型。

    按你实际使用的厂商修改，例如：
        from langchain.chat_models import init_chat_model
        return init_chat_model("google_genai:gemini-3.5-flash")
        return init_chat_model("openai:gpt-4o-mini")
    也可以通过环境变量切换，确保对应 API Key 已配置。
    """
    from langchain.chat_models import init_chat_model

    return init_chat_model(os.environ.get("CHAT_MODEL", "openai:Qwen/Qwen2.5-7B-Instruct"))


@dataclass
class UserContext:
    """本地运行时上下文：身份由可信认证层提供，不信任用户随意提交的 user_id。"""

    user_id: str


# ---------------------------------------------------------------------------
# 1. 短期记忆演示（Checkpointer，同一 thread_id 内有效）
# ---------------------------------------------------------------------------

def demo_short_term_memory(model) -> None:
    """同一个 thread_id 内 Agent 记得之前的对话；换 thread_id 则完全隔离。"""
    agent = create_deep_agent(model=model, checkpointer=InMemorySaver())

    config1 = {"configurable": {"thread_id": "conversation-001"}}
    agent.invoke({"messages": [{"role": "user", "content": "我叫张三"}]}, config=config1)
    r = agent.invoke({"messages": [{"role": "user", "content": "我叫什么名字？"}]}, config=config1)
    print("[短期记忆] 同线程：", r["messages"][-1].content)  # 能答出"张三"

    config2 = {"configurable": {"thread_id": "conversation-002"}}
    r = agent.invoke({"messages": [{"role": "user", "content": "我叫什么名字？"}]}, config=config2)
    print("[短期记忆] 新线程：", r["messages"][-1].content)  # 不知道你是谁


# ---------------------------------------------------------------------------
# 2. 长期记忆演示（跨对话访问完整闭环）
# ---------------------------------------------------------------------------

def demo_long_term_memory(model) -> None:
    """初始化 → 约定写入 → 校验 Store → 新线程读取。"""
    # 跨线程必须复用同一个 Store；InMemoryStore 只在当前进程内有效。
    store = InMemoryStore()
    user = UserContext(user_id="user-123")
    namespace = (user.user_id, "memories")
    memory_path = "/memories/preferences.md"

    # 第一步：初始化。CompositeBackend 会去掉 /memories/ 路由前缀，
    # 所以 Store key 是 "/preferences.md"（Agent 可见路径是 /memories/preferences.md）。
    # 已有 Store 应先检查文件是否存在，避免覆盖旧偏好。
    store.put(namespace, "/preferences.md", create_file_data("# 用户偏好\n暂无记录。"))

    agent = create_deep_agent(
        model=model,
        context_schema=UserContext,
        store=store,  # 本地 Python 运行时必须显式传入；仅配置 StoreBackend 不会创建存储
        checkpointer=InMemorySaver(),
        backend=CompositeBackend(
            default=StateBackend(),  # 默认：线程内短期记忆，新线程看不到
            routes={
                # /memories/ 前缀路由到持久化 Store，namespace 按 user_id 隔离
                "/memories/": StoreBackend(
                    namespace=lambda rt: (rt.context.user_id, "memories"),
                ),
            },
        ),
        memory=[memory_path],  # 启动时加载已有记忆文件（缺失文件会被跳过，不会自动创建）
        system_prompt=(
            f"当用户明确要求记住偏好时，先读取 {memory_path}，再用 edit_file 更新它。"
            "逐字保存用户给出的偏好条目，保留其他已有偏好，不要另建偏好文件。"
            "只有工具写入成功后，才告知用户已记住。"
        ),
    )

    # 第二步：对话 1 —— 保存用户偏好
    agent.invoke(
        {"messages": [{"role": "user", "content": "记住我的偏好：代码注释用中文，变量名用英文"}]},
        context=user,
        config={"configurable": {"thread_id": str(uuid4())}},
    )

    # 第三步：从 Store 核对写入结果，不能只看模型是否回复"已记住"。
    saved = store.get(namespace, "/preferences.md")
    assert saved is not None, "偏好文件未保存，请检查工具调用"
    content = saved.value["content"]
    print("[长期记忆] 保存后的偏好：", content)
    assert "代码注释用中文" in content and "变量名用英文" in content, (
        "偏好未按约定写入，请检查 trace 中 read_file / edit_file 的调用和返回值"
    )

    # 第四步：对话 2（全新 thread_id！）—— 读取之前保存的偏好
    result = agent.invoke(
        {"messages": [{"role": "user", "content": "帮我写一个排序函数"}]},
        context=user,
        config={"configurable": {"thread_id": str(uuid4())}},
    )
    print("[长期记忆] 新对话的回答：", result["messages"][-1].content)
    # 进一步验证：在模型调用的 trace 中检查系统提示词是否包含
    # /memories/preferences.md 及已保存的偏好，再观察回答是否遵循偏好。


# ---------------------------------------------------------------------------
# 3. 从应用代码预填记忆与 Skill（外部写入）
# ---------------------------------------------------------------------------

def build_prefilled_backend(store: InMemoryStore) -> CompositeBackend:
    """两条路由使用不同 namespace，避免相同相对 key 互相覆盖。

    注意 Store key 与 Agent 可见路径的对应关系：
      挂载在 routes={"/memories/": ...} 下时，key 是去掉前缀的相对路径，
      框架在返回结果时会补回前缀；多写一层会得到 /memories/memories/... 的错误路径。
    """
    memory_namespace = ("my-agent", "memories")
    skill_namespace = ("my-agent", "skills")

    backend = CompositeBackend(
        default=StateBackend(),
        routes={
            "/memories/": StoreBackend(namespace=lambda _rt: memory_namespace),
            "/skills/": StoreBackend(namespace=lambda _rt: skill_namespace),
        },
    )

    # 预填 Agent 级记忆：Agent 可见路径 /memories/AGENTS.md
    store.put(
        memory_namespace,
        "/AGENTS.md",
        create_file_data("""## Response style
- Keep responses concise
- Use code examples where possible
"""),
    )

    # 预填一个 Skill：Agent 可见路径 /skills/langgraph-docs/SKILL.md
    store.put(
        skill_namespace,
        "/langgraph-docs/SKILL.md",
        create_file_data("""---
name: langgraph-docs
description: Fetch relevant LangGraph documentation to provide accurate guidance.
---

# langgraph-docs

Use the fetch_url tool to read https://docs.langchain.com/llms.txt, then fetch relevant pages.
"""),
    )
    return backend


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    model = build_model()

    print("=== 1. 短期记忆（Checkpointer，thread 级隔离）===")
    demo_short_term_memory(model)

    print("\n=== 2. 长期记忆（CompositeBackend + Store，跨对话）===")
    demo_long_term_memory(model)

    print("\n=== 3. 预填记忆与 Skill（外部写入）===")
    store = InMemoryStore()
    backend = build_prefilled_backend(store)
    agent = create_deep_agent(
        model=model,
        store=store,
        backend=backend,
        memory=["/memories/AGENTS.md"],  # 加载记忆文件内容
        skills=["/skills/"],             # 注入 Skill 元数据，正文按需读取
    )
    print("预填完成，Agent 已挂载 /memories/AGENTS.md 与 /skills/ 下的 Skill。")


# ---------------------------------------------------------------------------
# 附：生产环境升级路径（InMemoryStore → PostgresStore）
# ---------------------------------------------------------------------------
# pip install langgraph-checkpoint-postgres
#
# import os
# from langgraph.store.postgres import PostgresStore
#
# with PostgresStore.from_conn_string(os.environ["DATABASE_URL"]) as store:
#     store.setup()  # 首次连接该数据库时调用，创建所需表结构
#     agent = create_deep_agent(
#         model=model,
#         context_schema=UserContext,
#         memory=["/memories/preferences.md"],
#         store=store,
#         backend=CompositeBackend(
#             default=StateBackend(),
#             routes={"/memories/": StoreBackend(
#                 namespace=lambda rt: (rt.context.user_id, "memories"))},
#         ),
#     )
#
# Web 服务或常驻进程：在应用启动生命周期中初始化 Store，关闭时统一释放连接。
# 通过 LangSmith / LangGraph Server 部署时，省略 store 参数，平台自动提供持久化存储。
#
# 安全提示：
# - 身份必须由可信认证层提供，不要信任用户提交的 user_id；
# - 生产环境不要把缺失身份的用户统一落到默认 namespace；
# - 组织级共享记忆（/policies/ 等）应只读，由应用代码写入，防止提示注入；
# - 并发写入同一文件存在 last-write-wins 冲突，可按主题拆文件、
#   追加日志 + 后台整合，或对敏感路径加 Human-in-the-Loop 审批。
