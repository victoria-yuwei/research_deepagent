# -*- coding: utf-8 -*-
"""
Human-in-the-Loop 示例：构建安全的人机协作流程
================================================

对应第 9 章《Human-in-the-Loop — 构建安全的人机协作流程》，演示：

1. interrupt_on 基础：敏感工具调用前暂停，approve 批准执行
2. edit 决策：修改工具参数后再执行
3. reject 决策：拒绝执行并把原因反馈给 Agent
4. respond 决策：ask_user 工具，由人类直接提供工具结果
5. 批量工具调用：多个中断打包，决策按顺序一一对应
6. 条件中断：when 谓词只拦截真正危险的调用
7. 自定义 Middleware + 底层 interrupt()：发布前统一审稿（不对应单个工具）

依赖（本章以 deepagents==0.7.15、langchain==1.4.3、langgraph==1.2.13 核对）：
    pip install "deepagents>=0.7.15" "langchain>=1.4.3" "langgraph>=1.2.13" langchain-openai

运行前配置硅基流动 API Key：
    export SILICONFLOW_API_KEY="sk-..."
    export MODEL_NAME="zai-org/GLM-5.2"   # 可选，换成你端点上可用的模型
"""

from __future__ import annotations

import os
import uuid

from langchain_openai import ChatOpenAI
from langchain.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from deepagents import create_deep_agent


# ---------------------------------------------------------------------------
# 0. 模型与演示工具（只返回演示文本，不真实删文件、发邮件）
# ---------------------------------------------------------------------------

def build_model() -> ChatOpenAI:
    return ChatOpenAI(
        model=os.environ.get("MODEL_NAME", "zai-org/GLM-5.2"),
        api_key=os.environ["SILICONFLOW_API_KEY"],
        base_url="https://api.siliconflow.cn/v1",
    )


@tool
def delete_file(path: str) -> str:
    """删除指定文件。"""
    return f"已删除 {path}"


@tool
def read_demo_file(path: str) -> str:
    """读取文件内容。"""
    return f"{path} 的内容..."


@tool
def send_email(to: str, subject: str, body: str) -> str:
    """发送邮件。"""
    return f"邮件已发送至 {to}"


@tool
def ask_user(question: str) -> str:
    """向用户提问；真实回答由 HITL 的 respond 决策提供。"""
    return "等待用户回答"


# ---------------------------------------------------------------------------
# 通用辅助：展示中断内容 / 动态生成决策
# ---------------------------------------------------------------------------

def show_interrupts(result) -> list[dict]:
    """打印中断里的 action_requests，返回待决策列表。

    字段名说明：Deep Agents 文档常用 action_request["args"]，
    LangChain 标准 HumanInTheLoopMiddleware 展示的是 ["arguments"]，
    这里兼容两种入口。
    """
    interrupt_value = result.interrupts[0].value
    action_requests = interrupt_value["action_requests"]
    review_configs = interrupt_value["review_configs"]
    config_map = {cfg["action_name"]: cfg for cfg in review_configs}

    for i, action in enumerate(action_requests):
        args = action.get("arguments", action.get("args", {}))
        allowed = config_map[action["name"]]["allowed_decisions"]
        print(f"  [{i}] 工具: {action['name']}")
        print(f"      参数: {args}")
        print(f"      可选决策: {allowed}")
    return action_requests


def final_text(result) -> str:
    return result.value["messages"][-1].content


# 小模型容易跳过工具调用、凭空回答"文件不存在"，
# 用 system_prompt 明确要求：涉及文件/邮件操作时必须调用工具，执行结果以工具返回为准。
TOOL_USE_PROMPT = (
    "涉及文件或邮件的操作必须调用相应工具执行，不要凭空回答。"
    "工具返回的结果就是真实执行结果，不要自行判断文件是否存在。"
)


def auto_decisions(action_requests: list[dict]) -> list[dict]:
    """按实际发生的 action_requests 动态生成决策（生产代码的推荐写法）。

    教程强调：decisions 必须与 action_requests 数量、顺序一一对应。
    写死决策列表在模型少调用/多调用工具时会直接报
    "Number of human decisions does not match number of hanging tool calls"。
    这里演示一个简单策略：删除/读取类 approve，发送类 reject。
    """
    decisions = []
    for action in action_requests:
        if action["name"].startswith("send_"):
            decisions.append({
                "type": "reject",
                "message": "用户拒绝发送。不要重试这次发送动作。",
            })
        else:
            decisions.append({"type": "approve"})
    return decisions


# ---------------------------------------------------------------------------
# 1. 基础审批：approve
# ---------------------------------------------------------------------------

def demo_approve(model) -> None:
    print("\n=== 1. 基础审批（approve：批准删除）===")
    agent = create_deep_agent(
        model=model,
        tools=[delete_file, read_demo_file, send_email],
        system_prompt=TOOL_USE_PROMPT,
        interrupt_on={
            "delete_file": {"allowed_decisions": ["approve", "edit", "reject"]},
            "read_demo_file": False,  # 低风险只读，不中断
            "send_email": {"allowed_decisions": ["approve", "reject"]},
        },
        checkpointer=MemorySaver(),  # HITL 的必要条件：没有 Checkpointer 无法恢复
    )
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    result = agent.invoke(
        {"messages": [{"role": "user", "content": "删除 temp.txt 文件"}]},
        config=config,
        version="v2",
    )
    if result.interrupts:
        show_interrupts(result)
        # 用户决策：批准。decisions 与 action_requests 数量、顺序一一对应
        result = agent.invoke(
            Command(resume={"decisions": [{"type": "approve"}]}),
            config=config,  # 必须用同一个 thread_id 恢复
            version="v2",
        )
    print("最终结果：", final_text(result))


# ---------------------------------------------------------------------------
# 2. edit：修改参数后执行
# ---------------------------------------------------------------------------

def demo_edit(model) -> None:
    print("\n=== 2. edit 决策（修改收件人后再发送）===")
    agent = create_deep_agent(
        model=model,
        tools=[send_email],
        system_prompt=TOOL_USE_PROMPT,
        interrupt_on={
            # 注意：要允许 edit 必须在这里声明；只配 approve/reject 的 Agent 不能提交 edit
            "send_email": {"allowed_decisions": ["approve", "edit", "reject"]},
        },
        checkpointer=MemorySaver(),
    )
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    result = agent.invoke(
        {"messages": [{"role": "user", "content": "给 all@example.com 发一封主题为「通知」的邮件，正文写「明天下午三点例会」"}]},
        config=config,
        version="v2",
    )
    if result.interrupts:
        action_requests = show_interrupts(result)
        action = action_requests[0]
        original = dict(action.get("arguments", action.get("args", {})))
        # 用户决定把收件人从 all@example.com 改为 team@example.com，其余参数保留
        original["to"] = "team@example.com"
        decisions = [{
            "type": "edit",
            "edited_action": {
                "name": action["name"],  # 必须包含工具名
                "args": original,        # 恢复 edit 决策时字段名用 args
            },
        }]
        result = agent.invoke(
            Command(resume={"decisions": decisions}),
            config=config,
            version="v2",
        )
    print("最终结果：", final_text(result))


# ---------------------------------------------------------------------------
# 3. reject：拒绝并写清楚反馈
# ---------------------------------------------------------------------------

def demo_reject(model) -> None:
    print("\n=== 3. reject 决策（拒绝删除，说明下一步）===")
    agent = create_deep_agent(
        model=model,
        tools=[delete_file],
        system_prompt=TOOL_USE_PROMPT,
        interrupt_on={"delete_file": {"allowed_decisions": ["approve", "edit", "reject"]}},
        checkpointer=MemorySaver(),
    )
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    result = agent.invoke(
        {"messages": [{"role": "user", "content": "删除 important.docx 文件"}]},
        config=config,
        version="v2",
    )
    if result.interrupts:
        show_interrupts(result)
        # 拒绝副作用工具用 reject（不是 respond），message 里写清楚原因和下一步
        decisions = [{
            "type": "reject",
            "message": "用户拒绝删除该文件。不要再次尝试删除，请询问是否改为归档文件。",
        }]
        result = agent.invoke(
            Command(resume={"decisions": decisions}),
            config=config,
            version="v2",
        )
    print("最终结果：", final_text(result))


# ---------------------------------------------------------------------------
# 4. respond：人类直接作为工具结果（仅用于 ask_user 类工具）
# ---------------------------------------------------------------------------

def demo_respond(model) -> None:
    print("\n=== 4. respond 决策（ask_user：人的回答就是工具结果）===")
    agent = create_deep_agent(
        model=model,
        tools=[ask_user],
        system_prompt="需要向用户确认信息时，必须调用 ask_user 工具提问，不要在回复正文里直接提问。",
        interrupt_on={"ask_user": {"allowed_decisions": ["respond"]}},
        checkpointer=MemorySaver(),
    )
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    result = agent.invoke(
        {"messages": [{"role": "user", "content": "帮我做销售数据分析，先问清楚统计口径再开始"}]},
        config=config,
        version="v2",
    )
    if result.interrupts:
        show_interrupts(result)
        # message 会被 Agent 当作 ask_user 的成功返回值
        decisions = [{
            "type": "respond",
            "message": "使用季度维度，并排除测试数据。",
        }]
        result = agent.invoke(
            Command(resume={"decisions": decisions}),
            config=config,
            version="v2",
        )
    print("最终结果：", final_text(result))


# ---------------------------------------------------------------------------
# 5. 批量工具调用：一次中断包含多个 action_request
# ---------------------------------------------------------------------------

def demo_batch(model) -> None:
    print("\n=== 5. 批量中断（一次审批多个工具）===")
    agent = create_deep_agent(
        model=model,
        tools=[delete_file, send_email],
        system_prompt=TOOL_USE_PROMPT,
        interrupt_on={
            "delete_file": {"allowed_decisions": ["approve", "edit", "reject"]},
            "send_email": {"allowed_decisions": ["approve", "reject"]},
        },
        checkpointer=MemorySaver(),
    )
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    result = agent.invoke(
        {"messages": [{"role": "user", "content": "删除 temp.txt 并发邮件通知 admin@example.com"}]},
        config=config,
        version="v2",
    )
    while result.interrupts:
        action_requests = show_interrupts(result)
        # 关键：决策跟着实际发生的 action_requests 走，数量自动匹配。
        # 模型可能少调用工具（如只发邮件没删文件），写死两个决策会报
        # "Number of human decisions does not match number of hanging tool calls"。
        decisions = auto_decisions(action_requests)
        result = agent.invoke(
            Command(resume={"decisions": decisions}),
            config=config,
            version="v2",
        )
        # 被拒绝后模型可能再次尝试调用其他受控工具，用循环持续审批直到无中断
    print("最终结果：", final_text(result))


# ---------------------------------------------------------------------------
# 6. 条件中断：when 谓词只拦截工作区外的写入（需要 langchain>=1.3.3）
# ---------------------------------------------------------------------------

def demo_conditional(model) -> None:
    print("\n=== 6. 条件中断（when：只拦截危险参数组合）===")
    import posixpath

    from langchain.agents.middleware import ToolCallRequest

    def writes_outside_workspace(request: ToolCallRequest) -> bool:
        """只有写入工作区外的路径时才暂停；返回 False 则自动放行。"""
        path = request.tool_call["args"].get("file_path", "")
        if not isinstance(path, str) or not path.startswith("/"):
            return True
        # 先规范化 POSIX 虚拟路径，避免 /workspace/../secrets/token 绕过前缀检查
        normalized = posixpath.normpath(path)
        return not normalized.startswith("/workspace/")

    agent = create_deep_agent(
        model=model,
        interrupt_on={
            "write_file": {
                "allowed_decisions": ["approve", "edit", "reject"],
                "when": writes_outside_workspace,
            },
        },
        checkpointer=MemorySaver(),
    )
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    # 写入 /workspace/ 内：when 返回 False，不中断，直接执行
    result = agent.invoke(
        {"messages": [{"role": "user", "content": "在 /workspace/notes.txt 写入一行：hello"}]},
        config=config,
        version="v2",
    )
    print("工作区内写入（无中断）：", final_text(result))

    # 写入工作区外：触发中断
    config2 = {"configurable": {"thread_id": str(uuid.uuid4())}}
    result = agent.invoke(
        {"messages": [{"role": "user", "content": "在 /secrets/token.txt 写入一行：abc"}]},
        config=config2,
        version="v2",
    )
    if result.interrupts:
        show_interrupts(result)
        result = agent.invoke(
            Command(resume={"decisions": [{
                "type": "reject",
                "message": "不允许写入工作区外的路径，请改用 /workspace/ 下的路径。",
            }]}),
            config=config2,
            version="v2",
        )
    print("工作区外写入（已拒绝）：", final_text(result))


# ---------------------------------------------------------------------------
# 7. 自定义 Middleware + 底层 interrupt()：发布前统一审稿
# ---------------------------------------------------------------------------

def demo_draft_review(model) -> None:
    print("\n=== 7. 自定义 Middleware（after_model 审稿，不对应单个工具）===")
    from typing import Any

    from langchain.agents.middleware import AgentMiddleware, AgentState
    from langchain.messages import AIMessage
    from langgraph.runtime import Runtime
    from langgraph.types import interrupt

    class DraftApprovalMiddleware(AgentMiddleware):
        def after_model(
            self,
            state: AgentState,
            runtime: Runtime,
        ) -> dict[str, Any] | None:
            last_message = state["messages"][-1]
            # 有工具调用时放行；只审查最终草稿
            if not isinstance(last_message, AIMessage) or last_message.tool_calls:
                return None

            decision = interrupt({
                "type": "draft_review",
                "draft": last_message.content,
                "message": "是否批准向用户发布这份草稿？",
            })
            if decision.get("approved"):
                return None
            reason = decision.get("reason", "审批未通过")
            return {"messages": [AIMessage(content=f"草稿未发布：{reason}")]}

    agent = create_deep_agent(
        model=model,
        middleware=[DraftApprovalMiddleware()],
        checkpointer=MemorySaver(),
    )
    config = {"configurable": {"thread_id": "draft-review-001"}}

    paused = agent.invoke(
        {"messages": [{"role": "user", "content": "起草一份简短的上线公告"}]},
        config=config,
        version="v2",
    )
    if paused.interrupts:
        draft = paused.interrupts[0].value.get("draft", "")
        print("待审草稿：", draft[:200], "..." if len(draft) > 200 else "")
        # 审稿通过；不通过则 resume {"approved": False, "reason": "..."}
        final = agent.invoke(
            Command(resume={"approved": True}),
            config=config,
            version="v2",
        )
        print("发布结果：", final_text(final))


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    model = build_model()

    demo_approve(model)       # 1. approve
    demo_edit(model)          # 2. edit
    demo_reject(model)        # 3. reject
    demo_respond(model)       # 4. respond
    demo_batch(model)         # 5. 批量中断
    demo_conditional(model)   # 6. 条件中断 when
    demo_draft_review(model)  # 7. 自定义 Middleware + interrupt()

# ---------------------------------------------------------------------------
# 附：interrupt() 使用规则速查（详见教程「揭开引擎盖」一节）
# ---------------------------------------------------------------------------
# 1. 不要用裸 try/except 包住 interrupt() —— 它靠抛特殊异常暂停，会被吞掉；
# 2. interrupt() 之前的副作用必须幂等 —— 恢复时节点从头重放，之前代码会再跑一次；
# 3. 同一节点内多个 interrupt() 按索引匹配，不要动态改变调用顺序；
# 4. 并行中断用 Interrupt.id 建立 resume 映射，不要依赖顺序；
# 5. 输入验证不要在节点里 while True 反复 interrupt()，
#    应每次只暂停一次，无效输入写回状态，用条件边回到同一节点。
#
# 静态中断（调试用）：
#     graph = builder.compile(interrupt_before=["node_a"],
#                             interrupt_after=["node_b"],
#                             checkpointer=checkpointer)
#
# 文件系统权限中断（deepagents>=0.6.8，保护敏感路径）：
#     from deepagents import FilesystemPermission
#     agent = create_deep_agent(
#         model=model,
#         permissions=[FilesystemPermission(
#             operations=["write"], paths=["/secrets/**"], mode="interrupt")],
#         checkpointer=MemorySaver(),
#     )
