# repository/handoff.py —— 人工接管（会话级 HITL）的数据库操作
#
# 状态机：
#   ai ──用户要人工 / 答不出来──▶ waiting ──坐席认领──▶ human ──结单──▶ closed
#
# 为什么这里有"条件更新"而不是纯 CRUD：
#   1. waiting 是个**队列**，坐席要能看到"还有几个人在等、等了多久"；
#   2. 认领必须原子 —— 两个坐席同时点"接入"，只能有一个成功，
#      否则会出现"两个人都以为自己在服务同一个用户"。
#   这种原子 CAS 必须写在 UPDATE 的 WHERE 里，留在数据库层才安全；
#   "失败后抛什么异常、写什么系统消息"属于业务规则，放在 service 层。

from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..models import ChatSession, Message

MODE_AI = "ai"
MODE_WAITING = "waiting"
MODE_HUMAN = "human"
MODE_CLOSED = "closed"


def mark_session_waiting(db: Session, session_id: int) -> bool:
    """进入人工队列：ai / closed → waiting

    ★ 为什么 closed 也算：
      用户一次会话可能反复找人工（先找了一次、结单了、过一会儿又要找）。
      如果只允许 ai → waiting，第二次转人工就会被静默拒绝，
      用户看到的现象是"点了转人工没反应、后面一直不回"。
      所以在 closed 状态下也要能重新排队，并把上次的坐席/结单时间清掉。

    幂等：waiting / human 状态下不改（已经在队列里或在服务中，重复入队会让
    坐席列表里出现同一条会话两次）。
    """
    result = db.execute(
        update(ChatSession)
        .where(ChatSession.id == session_id,
               ChatSession.mode.in_([MODE_AI, MODE_CLOSED]))
        .values(
            mode=MODE_WAITING,
            handoff_at=datetime.now(),
            # 重新排队 = 重新开始，上一次的归属和时间必须清掉，
            # 否则会显示"已由 seat01 服务"却还在排队
            assigned_seater_id=None,
            closed_at=None,
        )
    )
    db.commit()
    return (result.rowcount or 0) == 1



def expire_waiting_timeouts(db: Session, timeout: timedelta) -> list[tuple[int, int]]:
    """把排队超时的会话转回 ai，返回 [(session_id, user_id), ...]

    为什么在 Python 里算 cutoff：
      SQLite 没有 interval 类型，`handoff_at + timedelta` 在 SQL 端不可靠。
      先算出"截止时刻"，再拿它和 handoff_at 直接比较。

    为什么 UPDATE 里再带一次 mode == waiting：
      和 claim_session 的 CAS 互斥。坐席恰好在这期间点了"接入"，
      会话已经是 human，这里就不会把刚接的人踢掉。
    """
    cutoff = datetime.now() - timeout
    rows = list(db.execute(
        select(ChatSession.id, ChatSession.user_id).where(
            ChatSession.mode == MODE_WAITING,
            ChatSession.handoff_at.is_not(None),
            ChatSession.handoff_at < cutoff,
        )
    ).all())
    if not rows:
        return []

    db.execute(
        update(ChatSession)
        .where(
            ChatSession.id.in_([r[0] for r in rows]),
            ChatSession.mode == MODE_WAITING,
        )
        .values(mode=MODE_AI, handoff_at=None, assigned_seater_id=None)
    )
    db.commit()
    return [(r[0], r[1]) for r in rows]
    
 

               
    
    


def reopen_session_for_ai(db: Session, session_id: int) -> bool:
    """closed → ai：人工服务结束后，用户又开始问问题，会话回到 AI 接待

    为什么要显式转回：
      closed 只是"人工服务已结束"，不是"这个会话作废"。
      用户接着提问时，如果 mode 还停在 closed，界面上会一直显示"已结束"，
      而且再点转人工也容易被状态判断挡住。转回 ai 语义最干净。
    """
    result = db.execute(
        update(ChatSession)
        .where(ChatSession.id == session_id, ChatSession.mode == MODE_CLOSED)
        .values(mode=MODE_AI, assigned_seater_id=None, closed_at=None)
    )
    db.commit()
    return (result.rowcount or 0) == 1


def claim_session(db: Session, session_id: int, seater_id: int) -> bool:
    """坐席认领会话：waiting → human（原子）

    为什么用 CAS：两个坐席同时点"接入"时，只允许一个 rowcount=1。
    直接"先查 mode 再改"会两个都通过检查，最后两个人都以为自己接了。
    """
    result = db.execute(
        update(ChatSession)
        .where(
            ChatSession.id == session_id,
            ChatSession.mode == MODE_WAITING,
            ChatSession.assigned_seater_id.is_(None),
        )
        .values(
            mode=MODE_HUMAN,
            assigned_seater_id=seater_id,
            handoff_at=ChatSession.handoff_at,   # 保留原始排队时间，用于统计等待时长
        )
    )
    db.commit()
    return (result.rowcount or 0) == 1


def close_session(db: Session, session_id: int, seater_id: int | None = None) -> bool:
    """结单：human → closed

    seater_id 传了就要校验"是不是我接的这单"，避免 A 坐席关掉 B 正在服务的会话。
    """
    stmt = (
        update(ChatSession)
        .where(ChatSession.id == session_id, ChatSession.mode == MODE_HUMAN)
        .values(mode=MODE_CLOSED, closed_at=datetime.now())
    )
    if seater_id is not None:
        stmt = stmt.where(ChatSession.assigned_seater_id == seater_id)

    result = db.execute(stmt)
    db.commit()
    return (result.rowcount or 0) == 1


def list_waiting_sessions(db: Session, limit: int = 50) -> list:
    """排队中的会话（坐席工作台）

    按 handoff_at 升序：先来的先服务（FIFO），避免有人一直等到最后。
    """
    stmt = (
        select(ChatSession)
        .where(ChatSession.mode == MODE_WAITING)
        .order_by(ChatSession.handoff_at.asc())
        .limit(limit)
    )
    return list(db.execute(stmt).scalars().all())


def list_seater_sessions(db: Session, seater_id: int, limit: int = 20) -> list:
    """某坐席正在服务的会话（human）"""
    stmt = (
        select(ChatSession)
        .where(ChatSession.mode == MODE_HUMAN, ChatSession.assigned_seater_id == seater_id)
        .order_by(ChatSession.handoff_at.asc())
        .limit(limit)
    )
    return list(db.execute(stmt).scalars().all())


def get_session(db: Session, session_id: int) -> ChatSession | None:
    """按 id 取会话（不做归属校验，调用方自己判断）"""
    return db.get(ChatSession, session_id)


def last_message(db: Session, session_id: int) -> Message | None:
    """取会话最后一条消息（通用）"""
    stmt = (
        select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.id.desc())
        .limit(1)
    )
    return db.execute(stmt).scalars().first()


def last_user_message(db: Session, session_id: int) -> Message | None:
    """取会话最后一条**用户**消息

    为什么队列预览要用它而不是"最后一条消息"：
      转人工那一刻，最后一条是 AI 的"正在为您转接…"，
      坐席在队列里看到的全是这句套话，等于没信息。
      坐席真正想先知道的是"用户到底说了什么"。
    """
    stmt = (
        select(Message)
        .where(Message.session_id == session_id, Message.role == "user")
        .order_by(Message.id.desc())
        .limit(1)
    )
    return db.execute(stmt).scalars().first()


def get_active_handoff_session(db: Session, user_id: int) -> ChatSession | None:
    """某用户当前"正在排队或人工服务中"的会话（最多一条）

    为什么需要它：一个人可能开了好几个会话（尤其换了地址/无痕窗口，
    localStorage 里的"上次会话"是各自记的）。人工接管只发生在**其中一个**会话里，
    如果用户正盯着别的会话，就完全看不到坐席在找他。
    """
    stmt = (
        select(ChatSession)
        .where(
            ChatSession.user_id == user_id,
            ChatSession.mode.in_([MODE_WAITING, MODE_HUMAN]),
        )
        .order_by(ChatSession.handoff_at.desc())
        .limit(1)
    )
    return db.execute(stmt).scalars().first()


def waiting_count(db: Session) -> int:
    """当前排队人数（运营指标 / 坐席列表角标）"""
    return db.query(func.count(ChatSession.id)).filter(
        ChatSession.mode == MODE_WAITING
    ).scalar() or 0
