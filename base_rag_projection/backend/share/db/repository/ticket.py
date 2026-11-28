# repository/ticket.py —— 工单表数据库操作（只做 CRUD，不做业务判断）

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Ticket


def _generate_ticket_no() -> str:
    """生成工单号：TKT-时间戳-短随机码

    为什么要带随机码：
      只用秒级时间戳，同一秒内并发提交两张工单就会撞号，
      而 ticket_id 有唯一约束，会直接抛 IntegrityError。
      4 位随机码把碰撞概率降到可以忽略，又不会让工单号长得没法看。
    """
    return f"TKT-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"


def create_ticket(db: Session, user_id: int, session_id: int, description: str,
                  category: str, status: str, ticket_id: str | None = None) -> Ticket:
    """创建工单"""
    ticket = Ticket(
        ticket_id=ticket_id or _generate_ticket_no(),
        user_id=user_id,
        session_id=session_id,
        description=description,
        category=category,
        status=status,
    )
    db.add(ticket)
    db.commit()
    db.refresh(ticket)
    return ticket


def update_ticket(db: Session, user_id: int, ticket_id: str, status: str) -> Ticket | None:
    """更新工单状态"""
    ticket = get_ticket_by_id(db, user_id=user_id, ticket_id=ticket_id)
    if ticket is None:
        return None
    ticket.status = status
    db.commit()
    db.refresh(ticket)
    return ticket


def get_ticket_by_id(db: Session, user_id: int, ticket_id: str) -> Ticket | None:
    """根据用户 ID 和工单号获取工单"""
    stmt = select(Ticket).where(Ticket.user_id == user_id, Ticket.ticket_id == ticket_id)
    return db.execute(stmt).scalars().first()


def get_tickets_by_user_id(db: Session, user_id: int) -> list[Ticket]:
    """根据用户 ID 获取所有工单"""
    stmt = select(Ticket).where(Ticket.user_id == user_id)
    return list(db.execute(stmt).scalars().all())
