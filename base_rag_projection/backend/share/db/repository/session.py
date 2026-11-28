# repository/session.py —— 会话表数据库操作（只做 CRUD，不做业务判断）

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import ChatSession, Message


def create_session(db: Session, user_id: int, title: str | None = None) -> ChatSession:
    session = ChatSession(user_id=user_id, title=title)
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def get_session_by_id(db: Session, session_id: int) -> ChatSession | None:
    return db.get(ChatSession, session_id)


def get_sessions_by_user(db: Session, user_id: int) -> list[ChatSession]:
    stmt = (
        select(ChatSession)
        .where(ChatSession.user_id == user_id)
        .order_by(ChatSession.updated_at.desc())
    )
    return list(db.execute(stmt).scalars().all())


def get_session_by_id_and_user(db: Session, session_id: int, user_id: int) -> ChatSession | None:
    """根据会话 ID 和用户 ID 获取会话（归属校验）"""
    stmt = select(ChatSession).where(
        ChatSession.id == session_id,
        ChatSession.user_id == user_id,
    )
    return db.execute(stmt).scalars().first()


def update_session_title(db: Session, session_id: int, user_id: int, title: str) -> ChatSession | None:
    session = get_session_by_id_and_user(db, session_id, user_id)
    if session is None:
        return None
    session.title = title
    db.commit()
    db.refresh(session)
    return session


def touch_session(db: Session, session_id: int, user_id: int) -> bool:
    session = get_session_by_id_and_user(db, session_id, user_id)
    if session is None:
        return False
    session.updated_at = datetime.now()
    db.commit()
    return True


def delete_session(db: Session, session_id: int, user_id: int) -> bool:
    session = get_session_by_id_and_user(db, session_id, user_id)
    if session is None:
        return False

    # 会话删了，消息必须一起删，否则会留下一堆挂不到会话上的孤儿行
    db.execute(delete(Message).where(Message.session_id == session_id))
    db.delete(session)
    db.commit()
    return True
