# schemas/handoff.py —— 人工接管的出入参
#
# 为什么单独一个文件：
#   这套接口面向"坐席服务用户"这个场景，和 /agent/*（AI 对话）、
#   /ops/*（运营看板）是三种不同的角色契约，混在一起会更难读。

from datetime import datetime

from pydantic import BaseModel, Field


class QueueItem(BaseModel):
    """排队中的会话（坐席工作台的待接入列表）"""
    session_id: int
    user_id: int
    username: str = ""
    # 已经等了多少秒：坐席最关心的是"谁等最久"
    waiting_seconds: int = 0
    handoff_at: datetime | None = None
    # 用户最后一句是什么：让坐席接之前就知道大概是什么事
    last_message: str = ""
    last_role: str = ""


class QueueResponse(BaseModel):
    items: list[QueueItem]
    waiting_count: int = 0


class SessionBrief(BaseModel):
    """坐席正在服务的会话"""
    session_id: int
    user_id: int
    mode: str
    handoff_at: datetime | None = None
    last_message: str = ""


class MineResponse(BaseModel):
    items: list[SessionBrief]


class MessageItem(BaseModel):
    """对话里的一条消息（坐席侧视图）"""
    id: int
    role: str                     # user / assistant / seater / system
    content: str
    created_at: datetime
    image_url: str | None = None


class ConversationResponse(BaseModel):
    session_id: int
    mode: str
    user_id: int
    assigned_seater_id: int | None = None
    messages: list[MessageItem]


class HandoffStateResponse(BaseModel):
    """用户端轮询用：我现在是 AI 服务、还是在排队、还是已经有坐席了"""
    session_id: int
    mode: str
    seater_name: str | None = None
    waiting_seconds: int = 0


class ActiveHandoffResponse(BaseModel):
    """"我有没有会话正在等人工"——用来在任意页面提示用户

    没有的话 session_id 为 None（前端据此不显示提示条）。
    """
    session_id: int | None = None
    mode: str = "none"
    seater_name: str | None = None
    waiting_seconds: int = 0


class ReplyRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000, description="坐席回复内容")


class ReplyResponse(BaseModel):
    message_id: int
    mode: str


class UserMessageRequest(BaseModel):
    session_id: int = Field(..., gt=0)
    content: str = Field(..., min_length=1, max_length=2000)
