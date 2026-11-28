# modules/conversation/service.py —— 会话业务层
#
# 分层职责：
#   api/router   只收参数、鉴权依赖、调 service、拼响应
#   service      业务规则：归属校验、状态机判断、参数校验、日志、抛业务异常
#   repository   纯数据库操作，不含业务判断
#
# 注意：像「原子认领」（UPDATE ... WHERE mode='waiting'）这类判断必须留在
# repository —— 它的条件就是 SQL 的一部分，搬到这一层会变成"先查再改"，
# 并发下两个坐席都会认领成功。service 只负责解释返回值（True / 抛 ConflictError）。
#
# 人工接管（排队/认领/回复/结单）的业务逻辑已经拆到 modules/handoff/service.py，
# 本文件只保留会话、消息、工单这些通用能力。

from sqlalchemy.orm import Session

from config.logger import logger
from core.exceptions import BusinessError, NotFoundError
from share.db import repository as repo
from share.db.models import Ticket


class ConversationService:

    def create_session(self, db: Session, user_id: int, title: str):
        """创建会话"""
        user = repo.get_user_by_id(db, user_id)
        if user is None:
            raise NotFoundError("用户不存在")
        session = repo.create_session(db, user_id, title)

        logger.info(f"创建会话成功，会话ID：{session.id}")
        return session

    def get_or_create_session(self, db: Session, session_id: int | None, user_id: int):
        if session_id is not None:
            session = repo.get_session_by_id_and_user(db, session_id, user_id)
            if session is None:
                raise NotFoundError("会话不存在或无权访问")
            return session

        # 没有会话id，创建默认会话

        return self.create_session(db, user_id, "默认会话")

    def get_session_by_user(self, db: Session, user_id: int) -> list:
        sessions = repo.get_sessions_by_user(db, user_id)

        logger.info(f"获取用户会话成功，用户ID：{user_id},会话数量：{len(sessions)}")
        return sessions

    def update_session_title(self, db: Session, user_id: int, session_id: int, title: str):
        """更新会话标题"""
        title = title.strip()
        if not title:
            raise BusinessError("会话标题不能为空")
        if len(title) > 100:
            raise BusinessError("会话标题长度不能超过100个字符")
        session = repo.update_session_title(db, session_id, user_id, title)
        if session is None:
            raise NotFoundError("会话不存在或无权更新标题")
        logger.info(f"更新会话标题成功,会话ID：{session_id},新标题：{title}")
        return session

    def delete_session(self, db: Session, user_id: int, session_id: int):

        if not repo.delete_session(db, session_id, user_id):
            raise NotFoundError("会话不存在或无权删除")
        logger.info(f"删除会话成功，会话ID：{session_id}")
        return True

    def add_message(self, db: Session, user_id: int, session_id: int, role: str, content: str,
                    image_path: str | None = None):
        chat_session = repo.get_session_by_id_and_user(db, session_id, user_id)
        if chat_session is None:
            raise NotFoundError("会话不存在或无权访问")
        # 允许的角色：
        #   user      用户说的
        #   assistant AI 说的
        #   seater     坐席说的（人工接管后）
        #   system     系统提示（"坐席已接入/服务已结束"），用于审计与让用户知情
        if role not in {"user", "assistant", "seater", "system"}:
            raise NotFoundError(f"未知角色：{role}")
        if not content or not content.strip():
            raise BusinessError("消息内容不能为空")
        msg = repo.add_message(db, session_id, role, content, image_path=image_path)
        if msg is None:
            raise NotFoundError("添加消息失败")

        logger.info(f"添加消息成功,会话ID：{session_id},角色：{role}"
                    + ("（含图片）" if image_path else ""))

        return msg

    def get_messages(self, db: Session, user_id: int, session_id: int) -> list:
        session = repo.get_session_by_id_and_user(db, session_id, user_id)
        if session is None:
            raise NotFoundError("会话不存在或无权访问")
        messages = repo.get_messages(db, session_id)
        if messages is None:
            raise BusinessError("获取消息失败")

        return messages

    def delete_message(self, db: Session, user_id: int, message_id: int):
        if not repo.delete_message(db, message_id, user_id):
            raise NotFoundError("消息不存在或无权删除")
        logger.info(f"删除消息成功，消息ID：{message_id}")
        return True

    def get_chat_history(self, db: Session, user_id: int, session_id: int | None) -> list:
        session = repo.get_session_by_id_and_user(db, session_id, user_id)
        if session is None:
            raise NotFoundError("会话不存在或无权访问")
        messages = repo.get_recent_messages(db, session_id)

        chat_history = []
        from langchain_core.messages import AIMessage, HumanMessage
        for msg in messages:
            if msg.role == "user":
                chat_history.append(HumanMessage(content=msg.content))
            elif msg.role == "assistant":
                chat_history.append(AIMessage(content=msg.content))
            else:
                raise BusinessError(f"未知角色：{msg.role}")

        logger.info(f"获取会话{session_id}的聊天记录成功，共{len(chat_history)}条消息")
        return chat_history

    # ── 会话状态（供 Agent 路由判断，避免路由直接碰 repository）─────

    def get_session_or_raise(self, db: Session, session_id: int):
        """按 id 取会话，不存在就抛 404"""
        session = repo.get_session(db, session_id)
        if session is None:
            raise NotFoundError("会话不存在")
        return session

    def get_owned_session(self, db: Session, session_id: int, user_id: int):
        """按 id + 归属用户取会话，不存在或不属于该用户都抛 404"""
        session = repo.get_session_by_id_and_user(db, session_id, user_id)
        if session is None:
            raise NotFoundError("会话不存在或无权访问")
        return session

    def get_session_mode(self, db: Session, session_id: int) -> str:
        """当前会话模式：ai / waiting / human / closed"""
        return self.get_session_or_raise(db, session_id).mode

    def is_handoff_mode(self, mode: str) -> bool:
        """是否处于人工相关状态（排队中或坐席服务中）"""
        return mode in (repo.MODE_WAITING, repo.MODE_HUMAN)

    def resume_ai_mode(self, db: Session, session_id: int) -> str:
        """closed → ai；返回处理后的会话模式

        closed 只是"人工服务已结束"，不是会话作废：
        用户接着提问时转回 ai，AI 才能正常接待。
        """
        session = self.get_session_or_raise(db, session_id)
        mode = session.mode
        if mode == repo.MODE_CLOSED:
            repo.reopen_session_for_ai(db, session_id)
            mode = repo.MODE_AI
        return mode

    # ── 未回复问题 ──────────────────────────────────────────────

    def add_no_answer_question(self, db: Session, question: str, user_id: int, session_id: int):
        no_answer_question = repo.add_no_answer_question(db, question, user_id, session_id)
        if no_answer_question is None:
            raise BusinessError("添加未回复问题失败")
        logger.info(f"添加未回复问题成功,用户ID：{user_id},会话ID：{session_id},问题：{question}")
        return no_answer_question

    # ── 工单 ───────────────────────────────────────────────────

    def create_ticket(self, db: Session, description: str, status: str, category: str,
                      user_id: int, session_id: int):
        ticket = repo.create_ticket(db, description=description, category=category,
                                    status=status, user_id=user_id, session_id=session_id)
        if ticket is None:
            raise BusinessError("创建工单失败")
        logger.info(f"创建工单成功,用户ID：{user_id},会话ID：{session_id},"
                    f"工单描述：{description},工单分类：{category}")
        return ticket

    def update_ticket(self, db: Session, user_id: int, ticket_id: str, status: str):
        ticket = repo.update_ticket(db, user_id, ticket_id, status)
        if ticket is None:
            raise NotFoundError(f"工单{ticket_id}不存在或无权更新")
        logger.info(f"更新工单状态成功,工单ID：{ticket_id},用户ID：{user_id},新状态：{status}")
        return ticket

    def get_ticket_detail(self, db: Session, user_id: int, ticket_id: str) -> Ticket | None:
        ticket = repo.get_ticket_by_id(db, user_id, ticket_id)
        if ticket is None:
            raise NotFoundError(f"工单{ticket_id}不存在或无权访问")
        logger.info(f"获取工单详情成功,工单ID：{ticket_id},用户ID：{user_id}")
        return ticket

    def get_tickets_by_user_id(self, db: Session, user_id: int) -> list[Ticket]:
        tickets = repo.get_tickets_by_user_id(db, user_id)

        logger.info(f"获取用户{user_id}的所有工单成功,共{len(tickets)}条")
        return tickets

    # ── 人工审批（坐席工作台读路径）──────────────────────────────

    def list_pending_approvals(self, db: Session) -> list:
        """待人工审批列表"""
        return repo.get_pending_approvals(db)

    def list_processed_approvals(self, db: Session, limit: int = 10) -> list:
        """最近已处理的审批单"""
        return repo.get_processed_approvals(db, limit=limit)

    def expire_lost_approvals(self, db: Session, session_id: int, reason: str = "") -> int:
        """作废某会话下所有 pending 审批单（挂起状态已丢失时用）"""
        expired = repo.expire_approvals_for_session(db, session_id, reason)
        logger.warning(f"会话 {session_id} 的审批单已作废 {expired} 张：{reason}")
        return expired
