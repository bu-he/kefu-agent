# repository/message.py —— 消息表数据库操作（只做 CRUD，不做业务判断）

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ChatSession, Message


def get_message_by_id_and_user(db: Session, message_id: int, user_id: int):
    stmt = (
        select(Message)
        .join(ChatSession, Message.session_id == ChatSession.id)
        .where(Message.id == message_id, ChatSession.user_id == user_id)
    )
    return db.execute(stmt).scalars().first()


def add_message(db: Session, session_id: int, role: str, content: str,
                image_path: str | None = None) -> Message:
    """写一条消息

    image_path：用户这条消息附带的图片（相对 chat_image_dir 的路径）。
      为什么单独一列而不是拼进 content：
        content 要原样展示、还要给 LLM 当历史用，塞进 "![img](/xxx)" 会让模型看到一堆噪音。
    """
    msg = Message(session_id=session_id, role=role, content=content, image_path=image_path)
    db.add(msg)
    db.commit()
    db.refresh(msg)
    return msg


def get_messages(db: Session, session_id: int) -> list[Message]:
    stmt = (
        select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.created_at.asc())
    )
    return list(db.execute(stmt).scalars().all())


def get_recent_messages(db: Session, session_id: int, limit: int = 20) -> list[Message]:
    stmt = (
        select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.created_at.desc())
        .limit(limit)
    )
    return list(reversed(list(db.execute(stmt).scalars().all())))


def delete_message(db: Session, message_id: int, user_id: int) -> bool:
    """删除消息"""
    message = get_message_by_id_and_user(db, message_id, user_id)
    if message is None:
        return False
    db.delete(message)
    db.commit()
    return True
