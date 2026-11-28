from datetime import datetime
from pydantic import BaseModel, Field


class TicketResponse(BaseModel):
    """工单信息（直接从 ORM 对象转换）"""
    id: int
    ticket_id: str = Field(..., description="工单号")
    session_id: int
    description: str = Field(..., description="工单描述")
    category: str = Field(..., description="工单分类：咨询/投诉/退款/故障")
    status: str = Field(..., description="工单状态：pending/processing/closed")
    created_at: datetime

    class Config:
        from_attributes = True   # 允许直接从 SQLAlchemy 对象构造


class TicketCreateResponse(BaseModel):
    """创建工单响应"""
    ticket: TicketResponse


class TicketListResponse(BaseModel):
    """工单列表响应"""
    tickets: list[TicketResponse]


class ApprovalResponse(BaseModel):
    """待审批项（坐席工作台用）"""
    approval_id: int
    session_id: int
    action: str
    status: str
    category: str | None = None
    description: str | None = None
    question: str | None = None
    created_at: datetime
    # 已处理的单子补这两个字段：坐席要能回看"我批了什么、建了哪张工单"
    ticket_id: str | None = None
    comment: str | None = None
    updated_at: datetime | None = None


class ApprovalListResponse(BaseModel):
    """待审批列表"""
    approvals: list[ApprovalResponse]
