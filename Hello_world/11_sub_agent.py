"""
11_sub_agent.py — 多 Agent 研究系统：协调者 + 4 个子 Agent
依赖：pip install deepagents langchain-openai tavily
环境变量：SILICONFLOW_API_KEY、TAVILY_API_KEY
"""

import os
from typing import Literal
from pydantic import BaseModel, Field
from tavily import TavilyClient
from langchain_openai import ChatOpenAI
from deepagents import create_deep_agent
from langchain.agents.middleware import TodoListMiddleware

tavily_client = TavilyClient(api_key=os.environ["TAVILY_API_KEY"])


# ============ 1. 定义四个工具 ============

def internet_search(
    query: str,
    max_results: int = 5,
    topic: Literal["general", "news", "finance"] = "general",
    include_raw_content: bool = False,
):
    """Run a web search for the given query.

    Args:
        query: The search query string.
        max_results: Maximum number of results to return.
        topic: The topic category for the search.
        include_raw_content: Whether to include raw page content.
    """
    return tavily_client.search(
        query,
        max_results=max_results,
        include_raw_content=include_raw_content,
        topic=topic,
    )


def api_call(endpoint: str):
    """Call an external HTTP API and return the response text.

    Args:
        endpoint: The full API URL to request.
    """
    import requests
    resp = requests.get(endpoint, timeout=30)
    return resp.text[:3000]


def statistical_analysis(data: str):
    """Analyze the given data and return basic statistics.

    Args:
        data: The data text to analyze.
    """
    lines = [l for l in data.strip().splitlines() if l.strip()]
    return f"共 {len(data)} 字符、{len(lines)} 条记录。数据预览：{data[:1000]}"


def format_document(title: str, content: str):
    """Format content into a Markdown document with a title.

    Args:
        title: The document title.
        content: The document body content.
    """
    return f"# {title}\n\n{content}\n\n---\n*本报告由多 Agent 系统自动生成*"


# ============ 2. 模型 ============
model = ChatOpenAI(
    model=os.environ.get("MODEL_NAME", "Qwen/Qwen2.5-7B-Instruct"),
    api_key=os.environ["SILICONFLOW_API_KEY"],
    base_url="https://api.siliconflow.cn/v1",
)


# ============ 3. 子 Agent ============

class ResearchFindings(BaseModel):
    summary: str = Field(description="研究摘要")
    confidence: float = Field(description="置信度 0-1")
    sources: list[str] = Field(description="信息来源 URL 列表")


subagents = [
    {
        "name": "data-collector",
        "description": "从多个来源收集原始数据，包括网络搜索和 API 调用",
        "system_prompt": "你是数据收集专家。搜索并整理相关数据，返回结构化的数据摘要。",
        "tools": [internet_search, api_call],
    },
    {
        "name": "data-analyzer",
        "description": "对收集到的数据进行统计分析，提取关键洞察",
        "system_prompt": "你是数据分析专家。分析数据并提取 3-5 个关键发现，控制在 300 字以内。",
        "tools": [statistical_analysis],
    },
    {
        "name": "report-writer",
        "description": "根据分析结果撰写专业报告",
        "system_prompt": "你是技术写作专家。根据提供的分析结果撰写清晰、专业的报告。",
        "tools": [format_document],
    },
    {
        "name": "researcher",
        "description": "研究特定主题并返回结构化发现（summary/confidence/sources）",
        "system_prompt": "深入研究给定主题，返回你的发现。",
        "tools": [internet_search],
        "response_format": ResearchFindings,  # 需要 deepagents>=0.5.3
    },
]


# ============ 4. 主 Agent（协调者） ============
agent = create_deep_agent(
    model=model,
    middleware=[TodoListMiddleware()],  # deepagents>=0.7 需要显式传入
    system_prompt="""你是一位项目协调者。面对复杂任务时：
1. 先用 write_todos 制定计划
2. 将数据收集委派给 data-collector
3. 将分析工作委派给 data-analyzer
4. 将报告撰写委派给 report-writer
5. 需要结构化研究结果时委派给 researcher
6. 整合各子 Agent 的输出，形成最终结果""",
    subagents=subagents,
)


# ============ 5. 运行 ============
if __name__ == "__main__":
    result = agent.invoke(
        {"messages": [{"role": "user", "content": "什么是 LangGraph？写一份简报"}]}
    )
    print("\n===== 最终输出 =====\n")
    print(result["messages"][-1].content)
