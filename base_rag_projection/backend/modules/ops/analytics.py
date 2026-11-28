# ops/analytics.py —— 运营指标聚合
#
# 这一层只回答"数字是多少"，不做任何采集/写入。
# 数据来源有两条：
#   1. request_traces  —— 每次请求的机器指标（转人工、延迟、token、意图）
#   2. no_answer_questions + tickets —— 人工侧的"未解决问题"原文（用于聚类）
#
# 两者分工明确：轨迹表回答"发生了多少"，原文表回答"具体是什么问题"。

from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import Integer, func

from config.settings import Settings
from modules.ops.cluster import Cluster, cluster_texts, suggest_doc, tokenize

settings = Settings()


def _since(days: int) -> datetime:
    return datetime.now() - timedelta(days=max(days, 1))


def _percentile(values: list[int], ratio: float) -> int:
    """百分位（线性插值太细，这里取最近秩，够看板用）"""
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(int(len(ordered) * ratio), len(ordered) - 1)
    return int(ordered[idx])


def _rate(part: int, total: int) -> float:
    return round(part / total, 4) if total else 0.0


# ══════════════════════════════════════════════════════════
# 一、总览指标
# ══════════════════════════════════════════════════════════

def overview(db, days: int | None = None) -> dict:
    """运营看板顶部的 KPI

    指标定义（写清楚，避免以后各说各话）：
      转人工率   = 触发转人工的请求数 / 总请求数
      未解决率   = 被记录为"答不了"的问题数 / 总请求数
      自助解决率 = 1 - 转人工率（注意：不等于"用户满意"）
      审批挂起率 = 挂起等人工审批的请求数 / 总请求数
      满意度     = 好评 / (好评 + 差评)，没有反馈时为 None（不能显示 0%）
    """
    from share.db.models import Feedback, RequestTrace
    from share.db.models import NoAnswerQuestion, Ticket

    days = days or settings.ops_default_days
    since = _since(days)

    base = db.query(RequestTrace).filter(RequestTrace.created_at >= since)
    total = base.count()

    escalated = base.filter(RequestTrace.escalated.is_(True)).count()
    interrupted = base.filter(RequestTrace.interrupted.is_(True)).count()
    with_ticket = base.filter(RequestTrace.ticket_id.isnot(None)).count()

    latencies = [row[0] for row in base.with_entities(RequestTrace.latency_ms).all() if row[0]]
    tokens_in = db.query(func.coalesce(func.sum(RequestTrace.tokens_in), 0)).filter(
        RequestTrace.created_at >= since).scalar() or 0
    tokens_out = db.query(func.coalesce(func.sum(RequestTrace.tokens_out), 0)).filter(
        RequestTrace.created_at >= since).scalar() or 0

    unresolved = db.query(NoAnswerQuestion).filter(
        NoAnswerQuestion.created_at >= since).count()
    tickets = db.query(Ticket).filter(Ticket.created_at >= since).count()

    good = db.query(Feedback).filter(
        Feedback.created_at >= since, Feedback.rating > 0).count()
    bad = db.query(Feedback).filter(
        Feedback.created_at >= since, Feedback.rating < 0).count()

    # 意图分布
    intent_rows = (
        db.query(RequestTrace.intent, func.count())
        .filter(RequestTrace.created_at >= since)
        .group_by(RequestTrace.intent)
        .all()
    )
    by_intent = [{"intent": (i or "unknown"), "count": c} for i, c in intent_rows]
    by_intent.sort(key=lambda x: -x["count"])

    return {
        "days": days,
        "total_requests": total,
        "escalated": escalated,
        "escalation_rate": _rate(escalated, total),
        "self_service_rate": round(1 - _rate(escalated, total), 4) if total else 0.0,
        "unresolved": unresolved,
        "unresolved_rate": _rate(unresolved, total),
        "interrupted": interrupted,
        "interrupt_rate": _rate(interrupted, total),
        "tickets": tickets,
        "requests_with_ticket": with_ticket,
        "avg_latency_ms": int(sum(latencies) / len(latencies)) if latencies else 0,
        "p50_latency_ms": _percentile(latencies, 0.50),
        "p95_latency_ms": _percentile(latencies, 0.95),
        "tokens_in": int(tokens_in),
        "tokens_out": int(tokens_out),
        "feedback_good": good,
        "feedback_bad": bad,
        "satisfaction_rate": _rate(good, good + bad) if (good + bad) else None,
        "by_intent": by_intent,
    }


def trend(db, days: int | None = None) -> list[dict]:
    """每日趋势：请求数 / 转人工数 / 未解决数

    为什么按天而不是按小时：客服看板以"周"为管理周期，
    按小时看噪声太大，反而看不出趋势。
    """
    from share.db.models import RequestTrace
    from share.db.models import NoAnswerQuestion

    days = days or settings.ops_default_days
    since = _since(days)

    day_col = func.date(RequestTrace.created_at)
    rows = (
        db.query(
            day_col,
            func.count(),
            # SQLite 里布尔存成 0/1，直接 sum 就是"当天转人工数"
            func.sum(func.cast(RequestTrace.escalated, Integer)),
        )
        .filter(RequestTrace.created_at >= since)
        .group_by(day_col)
        .all()
    )
    per_day = {str(day): {"requests": total, "escalated": int(esc or 0)} for day, total, esc in rows}

    no_answer_rows = (
        db.query(func.date(NoAnswerQuestion.created_at), func.count())
        .filter(NoAnswerQuestion.created_at >= since)
        .group_by(func.date(NoAnswerQuestion.created_at))
        .all()
    )
    for day, count in no_answer_rows:
        key = str(day)
        per_day.setdefault(key, {"requests": 0, "escalated": 0})
        per_day[key]["unresolved"] = count

    series = []
    for key in sorted(per_day):
        item = per_day[key]
        requests = item.get("requests", 0)
        series.append({
            "date": key,
            "requests": requests,
            "escalated": item.get("escalated", 0),
            "unresolved": item.get("unresolved", 0),
            "escalation_rate": _rate(item.get("escalated", 0), requests),
        })
    return series


# ══════════════════════════════════════════════════════════
# 二、未解决问题（聚类）
# ══════════════════════════════════════════════════════════

def _extract_question(description: str) -> str:
    """从工单描述里抠出"用户问题："那一行

    工单描述是模板拼出来的（用户问题 / 转人工原因 / AI 回复），
    直接拿去聚类会把模板文字也算进关键词，必须只取问题本身。
    """
    for line in (description or "").splitlines():
        if line.startswith("用户问题："):
            return line[len("用户问题："):].strip()
    lines = [ln.strip() for ln in (description or "").splitlines() if ln.strip()]
    return lines[0][:120] if lines else ""


def collect_unresolved(db, days: int, include_tickets: bool = True) -> list[dict]:
    """收集时间窗口内的"没解决"的原话

    两个来源：
      · no_answer_questions —— Agent 判定"知识缺口"时记的（一手信号）
      · tickets             —— 用户投诉/退款的诉求（含问题原文）

    参数 include_tickets：
      看板上的「Top 未解决问题」要包含工单（业务视角：用户在闹什么）；
      而「知识库补漏清单」不该包含投诉/退款（那是流程问题，不是缺文档）。
      同一个数据源，两个用途，语义不同 —— 所以做成参数而不是写死。

    去重策略：**不去重**。同一个问题被问 20 次，本身就是"这里缺口最大"的证据，
    聚类的 count 才有意义。
    """
    from share.db.models import NoAnswerQuestion, Ticket

    since = _since(days)
    records = []

    for row in db.query(NoAnswerQuestion).filter(NoAnswerQuestion.created_at >= since).all():
        records.append({
            "text": (row.question or "").strip(),
            "source": "no_answer",
            "at": row.created_at,
        })

    if include_tickets:
        for row in db.query(Ticket).filter(Ticket.created_at >= since).all():
            text = _extract_question(row.description)
            if text:
                records.append({"text": text, "source": "ticket", "at": row.created_at})

    return [r for r in records if r["text"]]


def top_unresolved(db, days: int | None = None, top_n: int | None = None,
                   include_tickets: bool = True) -> list[dict]:
    """本周 Top N 未解决问题（按话题聚类）

    返回每个簇：
      topic      关键词标签
      count      被问了多少次
      keywords   代表词
      examples   去重后的原始问法（最多 5 条）
      sources    来源分布（no_answer / ticket）
      suggestion 补漏建议
    """
    days = days or settings.ops_default_days
    top_n = top_n or settings.ops_top_n

    records = collect_unresolved(db, days, include_tickets=include_tickets)
    if not records:
        return []

    clusters: list[Cluster] = cluster_texts(
        [r["text"] for r in records], threshold=settings.ops_cluster_threshold
    )

    # 建立 文本 → 记录 的映射，用于统计来源和时间
    by_text: dict[str, list[dict]] = {}
    for r in records:
        by_text.setdefault(r["text"], []).append(r)

    result = []
    for cluster in clusters[:top_n]:
        # 去重后的问题列表（保持出现顺序），最多 5 条
        unique_texts = list(dict.fromkeys(cluster.items))
        sources = Counter()
        for text in cluster.items:
            for rec in by_text.get(text, []):
                sources[rec["source"]] += 1
        result.append({
            "topic": cluster.label(),
            "count": len(cluster.items),
            "keywords": cluster.keywords(5),
            "examples": unique_texts[:5],
            "sources": dict(sources),
            "suggestion": suggest_doc(cluster),
        })
    return result


def kb_gaps(db, days: int | None = None, top_n: int | None = None) -> list[dict]:
    """知识库补漏清单

    和 top_unresolved 的区别：
      · top_unresolved 面向"看板展示"（关心 Top 几和数量）
      · kb_gaps 面向"写文档的人"（关心优先级、建议怎么写、什么时候该复查）
    所以这里多输出 priority 和 actionable 字段。
    """
    days = days or settings.ops_default_days
    top_n = top_n or settings.ops_top_n * 2

    # ★ 补漏清单只看「知识缺口」，不含投诉/退款工单：
    #   工单的问题往往是"我要投诉""我要退款"，这些该改流程、不该写进产品文档。
    items = top_unresolved(db, days=days, top_n=top_n, include_tickets=False)
    checklist = []
    for rank, item in enumerate(items, start=1):
        # 优先级规则：问得越多越急；只被问 1 次的多半是长尾，排后面
        if item["count"] >= 5:
            priority = "high"
        elif item["count"] >= 2:
            priority = "medium"
        else:
            priority = "low"

        checklist.append({
            "rank": rank,
            "priority": priority,
            "topic": item["topic"],
            "count": item["count"],
            "keywords": item["keywords"],
            "examples": item["examples"],
            "action": item["suggestion"],
        })
    return checklist


def rising_keywords(db, days: int | None = None, top_n: int = 5) -> list[dict]:
    """高频关键词（不聚类，直接看词频）

    为什么还要这个：聚类会把"同一件事的不同说法"合并，
    而词频能反映"大家到底在关心哪个部件/哪种现象"，
    两者互补。
    """
    days = days or settings.ops_default_days
    # 和补漏清单保持一致：只看知识缺口，否则"投诉/退款"会霸占关键词榜
    records = collect_unresolved(db, days, include_tickets=False)
    counter = Counter()
    for r in records:
        for word in tokenize(r["text"]):
            counter[word] += 1
    return [{"word": w, "count": c} for w, c in counter.most_common(top_n)]
