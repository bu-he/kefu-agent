# api/router/ticket.py —— 工单接口
#
# 说明：工单主要由 Agent 在对话过程中自动创建（投诉/退款 → 审批通过 → 落库）。
# 这里提供的是「人主动操作」的接口：查工单、看详情、坐席工作台看待审批。

import json

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from modules.auth.dependencies import get_current_user
from modules.auth.roles import require_seater
from share.db.database import get_db
from modules.conversation.service import ConversationService
from schemas.ticket import (
    ApprovalListResponse,
    ApprovalResponse,
    TicketCreateResponse,
    TicketListResponse,
    TicketResponse,
)

conversation_service = ConversationService()
router = APIRouter(prefix="/ticket", tags=["ticket"])


@router.post("/create/{session_id}", response_model=TicketCreateResponse)
def create_ticket(session_id: int, db: Session = Depends(get_db),
                  current_user=Depends(get_current_user)):
    """手动创建工单

    注意 status 由后端定，不让前端传：
    工单状态是业务状态机的一部分，交给调用方填容易被塞进非法值。
    """
    ticket = conversation_service.create_ticket(
        db,
        user_id=current_user.id,
        session_id=session_id,
        description="用户手动创建的工单",
        category="咨询",
        status="pending",
    )
    return TicketCreateResponse(ticket=TicketResponse.model_validate(ticket))


@router.get("/list", response_model=TicketListResponse)
def list_tickets(db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """当前用户的工单列表"""
    tickets = conversation_service.get_tickets_by_user_id(db, user_id=current_user.id)
    return TicketListResponse(
        tickets=[TicketResponse.model_validate(t) for t in tickets]
    )


@router.get("/detail/{ticket_id}", response_model=TicketResponse)
def get_ticket_detail(ticket_id: str, db: Session = Depends(get_db),
                      current_user=Depends(get_current_user)):
    """工单详情（只能查自己的，防止越权）"""
    ticket = conversation_service.get_ticket_detail(
        db, user_id=current_user.id, ticket_id=ticket_id
    )
    return TicketResponse.model_validate(ticket)


@router.get("/approvals", response_model=ApprovalListResponse)
def list_approvals(db: Session = Depends(get_db), current_user=Depends(require_seater)):
    """待人工审批列表（坐席工作台）

    这是 Human-in-the-loop 的「人工侧入口」：
    Agent 挂起的工单都躺在这里等人处理。
    payload 是 JSON 字符串，这里解析成可读字段返回。

    权限：**仅坐席/管理员**（require_seater）。
      这条以前是普通登录就能看，等于把所有用户的待审批内容暴露给任何人 ——
      现在改成 403。
    """
    approvals = conversation_service.list_pending_approvals(db)
    items = []
    for approval in approvals:
        try:
            payload = json.loads(approval.payload or "{}")
        except json.JSONDecodeError:
            payload = {}
        items.append(ApprovalResponse(
            approval_id=approval.id,
            session_id=approval.session_id,
            action=approval.action,
            status=approval.status,
            category=payload.get("category"),
            description=payload.get("description"),
            question=payload.get("question"),
            created_at=approval.created_at,
            ticket_id=approval.ticket_id,
            comment=approval.comment,
            updated_at=approval.updated_at,
        ))
    return ApprovalListResponse(approvals=items)


@router.get("/approvals/history", response_model=ApprovalListResponse)
def list_approval_history(limit: int = Query(10, ge=1, le=50),
                          db: Session = Depends(get_db),
                          current_user=Depends(require_seater)):
    """最近**已处理**的审批（坐席工作台）

    为什么需要它：审批通过后这条单会离开"待审批"队列（这是正确的），
    但坐席会想回看"我刚才批了什么、建了哪张工单"。没有这个列表，
    界面上的感觉就是"批完之后什么都没了"。
    """
    approvals = conversation_service.list_processed_approvals(db, limit=limit)
    items = []
    for approval in approvals:
        try:
            payload = json.loads(approval.payload or "{}")
        except json.JSONDecodeError:
            payload = {}
        items.append(ApprovalResponse(
            approval_id=approval.id,
            session_id=approval.session_id,
            action=approval.action,
            status=approval.status,
            category=payload.get("category"),
            description=payload.get("description"),
            question=payload.get("question"),
            created_at=approval.created_at,
            ticket_id=approval.ticket_id,
            comment=approval.comment,
            updated_at=approval.updated_at,
        ))
    return ApprovalListResponse(approvals=items)
