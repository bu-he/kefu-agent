# graph/builder.py —— 把节点和边组装成一张可执行的图
#
# 这个文件是整条 Agent 链路的「总装图」，看它就等于看懂了业务全流程。
#
# 流程图（对应下面 build_graph() 的代码，一行一行能对上）：
#
#                     ┌──────── 重试环（用模型改写查询）─────────┐
#                     ▼                                         │
#   START → classify → retrieve → generate → self_check ──合格──▶ finish → END
#              │           │                    │
#              │           ├─检索为空─▶ broaden ─────────────────┘
#              │           │        （LLM 做同义词扩展，改 query 不动措辞）
#              │           │
#              │           └─重试用尽──────────────▶ escalate
#              │                                        │
#              ├─(闲聊)────────────────▶ generate        │
#              │                                        │
#              ├─(订单/物流查询)──▶ order_query ──▶ finish → END
#              │        （工具调用子图，不进检索）
#              │
#              └─(投诉/退款/转人工)──────────────────────┤
#                                                       │
#                                        ┌──────────────┴───────────┐
#                                 (投诉/退款)                (普通转人工)
#                                        ▼                          ▼
#                                  prepare_ticket               finish → END
#                                        ▼
#                                  approval_gate  ← ★ interrupt 在这里挂起等人审批
#                                        ▼
#                                  create_ticket
#                                        ▼
#                                     finish → END
#
# 自检不通过时不再回头重写，直接转人工（原因见 routing.route_after_check 的注释）。

from langgraph.graph import END, START, StateGraph

from config.logger import logger
from modules.graph import nodes, routing
from modules.graph.checkpointer import get_checkpointer
from modules.graph.state import AgentState

_compiled = None


def build_graph():
    """构建并编译图（只做一次，之后复用）"""
    global _compiled
    if _compiled is not None:
        return _compiled

    g = StateGraph(AgentState)

    # ── 1) 注册节点：先给每个函数起个名字 ──────────────────
    g.add_node("classify", nodes.classify_intent)          # 意图分类
    g.add_node("contextualize", nodes.contextualize)       # 多轮指代消解（按需，省调用）
    g.add_node("retrieve", nodes.retrieve)                 # 知识检索
    g.add_node("generate", nodes.generate_answer)          # 生成回答
    g.add_node("self_check", nodes.self_check)             # 答案自检
    g.add_node("broaden", nodes.broaden_query)             # LLM 改写查询（重试用）
    g.add_node("escalate", nodes.escalate)                 # 转人工
    g.add_node("prepare_ticket", nodes.prepare_ticket)     # 工单草稿 + 审批单
    g.add_node("approval_gate", nodes.approval_gate)       # ★ 人工审批挂起点
    g.add_node("create_ticket", nodes.create_ticket)       # 工单落库
    g.add_node("order_query", nodes.query_orders)          # 订单/物流查询（工具调用子图）
    g.add_node("finish", nodes.finish)                     # 统一收尾

    # ── 2) 固定连线：谁在谁后面 ────────────────────────────
    #
    # ★ 坑：这里不能写 g.add_edge("retrieve", "generate")。
    #   一个节点如果既有「无条件边」又有「条件边」，
    #   那么无条件边**一定会执行**，条件边选中的目标也会执行 ——
    #   两个下游节点在同一个超步里跑，如果都写同一个字段（比如 answer），
    #   LangGraph 会直接抛 InvalidUpdateError: Can receive only one value per step。
    #   所以 retrieve 的后继只能由条件边决定（见下面第 4 步）。
    #
    #   判断标准很简单：一个节点的下一步如果取决于 state，
    #   就**只**用 add_conditional_edges，不要再补 add_edge。
    g.add_edge(START, "classify")
    g.add_edge("generate", "self_check")
    g.add_edge("prepare_ticket", "approval_gate")
    g.add_edge("approval_gate", "create_ticket")
    g.add_edge("create_ticket", "finish")
    # 订单查询是只读操作，查完直接收尾（不建工单、不转人工）
    g.add_edge("order_query", "finish")
    g.add_edge("finish", END)

    # ── 3) 分叉：入口按意图分流 ────────────────────────────
    g.add_conditional_edges(
        "classify",
        routing.route_by_intent,
        {
            # 产品咨询先过"指代消解"再检索：
            # 用户追问"它怎么连不上网"时，直接拿这句话去检索是搜不到的，
            # 必须先结合上文补成"扫地机器人连不上网怎么办"。
            "to_retrieve": "contextualize",
            "to_generate": "generate",
            "to_escalate": "escalate",
            # 订单/物流：结构化实时数据，交给工具调用子图，不进检索
            "to_order": "order_query",
        },
    )

    # 消解节点不改变路由，补完 query 就进检索（没补则原样进）
    g.add_edge("contextualize", "retrieve")

    # ── 4) 分叉：检索完有没有资料 ──────────────────────────
    g.add_conditional_edges(
        "retrieve",
        routing.route_after_retrieve,
        {
            "to_generate": "generate",
            "to_broaden": "broaden",
            "to_escalate": "escalate",
        },
    )

    # ── 5) ★ 循环边：改写完查询，回到检索节点重来一遍 ───────
    #     这一行就是「图」比「一条直线 if/else」强的地方：
    #     环是显式声明的，看得见、能画出来、能配重试上限，
    #     而且每一圈的状态都被 checkpointer 记着。
    g.add_edge("broaden", "retrieve")

    # ── 6) 分叉：自检结果 ──────────────────────────────────
    #     注意：这里没有再回 generate 的路。
    #     因为「检索为空」的情况已经在 retrieve 之后处理掉了（走了重试环），
    #     能用确定性规则判断的问题，就不该再让 LLM 兜圈子。
    g.add_conditional_edges(
        "self_check",
        routing.route_after_check,
        {
            "finish": "finish",
            "to_escalate": "escalate",
        },
    )

    # ── 7) 分叉：转人工之后要不要建工单 ────────────────────
    g.add_conditional_edges(
        "escalate",
        routing.route_after_escalate,
        {
            "to_ticket": "prepare_ticket",
            "finish": "finish",
        },
    )

    # ── 8) 编译：校验 + 打包 + 挂载 checkpointer ────────────
    #     注意终点只有一条路：approval_gate → create_ticket → finish → END，
    #     全部在步骤 2 的固定连线里声明好了，这里不需要再补分叉。
    #
    #     compile() 不执行任何业务逻辑，只是把图变成可调用的 app。
    #     checkpointer 是 interrupt 挂起后能恢复的前提。
    _compiled = g.compile(checkpointer=get_checkpointer())
    logger.info("Agent 图编译完成（LangGraph StateGraph）")
    return _compiled


def mermaid_diagram() -> str:
    """导出 mermaid 流程图源码

    用来贴进 README / 简历 / 技术博客。
    面试时直接展示这张图讲解编排，比口头描述有效得多。
    """
    return build_graph().get_graph().draw_mermaid()
