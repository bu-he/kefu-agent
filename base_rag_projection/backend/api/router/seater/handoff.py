# api/router/handoff.py —— 人工接管（会话级 HITL）
#
# 为什么需要这套接口（它补的是"转人工"的最后一环）：
#   之前的"转人工"只有一句话术，没有队列、没有坐席端、没人真的接——
#   面试官一问"转过去谁在接"就露馅。
#   这里把"转人工"做成真实流程：排队 → 坐席认领 → 双向对话 → 结单。
#
# 角色边界：
#   · 用户侧只有 /state（看自己会话状态）和 /user-message（在人工会话里发言）
#   · 队列、认领、回复、结单全部 require_seater
#
# 分层：本文件只做参数接收、鉴权、响应拼装；
#       状态机与归属校验在 HandoffService，数据库操作在 repository。
#
# 为什么不用 WebSocket：
#   MVP 用"轮询 + POST"就够了（1~2 秒一次），实现简单、断线自动恢复。
#   真要做实时推送，把这套接口的读路径换成 WS 广播即可，数据模型不用动。

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from modules.auth.dependencies import get_current_user
from modules.auth.roles import require_seater
from share.db.database import get_db
from share.db.models import Message
from modules.handoff.service import HandoffService
from schemas.handoff import (
    ActiveHandoffResponse,
    ConversationResponse,
    HandoffStateResponse,
    MessageItem,
    MineResponse,
    QueueItem,
    QueueResponse,
    ReplyRequest,
    ReplyResponse,
    UserMessageRequest,
)

router = APIRouter(prefix="/handoff", tags=["handoff"])
handoff_service = HandoffService()


def _to_items(rows: list[Message]) -> list[MessageItem]:
    """ORM → 响应对象（图片仍然只给带鉴权的地址）"""
    return [
        MessageItem(
            id=m.id,
            role=m.role,
            content=m.content,
            created_at=m.created_at,
            # 复用已有的图片鉴权接口：坐席本身有权限看用户发的图
            image_url=f"/message/image/{m.id}" if getattr(m, "image_path", None) else None,
        )
        for m in rows
    ]


# ── 坐席侧 ────────────────────────────────────────────────

@router.get("/queue", response_model=QueueResponse)
def get_queue(db: Session = Depends(get_db), seater=Depends(require_seater)):
    """待接入队列（先来先服务）

    每条带"用户最后一句"，坐席接之前就知道大概是什么事，
    不用点进去再翻历史。
    """
    items, waiting_count = handoff_service.list_queue(db)
    return QueueResponse(
        items=[
            QueueItem(
                session_id=i["session"].id,
                user_id=i["session"].user_id,
                username=i["username"],
                waiting_seconds=i["waiting_seconds"],
                handoff_at=i["session"].handoff_at,
                last_message=i["last_message"],
                last_role=i["last_role"],
            )
            for i in items
        ],
        waiting_count=waiting_count,
    )


@router.get("/mine", response_model=MineResponse)
def get_mine(db: Session = Depends(get_db), seater=Depends(require_seater)):
    """我正在服务的会话

    预览同样用"用户最后一句"：最后一条可能是系统提示（坐席已接入）或坐席自己的回复，
    对"我该继续处理什么"没有帮助。
    """
    items = handoff_service.list_mine(db, seater.id)
    return MineResponse(items=[
        {
            "session_id": i["session"].id,
            "user_id": i["session"].user_id,
            "mode": i["session"].mode,
            "handoff_at": i["session"].handoff_at,
            "last_message": i["last_message"],
        }
        for i in items
    ])


@router.post("/claim/{session_id}", response_model=ReplyResponse)
def claim(session_id: int, db: Session = Depends(get_db), seater=Depends(require_seater)):
    """认领会话（原子操作）

    两个坐席同时点"接入"时，只有一个能成功 —— 靠 UPDATE ... WHERE mode='waiting'。
    抢不到的人会收到 409，而不是"两个人都以为自己在服务"。
    """
    msg, mode = handoff_service.claim(db, session_id, seater)
    return ReplyResponse(message_id=msg.id, mode=mode)


@router.get("/conversation/{session_id}", response_model=ConversationResponse)
def get_conversation(session_id: int, db: Session = Depends(get_db),
                     seater=Depends(require_seater)):
    """坐席看某会话的完整对话（AI 历史 + 人工消息）"""
    session, rows = handoff_service.get_conversation(db, session_id, seater)
    return ConversationResponse(
        session_id=session_id,
        mode=session.mode,
        user_id=session.user_id,
        assigned_seater_id=session.assigned_seater_id,
        messages=_to_items(rows),
    )


@router.post("/reply/{session_id}", response_model=ReplyResponse)
def reply(session_id: int, request: ReplyRequest,
          db: Session = Depends(get_db), seater=Depends(require_seater)):
    """坐席回复用户

    只能回复"自己接的"会话，否则 A 坐席可以替 B 坐席说话。
    """
    msg, mode = handoff_service.reply(db, session_id, seater, request.content.strip())
    return ReplyResponse(message_id=msg.id, mode=mode)


@router.post("/close/{session_id}", response_model=ReplyResponse)
def close(session_id: int, db: Session = Depends(get_db), seater=Depends(require_seater)):
    """结单：人工 → 结束

    结单只改会话状态，不改 AI 的可用性 —— 用户下次提问仍然走 AI。
    """
    msg, mode = handoff_service.close(db, session_id, seater)
    return ReplyResponse(message_id=msg.id, mode=mode)


# ── 用户侧 ────────────────────────────────────────────────

@router.get("/my-active", response_model=ActiveHandoffResponse)
def my_active(db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    """我有没有会话正在排队/人工服务中？

    为什么需要这个接口：
      用户可能同时开着好几个会话（不同浏览器窗口 / 无痕 / 换过地址，
      localStorage 里的"上次会话"是各记各的）。人工接管只发生在其中一个会话里，
      用户盯着另一个会话时，完全不知道坐席已经在找他。
      前端拿这个接口做"全局提示条 + 一键跳转"。
    """
    info = handoff_service.my_active(db, current_user.id)
    if info is None:
        return ActiveHandoffResponse()

    session = info["session"]
    return ActiveHandoffResponse(
        session_id=session.id,
        mode=session.mode,
        seater_name=info["seater_name"],
        waiting_seconds=info["waiting_seconds"],
    )


@router.get("/state/{session_id}", response_model=HandoffStateResponse)
def get_state(session_id: int, db: Session = Depends(get_db),
              current_user=Depends(get_current_user)):
    """用户端轮询：我现在是 AI、排队中，还是已经有坐席？

    只允许看自己的会话；坐席也能看（排查问题）。
    """
    info = handoff_service.get_state(db, session_id, current_user)
    session = info["session"]
    return HandoffStateResponse(
        session_id=session_id,
        mode=session.mode,
        seater_name=info["seater_name"],
        waiting_seconds=info["waiting_seconds"],
    )


@router.post("/user-message", response_model=ReplyResponse)
def user_message(request: UserMessageRequest, db: Session = Depends(get_db),
                 current_user=Depends(get_current_user)):
    """用户在"人工会话"里发言

    为什么不让它走 /agent/stream：
      一旦坐席接管，AI 必须**闭嘴**。如果用户消息还去跑图，
      会出现"坐席和 AI 同时回答"的混乱。
      所以前端在 mode != ai 时改调这个接口，只入库、不跑图。
    """
    msg, mode = handoff_service.user_message(
        db, request.session_id, current_user.id, request.content.strip()
    )
    return ReplyResponse(message_id=msg.id, mode=mode)
