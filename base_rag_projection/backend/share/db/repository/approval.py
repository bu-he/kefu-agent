# repository/approval.py —— 人工审批表数据库操作
#
# 这是 Human-in-the-loop 的「人工侧数据入口」：
# Agent 挂起的操作都躺在这里等人处理。

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..models import TicketApproval


def get_pending_approvals(db: Session) -> list:
    """获取所有待审批项（供坐席工作台展示）"""
    stmt = (
        select(TicketApproval)
        .where(TicketApproval.status == "pending")
        .order_by(TicketApproval.created_at.asc())
    )
    return list(db.execute(stmt).scalars().all())


def get_processed_approvals(db: Session, limit: int = 10) -> list:
    """最近**已处理**的审批单（approved / rejected / orphaned）

    为什么单独一个查询：待审批列表只查 pending，处理完的单会"消失"，
    坐席回看"我刚刚批了什么、建了哪张工单"时需要这个。
    """
    stmt = (
        select(TicketApproval)
        .where(TicketApproval.status.in_(["approved", "rejected", "orphaned"]))
        .order_by(TicketApproval.updated_at.desc())
        .limit(limit)
    )
    return list(db.execute(stmt).scalars().all())


def expire_approvals_for_session(db: Session, session_id: int, reason: str = "") -> int:
    """把某会话下所有 pending 审批单标记为失效（orphaned）

    什么时候用：坐席点了"通过/拒绝"，但服务端找不到这张单对应的**挂起状态**
    （检查点丢了 / 服务重启过 / 换了解释器）。此时这张单永远不可能被恢复，
    如果继续留在待审批队列里，坐席会反复点、反复失败 —— 必须让它退出队列。

    为什么直接 UPDATE 而不是先查再改：
      和审批幂等的思路一致 —— 只改 status='pending' 的行，天然不会覆盖已处理的结论。
    """
    result = db.execute(
        update(TicketApproval)
        .where(TicketApproval.session_id == session_id, TicketApproval.status == "pending")
        .values(status="orphaned", comment=reason[:200])
    )
    db.commit()
    return result.rowcount or 0
