from fastapi import Depends, APIRouter
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from modules.auth.dependencies import get_current_user
from modules.auth.roles import SEATER_ROLES, role_of
from share.db.database import get_db
from share.db.models import ChatSession, Message
from modules.conversation.service import ConversationService
from core.exceptions import NotFoundError
from schemas.chat import MessageResponse

conversation_service = ConversationService()

router = APIRouter(prefix="/message", tags=["message"])


@router.get("/{session_id}", response_model=list[MessageResponse])
def get_messages(session_id: int, db: Session = Depends(get_db),
                 current_user=Depends(get_current_user)):
    """会话的历史消息（含用户发过的图片）

    图片不塞进 content：
      · 一条 base64 图片能让消息膨胀数百 KB，历史一加载就是几 MB；
      · 也会污染给 LLM 看的对话历史。
    所以只返回一个**带鉴权的地址** /message/image/{id}，由浏览器按需加载、缓存。
    """
    messages = conversation_service.get_messages(
        db, user_id=current_user.id, session_id=session_id
    )
    return [
        MessageResponse(
            id=m.id,
            role=m.role,
            content=m.content,
            created_at=m.created_at,
            image_url=f"/message/image/{m.id}" if getattr(m, "image_path", None) else None,
        )
        for m in messages
    ]


@router.get("/image/{message_id}")
def get_message_image(message_id: int, db: Session = Depends(get_db),
                      current_user=Depends(get_current_user)):
    """取某条消息的图片（需要登录 + 会话归属校验）

    为什么不用静态目录直出：
      图片是私聊内容，URL 一旦泄露（截图、日志、转发）就能被任何人访问。
      走鉴权接口，至少要求"你是这条会话的主人（或坐席）"。
    """
    from modules.agent.chat_images import resolve_chat_image

    msg = db.get(Message, message_id)
    if msg is None or not getattr(msg, "image_path", None):
        raise NotFoundError("图片不存在")

    session = db.get(ChatSession, msg.session_id)
    if session is None:
        raise NotFoundError("图片不存在")

    # 自己的图，或坐席（要看清用户拍的东西才能处理工单）
    if session.user_id != current_user.id and role_of(current_user) not in SEATER_ROLES:
        raise NotFoundError("图片不存在")

    path = resolve_chat_image(msg.image_path)
    if path is None:
        raise NotFoundError("图片文件已丢失")

    # 内容不会变，允许浏览器缓存一天，省掉重复请求
    return FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})


@router.delete("/{message_id}")
def delete_message(message_id: int, db: Session = Depends(get_db),
                   current_user=Depends(get_current_user)):

        result = conversation_service.delete_message(
            db, user_id=current_user.id, message_id=message_id)
        if result:
            return {"message": "消息删除成功"}
