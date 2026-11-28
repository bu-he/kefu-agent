# share/db/models/message.py —— 消息表

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    # 用户这一轮附带图片的相对路径（相对 chat_image_dir，如 "15/ab12cd.png"）。
    #
    # 为什么不把图片塞进 content：base64 会让消息体积膨胀 33%，历史一加载就是几 MB；
    # 也不直接存 data URL：数据库会变成"图片仓库"，备份和查询都变慢。
    # 存文件 + 存路径，前端通过带鉴权的 /message/image/{id} 取图。
    image_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.now,
    )
