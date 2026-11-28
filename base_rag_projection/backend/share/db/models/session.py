# share/db/models/session.py —— 会话表

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,  # 会话必须关联一个用户
    )
    title: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,  # 会话标题可以为空
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.now,
        onupdate=datetime.now,
    )

    # ── 人工接管（Human-in-the-loop 的"对话级"部分）──────────
    #
    # 为什么需要"会话模式"而不是只靠工单：
    #   工单是**一次业务动作**（建单/退款），而接管是**一段对话的归属**。
    #   同一段对话可能：AI 先答 → 用户要人工 → 坐席接管 → 结单。
    #   没有这个状态字段的话，AI 会在坐席说话时继续插嘴。
    #
    # 状态机（只走这四条转换）：
    #   ai ──用户要人工/答不出来──▶ waiting ──坐席认领──▶ human ──结单──▶ closed
    #   任何状态都可以直接 closed（用户放弃、会话超时）
    mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ai", server_default="ai",
    )
    # 认领的坐席；为空表示还没人接
    assigned_seater_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), nullable=True,
    )
    # 进入排队的时间：用来算"等了多久"（人工响应时长，运营指标）
    handoff_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
