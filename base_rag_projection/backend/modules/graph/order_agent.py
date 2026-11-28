# graph/order_agent.py —— 订单查询子图（function calling 的落地）
#
# 结构：agent ⇄ tools 循环
#   agent 调 LLM（已 bind_tools）→ 模型返回 tool_calls
#     → ToolNode 执行 query_order → 结果回填 messages → 回到 agent
#     → 直到模型不再要工具，输出最终答复
#
# 为什么封装成子图而不是直接画在主图里：
#   这个循环要占 2 个节点 + 3 条边，画进主图会把"分类→检索→生成"主流程淹掉；
#   封装后主图里只看到一个 order_query 节点。
#
# 为什么子图里不挂 checkpointer：
#   子图作为节点运行时复用父图的线程与检查点，单独挂会双重持久化。

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from config.logger import logger
from factory.model_factory import get_model
from modules.order.tools import query_order

# 单轮对话里最多允许几次工具调用。
# 模型参数抽错时可能反复重试，没有上限会一直烧 token。
_MAX_TOOL_ROUNDS = 3

SYSTEM_PROMPT = """你是电商客服系统的订单查询助手。

规则：
1. 只能依据 query_order 工具返回的数据回答，不得编造订单状态、金额或物流信息。
2. 用户没有提供订单号时，工具会返回最近几笔订单；请把订单号、商品、状态列出来，并请用户确认要查哪一笔。
3. 工具返回 found=0 时，如实告诉用户"未找到该订单"，请其核对订单号；不要猜测单号。
4. 物流只回答"物流单号是多少"以及"可到承运商官网查询"；
   系统没有实时轨迹数据，**禁止描述快件当前到了哪里**。
5. 退款、退货、投诉、质量问题不属于订单查询，礼貌说明会为其转接人工客服，不要调用工具。
6. 回答使用简体中文，简洁明了，金额保留两位小数。
"""

_agent = None
_llm_with_tools = None


def _call_model(state: MessagesState) -> dict:
    """调用绑定了工具的模型；超过轮次上限后强制收尾"""
    tool_rounds = sum(1 for m in state["messages"] if isinstance(m, ToolMessage))
    if tool_rounds >= _MAX_TOOL_ROUNDS:
        logger.warning(f"[order_agent] 工具调用已达上限（{tool_rounds} 次），强制收尾")
        return {"messages": [AIMessage(
            content="抱歉，订单信息查询多次未成功，请稍后再试，或联系人工客服帮您核实。"
        )]}

    messages = [SystemMessage(content=SYSTEM_PROMPT)] + list(state["messages"])
    response = _llm_with_tools.invoke(messages)
    return {"messages": [response]}


def build_order_agent():
    """构建并编译订单查询子图（进程内只编译一次）"""
    global _agent, _llm_with_tools
    if _agent is not None:
        return _agent

    _llm_with_tools = get_model().bind_tools([query_order])

    g = StateGraph(MessagesState)
    g.add_node("agent", _call_model)
    g.add_node("tools", ToolNode([query_order]))

    g.add_edge(START, "agent")
    g.add_conditional_edges(
        "agent",
        tools_condition,
        {"tools": "tools", END: END},
    )
    g.add_edge("tools", "agent")

    _agent = g.compile()
    logger.info("订单查询子图编译完成（agent ⇄ tools）")
    return _agent
