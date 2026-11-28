# share/db/models/ops.py —— 运营与可观测性相关的数据表
#
# 这两张表不是"对话业务"的一部分，而是**运营分析的数据底座**：
#   对话表（会话/消息/工单）回答"发生了什么"，
#   运营表（请求轨迹/用户反馈）回答"效果怎么样"。
#   分成独立模型文件，看板逻辑可以只依赖这一层；
#   以后接数仓 / 换成 ClickHouse，也只换这里。

from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class RequestTrace(Base):
    """一次 Agent 请求的完整轨迹（可观测性的最小单位）

    为什么要有它：
      之前只有 logger 里的散装日志，问"这周转人工率多少""P95 延迟多少"
      "平均每次花多少 token"都答不上来 —— 因为没地方聚合。
      这张表把每次请求的关键指标落成一行，运营看板全部从它派生。

    设计取舍：
      · node_timings / intents 这类"结构不定"的字段用 TEXT 存 JSON，
        而不是拆成多张子表 —— 看板只需要整体读取，不需要按节点 join。
      · 只存指标和摘要，**不存完整回答正文**（正文在 messages 表里），
        避免重复存储、也避免把敏感对话内容扩散到分析库。
    """
    __tablename__ = "request_traces"

    id: Mapped[int] = mapped_column(primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # 输入摘要
    question: Mapped[str] = mapped_column(Text, default="")

    # 决策链
    intent: Mapped[str] = mapped_column(String(30), default="")
    retrieval_count: Mapped[int] = mapped_column(Integer, default=0)
    top_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    self_check_ok: Mapped[bool | None] = mapped_column(nullable=True)

    # 结果
    escalated: Mapped[bool] = mapped_column(default=False)
    interrupted: Mapped[bool] = mapped_column(default=False)
    ticket_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    answer_chars: Mapped[int] = mapped_column(Integer, default=0)

    # 成本与性能
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    # 各阶段耗时/事件时间线，JSON 字符串：[{"event":"intent","t_ms":812}, ...]
    timeline: Mapped[str] = mapped_column(Text, default="[]")

    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


class Feedback(Base):
    """用户对某条回答的反馈（👍/👎）

    为什么要它：
      自动指标（转人工率、自检通过率）都是"系统的自我评价"，
      用户点的那一下才是最真实的效果信号。
      看板里的"满意度"和"差评集中在哪些问题"都靠这张表。
    """
    __tablename__ = "feedbacks"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("chat_sessions.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    # 1 = 有用，-1 = 没用
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 关联的那一轮问题，便于反查（不建外键，消息可能被删）
    question: Mapped[str] = mapped_column(Text, default="")
    answer: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
