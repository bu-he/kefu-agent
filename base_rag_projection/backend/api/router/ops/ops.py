
from modules.auth.roles import require_operator
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from share.db.database import get_db
from modules.ops import analytics
from modules.ops.trace import list_recent
from schemas.ops import (
    KbGapResponse,
    KeywordsResponse,
    OverviewResponse,
    TopUnresolvedResponse,
    TraceListResponse,
    TrendResponse,
)

router = APIRouter(prefix="/ops", tags=["ops"],
                   dependencies=[Depends(require_operator)])




@router.get("/analytics/overview", response_model=OverviewResponse)
def analytics_overview(days: int = Query(7, ge=1, le=90), db: Session = Depends(get_db)):
    """看板 KPI：转人工率 / 未解决率 / 延迟 / token / 满意度"""
    return analytics.overview(db, days=days)


@router.get("/analytics/trend", response_model=TrendResponse)
def analytics_trend(days: int = Query(14, ge=1, le=90), db: Session = Depends(get_db)):
    """每日趋势（请求数、转人工、未解决）"""
    return {"points": analytics.trend(db, days=days)}


@router.get("/analytics/top-unresolved", response_model=TopUnresolvedResponse)
def analytics_top_unresolved(
    days: int = Query(7, ge=1, le=90),
    top: int = Query(5, ge=1, le=20),
    db: Session = Depends(get_db),
):
    """本周 Top N 未解决问题（关键词聚类）"""
    return {"days": days, "topics": analytics.top_unresolved(db, days=days, top_n=top)}


@router.get("/analytics/kb-gaps", response_model=KbGapResponse)
def analytics_kb_gaps(
    days: int = Query(7, ge=1, le=90),
    top: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """知识库补漏清单（带优先级和具体行动项）"""
    return {"days": days, "items": analytics.kb_gaps(db, days=days, top_n=top)}


@router.get("/analytics/keywords", response_model=KeywordsResponse)
def analytics_keywords(
    days: int = Query(7, ge=1, le=90),
    top: int = Query(8, ge=1, le=30),
    db: Session = Depends(get_db),
):
    """未解决问题的高频关键词（不聚类，看词频趋势）"""
    return {"days": days, "keywords": analytics.rising_keywords(db, days=days, top_n=top)}


@router.get("/traces", response_model=TraceListResponse)
def traces(
    limit: int = Query(50, ge=1, le=500),
    only_error: bool = Query(False),
    db: Session = Depends(get_db),
):
    """最近的请求轨迹（排障用：看某次请求走了哪些节点、花了多少 token）"""
    return {"traces": list_recent(db, limit=limit, only_error=only_error)}







