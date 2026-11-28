# api/router/seater/tickets.py —— 坐席的工单视图（跨用户）
#
# 为什么单独一个文件，而不是塞进 handoff.py：
#   handoff.py 负责"人工接管"这条会话级状态机（排队 → 认领 → 回复 → 结单）；
#   工单是另一条业务线（投诉/退款审批通过后落库的单据）。
#   按业务拆文件，前缀统一到 /seater，权限只在 router 上声明一次。
#
# 普通用户的 /ticket/list 只能看自己的；坐席需要看到全部才能干活。

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from modules.auth.roles import require_seater
from share.db.database import get_db
from share.db.models import Ticket

router = APIRouter(prefix="/seater", tags=["seater"],
                   dependencies=[Depends(require_seater)])


@router.get("/tickets")
def all_tickets(
    limit: int = Query(100, ge=1, le=500),
    status: str | None = Query(None, description="pending / processing / closed"),
    db: Session = Depends(get_db),
):
    """全部工单（坐席视角，跨用户）"""
    stmt = db.query(Ticket).order_by(Ticket.id.desc())
    if status:
        stmt = stmt.filter(Ticket.status == status)
    rows = stmt.limit(limit).all()
    return {
        "tickets": [
            {
                "ticket_id": t.ticket_id,
                "user_id": t.user_id,
                "session_id": t.session_id,
                "category": t.category,
                "status": t.status,
                "description": t.description,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in rows
        ]
    }
