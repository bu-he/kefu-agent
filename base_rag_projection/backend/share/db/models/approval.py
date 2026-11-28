# share/db/models/approval.py —— 人工审批表（Human-in-the-loop）
#
# 为什么需要单独一张表，而不是只用 LangGraph 的 checkpointer：
#   1. checkpointer 存的是「图的内部状态」，格式是框架自己的，不适合直接做业务查询。
#      业务上要问的问题是"有哪些工单待审批"，用 SQL 查这张表最直接。
#   2. 审批是「人对系统的操作」，需要留下谁在什么时候批了什么、意见是什么 —— 这是审计要求。
#   3. Agent 挂了、checkpointer 丢了，审批记录还在，人工仍能接手处理。
#
# 状态流转：pending（待审批）→ approved（通过）/ rejected（拒绝）

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class TicketApproval(Base):
    __tablename__ = "ticket_approvals"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(50), default="create_ticket")
    # 待审批的内容原文（JSON 字符串）：工单分类、描述、用户问题、转人工原因
    payload: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 审批通过后生成的工单号，便于双向追溯
    ticket_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.now,
        onupdate=datetime.now,
    )
