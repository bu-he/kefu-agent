# graph/state.py —— LangGraph 的「共享状态表」定义
#
# 这个文件只做一件事：声明图在流转过程中携带哪些字段。
#
# 三个必须记住的点：
#   1. State 是「读写双向」的共享状态。invoke() 时由调用方传初始值，
#      之后每个节点都能读任意字段、只写自己负责的字段。
#   2. 节点返回 {"字段名": 值} 就够了，框架会把值合并进来，
#      没返回的字段保持原值 —— 不需要把整个 state 抄一遍。
#   3. 只能放「可序列化」的数据。数据库连接（Session）这类外部依赖
#      绝对不能放进来，它们属于 Context，见 graph/context.py。

from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class DocItem(TypedDict):
    """一条检索到的资料

    为什么要转成 dict 而不是直接用 LangChain 的 Document？
      因为 State 会被 checkpointer 序列化成 JSON 存起来。
      Document 对象序列化后反序列化会丢类型，dict 最稳。
    """
    content: str          # 资料正文
    source: str           # 出处文件名，用于回答里标注来源
    score: float | None   # 重排相关度分数（本地重排器可能没有，所以允许 None）


class AgentState(TypedDict):
    # ── 会话信息 ────────────────────────────────────────
    # messages 用 add_messages 作为 reducer：新消息是「追加」而不是「覆盖」。
    # 这是多轮对话能累积、工具调用消息能串起来的关键。
    messages: Annotated[list[AnyMessage], add_messages]
    question: str| None          # 本轮用户问题（节点统一读它，保证不受历史消息干扰）

    # ── 意图路由 ────────────────────────────────────────
    intent: str                  # qa / complaint / refund / escalate / chitchat
    query: str                   # 真正拿去检索的查询（重试时会被改写成 query_hint）

    # ── 多模态 ──────────────────────────────────────────
    # 图片**本身不进 State**：checkpointer 会把 State 落盘，一张 base64 图能让检查点库暴涨。
    # 所以在进图之前先把图识别成一段文字，State 里只留这段描述。
    image_note: str              # 视觉模型对用户上传图片的描述（没有图则为空）
    # 用户传了图但识别失败（额度/模型名/格式）。
    # ★ 这个标记很关键：没有它，生成节点会拿会话历史凑答案，
    #   表现成"系统看懂了新图"，其实是复述上一轮内容。
    image_failed: bool

    # ── 检索结果 ────────────────────────────────────────
    documents: list[DocItem]     # 检索到的资料
    retrieval_empty: bool        # 是否检索失败（没结果 或 相关度不够 ）
    retrieval_note: str          # 检索失败的细分原因：no_document / empty

    # ── 生成与自检 ──────────────────────────────────────
    answer: str                  # 当前生成的回答
    answer_ok: bool              # 自检是否通过
    check_reason: str            # 自检不合格的原因（失败归因用）
    suggestion: str              # 自检给出的改进建议，喂给下一轮重写

    # ── 重试控制（图的循环上限）──────────────────────────
    retry_count: int             # 已经重试过几次
    query_hint: str              # 改写后的查询，非空时优先用它检索

    # ── 转人工 / 工单审批 ────────────────────────────────
    need_escalate: bool          # 本轮是否要转人工
    escalation_reason: str       # 转人工原因，用于统计和失败归因
    ticket_category: str         # 工单分类：咨询/投诉/退款/故障
    ticket_description: str      # 工单描述
    ticket_id: str | None        # 落库后的工单号
    approval_id: int | None      # 审批单主键，用于前端回传审批结果
    approval_status: str         # none / pending / approved / rejected
    approval_comment: str        # 人工审批意见


def new_state(question: str|None, messages: list[AnyMessage],
              image_note: str = "", image_failed: bool = False) -> dict:
    """构造一次 invoke 的初始状态

    为什么需要这个函数：
      LangGraph 的初始状态必须把 AgentState 里所有字段都写上，
      漏字段虽然有时能跑（TypedDict 不做运行时校验），
      但节点读到 KeyError 会很难排查。
      集中在这里构造，就不会漏。
    """
    return {
        "messages": messages,
        "question": question,
        "intent": "",
        "query": question or "",
        "image_note": image_note,
        "image_failed": image_failed,
        "documents": [],
        "retrieval_empty": False,
        "retrieval_note": "",
        "answer": "",
        "answer_ok": False,
        "check_reason": "",
        "suggestion": "",
        "retry_count": 0,
        "query_hint": "",
        "need_escalate": False,
        "escalation_reason": "",
        "ticket_category": "",
        "ticket_description": "",
        "ticket_id": None,
        "approval_id": None,
        "approval_status": "none",
        "approval_comment": "",
    }
