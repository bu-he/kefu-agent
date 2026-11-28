# share/db/models/user.py —— 用户表

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(225), nullable=False)
    # 角色（RBAC）：
    #   user   = 普通用户，只能聊自己的会话、看自己的工单
    #   seater = 坐席，可看待审批列表、审批工单、看运营看板
    #   admin  = 管理员，等同 seater + 后续可加系统配置权限
    # server_default 是为了老库兼容：SQLite 的 ALTER TABLE ADD COLUMN 必须给默认值
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="user", server_default="user")
