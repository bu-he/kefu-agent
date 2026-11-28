# share/db/models/no_answer.py —— 未回复问题表
#
# 这张表是客服系统里最容易被忽略、但运营价值最高的一环：
#   它记录「AI 答不上来的问题」，形成知识库待补清单。
#   用户提问 → 失败归因 → 补文档 → 命中率提升 —— 闭环就靠它。

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class NoAnswerQuestion(Base):
    __tablename__ = "no_answer_questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id"),
        nullable=False,
    )
    question: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.now,
    )
