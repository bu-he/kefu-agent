# repository/user.py —— 用户表数据库操作（只做 CRUD，不做业务判断）

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import User


def create_user(db: Session, username: str, password_hash: str) -> User:
    """创建用户"""
    user = User(username=username, password_hash=password_hash)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def get_user_by_id(db: Session, user_id: int) -> User | None:
    """根据 ID 获取用户，如果用户不存在，返回 None"""
    return db.get(User, user_id)


def get_user_by_username(db: Session, username: str) -> User | None:
    """根据用户名获取用户，如果用户不存在，返回 None"""
    stmt = select(User).where(User.username == username)
    return db.execute(stmt).scalars().first()


def list_users(db: Session) -> list[User]:
    """获取所有用户"""
    stmt = select(User).order_by(User.id)
    return list(db.execute(stmt).scalars().all())
