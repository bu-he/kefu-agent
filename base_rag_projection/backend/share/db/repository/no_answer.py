# repository/no_answer.py —— 未回复问题表数据库操作
#
# 这张表是客服系统里最容易被忽略、但运营价值最高的一环：
#   它记录「AI 答不上来的问题」，形成知识库待补清单。
#   用户提问 → 失败归因 → 补文档 → 命中率提升 —— 闭环就靠它。

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import NoAnswerQuestion


def add_no_answer_question(db: Session, question: str, user_id: int, session_id: int) -> NoAnswerQuestion:
    """记录一条未回复问题"""
    no_answer_question = NoAnswerQuestion(
        user_id=user_id, session_id=session_id, question=question
    )
    db.add(no_answer_question)
    db.commit()
    db.refresh(no_answer_question)
    return no_answer_question


def get_no_answer_questions(db: Session) -> list[NoAnswerQuestion]:
    """获取全部未回复问题（供知识库运营查看）"""
    stmt = select(NoAnswerQuestion).order_by(NoAnswerQuestion.id)
    return list(db.execute(stmt).scalars().all())
