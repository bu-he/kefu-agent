# api/router/feedback.py —— 用户反馈（👍 / 👎）
#
# 为什么需要它：
#   转人工率、未解决率都是"系统的自我评价"。
#   用户点的那一下才是真正的外部信号 —— 也是看板上唯一无法自己刷的指标。

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from modules.auth.dependencies import get_current_user
from share.db.database import get_db
from modules.conversation.service import ConversationService
from share.db import repository as ops_repo
from schemas.ops import FeedbackRequest, FeedbackResponse

conversation_service = ConversationService()
router = APIRouter(prefix="/feedback", tags=["feedback"])


@router.post("", response_model=FeedbackResponse)
def create_feedback(
    request: FeedbackRequest,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """提交对某一轮回答的反馈

    校验会话归属：只能评价自己会话里的回答。
    """
    session = conversation_service.get_owned_session(
        db, request.session_id, current_user.id
    )

    row = ops_repo.create_feedback(
        db,
        session_id=session.id,
        user_id=current_user.id,
        rating=request.rating,
        comment=request.comment,
        question=request.question or "",
        answer=request.answer or "",
    )
    return FeedbackResponse(feedback_id=row.id)
