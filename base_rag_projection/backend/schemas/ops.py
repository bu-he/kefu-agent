# schemas/ops.py —— 运营看板 / 追踪 / 反馈的出入参
#
# 为什么单独一个文件：这些接口是给"坐席与运营"用的，
# 和普通用户的问答接口不属于同一套契约，混在一起会让 schemas 越来越乱。

from datetime import datetime

from pydantic import BaseModel, Field


# ── 运营看板 ──────────────────────────────────────────────

class IntentCount(BaseModel):
    intent: str
    count: int


class OverviewResponse(BaseModel):
    """看板顶部 KPI"""
    days: int
    total_requests: int
    escalated: int
    escalation_rate: float = Field(..., description="转人工率")
    self_service_rate: float = Field(..., description="自助解决率 = 1 - 转人工率")
    unresolved: int
    unresolved_rate: float = Field(..., description="未解决率")
    interrupted: int
    interrupt_rate: float
    tickets: int
    requests_with_ticket: int
    avg_latency_ms: int
    p50_latency_ms: int
    p95_latency_ms: int
    tokens_in: int
    tokens_out: int
    feedback_good: int
    feedback_bad: int
    # 没有任何反馈时是 None —— 不能用 0% 冒充"没人满意"
    satisfaction_rate: float | None = None
    by_intent: list[IntentCount] = []


class TrendPoint(BaseModel):
    date: str
    requests: int
    escalated: int
    unresolved: int
    escalation_rate: float


class TrendResponse(BaseModel):
    points: list[TrendPoint]


class UnresolvedTopic(BaseModel):
    topic: str = Field(..., description="关键词标签，如「出水 / 堵塞」")
    count: int
    keywords: list[str]
    examples: list[str]
    sources: dict = Field(default_factory=dict, description="来源分布：no_answer / ticket")
    suggestion: str


class TopUnresolvedResponse(BaseModel):
    days: int
    topics: list[UnresolvedTopic]


class KbGapItem(BaseModel):
    rank: int
    priority: str = Field(..., description="high / medium / low")
    topic: str
    count: int
    keywords: list[str]
    examples: list[str]
    action: str


class KbGapResponse(BaseModel):
    days: int
    items: list[KbGapItem]


class KeywordCount(BaseModel):
    word: str
    count: int


class KeywordsResponse(BaseModel):
    days: int
    keywords: list[KeywordCount]


# ── 请求轨迹（排障） ──────────────────────────────────────

class TraceItem(BaseModel):
    trace_id: str
    session_id: int | None
    user_id: int | None
    question: str
    intent: str
    retrieval_count: int
    top_score: float | None
    retry_count: int
    self_check_ok: bool | None
    escalated: bool
    interrupted: bool
    ticket_id: str | None
    answer_chars: int
    llm_calls: int
    tokens_in: int
    tokens_out: int
    latency_ms: int
    error: str | None
    created_at: datetime

    class Config:
        from_attributes = True


class TraceListResponse(BaseModel):
    traces: list[TraceItem]


# ── 用户反馈 ──────────────────────────────────────────────

class FeedbackRequest(BaseModel):
    session_id: int = Field(..., gt=0)
    rating: int = Field(..., description="1 = 有用，-1 = 没用", ge=-1, le=1)
    comment: str | None = Field(default=None, max_length=500)
    question: str = Field(default="", max_length=2000)
    answer: str = Field(default="", max_length=20000)


class FeedbackResponse(BaseModel):
    message: str = "感谢反馈"
    feedback_id: int
