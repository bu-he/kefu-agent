# modules/handoff/service.py —— 人工接管（会话级 HITL）的业务层
#
# 从 modules/conversation/service.py 拆分出来：
#   conversation 负责"会话/消息/工单"这类通用能力，
#   handoff      负责"排队 → 认领 → 人工对话 → 结单"这套状态机。
# 两者共用 ConversationService 写消息，但状态判断只属于 handoff。
#
# 状态机：
#   ai ──用户要人工 / 答不出来──▶ waiting ──坐席认领──▶ human ──结单──▶ closed

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from config.logger import logger
from config.settings import Settings
from core.exceptions import ConflictError, ForbiddenError, NotFoundError
from modules.conversation.service import ConversationService
from share.db import repository as repo

settings = Settings()


def _seconds_since(when: datetime | None) -> int:
    """距离某个时间点过去了多少秒（排队时长 / 等待时长）"""
    if when is None:
        return 0
    return max(0, int((datetime.now() - when).total_seconds()))


class HandoffService:
    """人工接管（会话级 HITL）的业务规则

    状态机：
      ai ──用户要人工 / 答不出来──▶ waiting ──坐席认领──▶ human ──结单──▶ closed
    """

    def __init__(self):
        self._conversation = ConversationService()

    def _username(self, db: Session, user_id: int | None) -> str:
        if not user_id:
            return ""
        user = repo.get_user_by_id(db, user_id)
        return user.username if user else ""

    def list_queue(self, db: Session) -> tuple[list[dict], int]:
        """待接入队列（先来先服务）

        每条带"用户最后一句"，坐席接之前就知道大概是什么事，
        不用点进去再翻历史。
        """
        # 先把超时的清掉，否则队列里会出现"已经没人管"的幽灵会话
        self.sweep_waiting_timeouts(db)

        items = []
        for s in repo.list_waiting_sessions(db):
            # 预览用"用户最后一句"：转人工瞬间最后一条是 AI 的套话，对坐席没价值
            last = repo.last_user_message(db, s.id)
            items.append({
                "session": s,
                "username": self._username(db, s.user_id),
                "waiting_seconds": _seconds_since(s.handoff_at),
                "last_message": last.content[:60] if last else "",
                "last_role": last.role if last else "",
            })
        return items, repo.waiting_count(db)

    def list_mine(self, db: Session, seater_id: int) -> list[dict]:
        """我正在服务的会话（预览同样用"用户最后一句"）"""
        items = []
        for s in repo.list_seater_sessions(db, seater_id):
            last = repo.last_user_message(db, s.id)
            items.append({
                "session": s,
                "last_message": last.content[:40] if last else "",
            })
        return items

    def sweep_waiting_timeouts(self, db: Session) -> int:
        """结算排队超时的会话：waiting → ai，并给用户留一条系统提示

        懒结算：不跑定时任务，"有人来轮询"就是结算时机。
        进程重启、多 worker 都不会重复计时，也不依赖调度器。

        必须在读状态/做判断**之前**调用，否则会拿到 ORM 缓存里的旧 mode。
        """
        minutes = settings.handoff_wait_timeout_minutes
        if minutes <= 0:
            return 0

        rows = repo.expire_waiting_timeouts(db, timedelta(minutes=minutes))
        for session_id, user_id in rows:
            self._conversation.add_message(
                db, user_id=user_id, session_id=session_id,
                role="system",
                content="人工排队超时，已转回智能助手，您可以继续提问。",
            )
            logger.info(f"会话 {session_id} 排队超时，已转回 AI")
        return len(rows)

    def claim(self, db: Session, session_id: int, seater):
        """认领会话：waiting → human（原子）"""
        # 过期的先回收：坐席不能接一条理论上已经超时的会话
        self.sweep_waiting_timeouts(db)

        session = repo.get_session(db, session_id)
        if session is None:
            raise NotFoundError("会话不存在")
        if session.mode == repo.MODE_HUMAN:
            raise ConflictError("该会话已被认领")
        if session.mode == repo.MODE_CLOSED:
            raise ConflictError("会话已结束")

        if not repo.claim_session(db, session_id, seater.id):
            raise ConflictError("认领失败：可能已被其他坐席抢先")

        # 系统消息：让用户在对话里看到"有人接了"，也留下可审计的痕迹
        msg = self._conversation.add_message(
            db, user_id=session.user_id, session_id=session_id,
            role="system", content=f"坐席「{seater.username}」已接入，正在为您服务。",
        )
        return msg, repo.MODE_HUMAN

    def get_conversation(self, db: Session, session_id: int, seater) -> tuple:
        """坐席看某会话的完整对话（AI 历史 + 人工消息）"""
        session = repo.get_session(db, session_id)
        if session is None:
            raise NotFoundError("会话不存在")
        # 排队中的会话也允许预览（接之前先看看），但已分配给别人的不给看
        if session.mode == repo.MODE_HUMAN and session.assigned_seater_id != seater.id:
            raise ForbiddenError("该会话已被其他坐席接管")

        return session, repo.get_messages(db, session_id)

    def reply(self, db: Session, session_id: int, seater, content: str):
        """坐席回复用户：只能回复"自己接的"会话"""
        session = repo.get_session(db, session_id)
        if session is None:
            raise NotFoundError("会话不存在")
        if session.mode == repo.MODE_HUMAN and session.assigned_seater_id not in (seater.id, None):
            raise ForbiddenError("该会话已被其他坐席接管")
        if session.mode == repo.MODE_CLOSED:
            raise ConflictError("会话已结束")
        if session.mode != repo.MODE_HUMAN:
            raise ConflictError("请先认领该会话再回复")
        if session.assigned_seater_id != seater.id:
            raise ForbiddenError("该会话已被其他坐席接管")

        msg = self._conversation.add_message(
            db, user_id=session.user_id, session_id=session_id,
            role="seater", content=content,
        )
        return msg, session.mode

    def close(self, db: Session, session_id: int, seater):
        """结单：human → closed

        结单只改会话状态，不改 AI 的可用性 —— 用户下次提问仍然走 AI。
        """
        session = repo.get_session(db, session_id)
        if session is None:
            raise NotFoundError("会话不存在")
        if session.mode != repo.MODE_HUMAN:
            raise ConflictError("当前会话不在人工服务中")

        if not repo.close_session(db, session_id, seater.id):
            raise ConflictError("结单失败：可能已被其他坐席处理")

        msg = self._conversation.add_message(
            db, user_id=session.user_id, session_id=session_id,
            role="system", content="本次人工服务已结束，如需继续咨询可以随时提问。",
        )
        return msg, repo.MODE_CLOSED

    def my_active(self, db: Session, user_id: int) -> dict | None:
        """某用户当前"正在排队或人工服务中"的会话（最多一条）"""
        session = repo.get_active_handoff_session(db, user_id)
        if session is None:
            return None

        seater_name = None
        if session.assigned_seater_id:
            seater = repo.get_user_by_id(db, session.assigned_seater_id)
            seater_name = seater.username if seater else None

        return {
            "session": session,
            "seater_name": seater_name,
            "waiting_seconds": _seconds_since(session.handoff_at),
        }

    def get_state(self, db: Session, session_id: int, current_user) -> dict:
        """用户端轮询：现在处于哪个模式；只允许看自己的会话（坐席也能看）"""
        # 必须先结算再读：ORM 身份映射会缓存 mode，晚于 get_session 就拿到旧状态
        self.sweep_waiting_timeouts(db)

        from modules.auth.roles import SEATER_ROLES, role_of

        session = repo.get_session(db, session_id)
        if session is None:
            raise NotFoundError("会话不存在")
        if session.user_id != current_user.id and role_of(current_user) not in SEATER_ROLES:
            raise NotFoundError("会话不存在")

        seater_name = None
        if session.assigned_seater_id:
            seater = repo.get_user_by_id(db, session.assigned_seater_id)
            seater_name = seater.username if seater else None

        return {
            "session": session,
            "seater_name": seater_name,
            "waiting_seconds": _seconds_since(session.handoff_at),
        }

    def user_message(self, db: Session, session_id: int, user_id: int, content: str):
        """用户在"人工会话"里发言：只入库、不跑 AI

        一旦坐席接管，AI 必须**闭嘴**。如果用户消息还去跑图，
        会出现"坐席和 AI 同时回答"的混乱。
        """
        # 超时的会话先转回 AI：后面的 mode 判断才不会被旧状态骗到
        self.sweep_waiting_timeouts(db)

        session = repo.get_session(db, session_id)
        if session is None or session.user_id != user_id:
            raise NotFoundError("会话不存在")
        if session.mode not in (repo.MODE_WAITING, repo.MODE_HUMAN):
            raise ConflictError("当前会话不在人工服务中，请直接提问")

        msg = self._conversation.add_message(
            db, user_id=user_id, session_id=session_id,
            role="user", content=content,
        )
        return msg, session.mode
