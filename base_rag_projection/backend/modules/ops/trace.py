# ops/trace.py —— 请求轨迹收集
#
# 它解决的问题：
#   在接入它之前，想回答"这周转人工率多少""P95 延迟多少""平均每次花多少 token"
#   只能翻日志文件、靠肉眼数 —— 而这些恰恰是运营看板和面试里最常被问的数字。
#
# 设计要点：
#   1. **零侵入**：Agent 服务层已有的 custom 事件流直接喂给收集器，
#      节点代码不需要为了埋点改任何一行。
#   2. **过程与结果分开记**：timeline 记"每个节点什么时候完成"（过程），
#      其余字段记"这轮发生了什么"（结果）。
#   3. **落库失败不影响用户**：埋点是辅助功能，不能因为它挂掉就让对话失败。

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from config.logger import logger

# 只关心这些事件（token 事件太多，不逐条记，只累计字符数）
_TRACKED_EVENTS = {
    "intent", "retrieval", "self_check", "retry", "escalate",
    "ticket_draft", "approval", "ticket_created", "stats",
    "llm_usage", "context_resolved", "approval_required",
}


@dataclass
class TraceRecorder:
    """一次请求的轨迹收集器

    用法：
        rec = TraceRecorder(session_id=..., user_id=..., question=...)
        for event in graph.stream(...):
            rec.feed(event)          # 在服务层逐个喂事件
        rec.save(db, answer=..., ...)
    """
    session_id: int | None
    user_id: int | None
    question: str

    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    _t0: float = field(default_factory=time.perf_counter)
    timeline: list = field(default_factory=list)

    intent: str = ""
    retrieval_count: int = 0
    top_score: float | None = None
    retry_count: int = 0
    self_check_ok: bool | None = None
    escalated: bool = False
    interrupted: bool = False
    ticket_id: str | None = None

    llm_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    answer_chars: int = 0
    error: str | None = None

    def feed(self, event: dict) -> None:
        """吃一个 custom 事件，更新指标 + 记时间线"""
        if not isinstance(event, dict):
            return
        kind = event.get("event")
        if kind == "token":
            return
        if kind not in _TRACKED_EVENTS:
            return

        elapsed = int((time.perf_counter() - self._t0) * 1000)
        # 时间线只保留关键字段，避免把大段文本塞进 JSON
        self.timeline.append({"event": kind, "t_ms": elapsed})

        if kind == "intent":
            self.intent = event.get("intent") or ""
        elif kind == "retrieval":
            self.retrieval_count = int(event.get("count") or 0)
            score = event.get("top_score")
            if isinstance(score, (int, float)):
                # 取多次检索里最高的那个分数
                self.top_score = score if self.top_score is None else max(self.top_score, score)
        elif kind == "retry":
            self.retry_count = int(event.get("retry_count") or 0)
        elif kind == "self_check":
            self.self_check_ok = bool(event.get("ok"))
        elif kind == "escalate":
            self.escalated = True
        elif kind == "approval_required":
            self.interrupted = True
        elif kind == "ticket_created":
            self.ticket_id = event.get("ticket_id")
        elif kind == "llm_usage":
            self.llm_calls += 1
            self.tokens_in += int(event.get("tokens_in") or 0)
            self.tokens_out += int(event.get("tokens_out") or 0)

    def mark_error(self, message: str) -> None:
        self.error = (message or "")[:500]

    @property
    def latency_ms(self) -> int:
        return int((time.perf_counter() - self._t0) * 1000)

    def save(self, db, answer: str = "") -> None:
        """落库（失败只记日志，不影响用户）"""
        try:
            from share.db.models import RequestTrace

            row = RequestTrace(
                trace_id=self.trace_id,
                session_id=self.session_id,
                user_id=self.user_id,
                question=(self.question or "")[:2000],
                intent=self.intent,
                retrieval_count=self.retrieval_count,
                top_score=self.top_score,
                retry_count=self.retry_count,
                self_check_ok=self.self_check_ok,
                escalated=self.escalated,
                interrupted=self.interrupted,
                ticket_id=self.ticket_id,
                answer_chars=len(answer or ""),
                llm_calls=self.llm_calls,
                tokens_in=self.tokens_in,
                tokens_out=self.tokens_out,
                latency_ms=self.latency_ms,
                timeline=json.dumps(self.timeline, ensure_ascii=False),
                error=self.error,
            )
            db.add(row)
            db.commit()
        except Exception as e:
            logger.warning(f"写入请求轨迹失败（不影响对话）：{e}")
            try:
                db.rollback()
            except Exception:
                pass


def list_recent(db, limit: int = 50, only_error: bool = False) -> list:
    """最近的请求轨迹（运营看板 / 排障用）"""
    from share.db.models import RequestTrace

    stmt = db.query(RequestTrace).order_by(RequestTrace.id.desc())
    if only_error:
        stmt = stmt.filter(RequestTrace.error.isnot(None))
    return stmt.limit(limit).all()


def recent_since(days: int):
    """时间窗口起点"""
    return datetime.now() - timedelta(days=days)
