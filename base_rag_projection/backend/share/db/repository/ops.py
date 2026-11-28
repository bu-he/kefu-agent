# repository/ops.py —— 运营数据表的数据库操作（只做 CRUD）

from sqlalchemy.orm import Session

from ..models import Feedback


def create_feedback(db: Session, user_id: int, session_id: int, rating: int,
                    comment: str | None = None, question: str = "",
                    answer: str = "") -> Feedback:
    """写入一条用户反馈"""
    row = Feedback(
        session_id=session_id,
        user_id=user_id,
        rating=rating,
        comment=comment,
        question=question,
        answer=answer,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
