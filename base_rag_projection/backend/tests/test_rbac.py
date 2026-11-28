# tests/test_rbac.py —— 角色权限（RBAC）测试
#
# 为什么这块必须测：
#   权限漏洞是"功能都正常、但普通人能批准自己的退款"这种最危险的问题。
#   之前的实现里 /agent/resume 和 /ticket/approvals 只要登录就能调，
#   等于把审批权交给了申请人自己。

import pytest

from modules.auth.security import create_access_token, get_hash_password
from share.db.database import TestSessionLocal
from share.db.models import TicketApproval, User


def make_user(role: str, username: str) -> User:
    db = TestSessionLocal()
    try:
        user = User(username=username, password_hash=get_hash_password("123456789"), role=role)
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    finally:
        db.close()


def headers(user: User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id)}"}


class TestRoleOnApproval:
    """/ticket/approvals：只有坐席能看"""

    def test_普通用户看不到待审批列表(self, client):
        user = make_user("user", "rbac_u1")
        resp = client.get("/ticket/approvals", headers=headers(user))
        assert resp.status_code == 403
        assert "坐席" in resp.json()["detail"]

    def test_坐席可以看待审批列表(self, client):
        user = make_user("seater", "rbac_s1")
        resp = client.get("/ticket/approvals", headers=headers(user))
        assert resp.status_code == 200
        assert "approvals" in resp.json()

    def test_管理员也可以看(self, client):
        user = make_user("admin", "rbac_a1")
        resp = client.get("/ticket/approvals", headers=headers(user))
        assert resp.status_code == 200

    def test_未登录是401而不是403(self, client):
        # 401 和 403 不能混：401 让前端去登录，403 只提示无权限
        assert client.get("/ticket/approvals").status_code == 401


class TestRoleOnResume:
    """/agent/resume：普通用户不能批准自己的申请"""

    def test_普通用户不能调用审批接口(self, client):
        user = make_user("user", "rbac_u2")
        resp = client.post(
            "/agent/resume",
            json={"session_id": 1, "approved": True},
            headers=headers(user),
        )
        assert resp.status_code == 403

    def test_坐席调用时会话不存在返回404(self, client):
        user = make_user("seater", "rbac_s2")
        resp = client.post(
            "/agent/resume",
            json={"session_id": 999999, "approved": True},
            headers=headers(user),
        )
        assert resp.status_code == 404


class TestMe:
    def test_me返回角色(self, client):
        user = make_user("seater", "rbac_s3")
        resp = client.get("/auth/me", headers=headers(user))
        assert resp.status_code == 200
        body = resp.json()
        assert body["username"] == "rbac_s3"
        assert body["role"] == "seater"

    def test_注册出来的用户一律是user(self, client):
        client.post("/auth/register", json={"username": "rbac_new", "password": "123456789"})
        db = TestSessionLocal()
        try:
            user = db.query(User).filter(User.username == "rbac_new").first()
            assert user.role == "user"
        finally:
            db.close()


class TestApprovalIdempotency:
    """同一张审批单只能被处理一次"""

    def test_第一次抢占成功_第二次失败(self):
        from modules.graph.nodes import _finalize_approval

        user = make_user("seater", "rbac_s4")
        db = TestSessionLocal()
        try:
            session_id = None
            from share.db.models import ChatSession
            s = ChatSession(user_id=user.id, title="t")
            db.add(s)
            db.commit()
            db.refresh(s)
            session_id = s.id

            approval = TicketApproval(
                session_id=session_id, user_id=user.id, action="create_ticket",
                payload="{}", status="pending",
            )
            db.add(approval)
            db.commit()
            db.refresh(approval)

            # 第一次：pending → approved，返回 True
            assert _finalize_approval(db, approval.id, "approved", "ok") is True
            # 第二次：已经不是 pending 了，返回 False（幂等保护生效）
            assert _finalize_approval(db, approval.id, "approved", "again") is False

            db.refresh(approval)
            assert approval.status == "approved"
            assert approval.comment == "ok"   # 第二次没覆盖第一次的结论
        finally:
            db.close()


class TestResumeWithoutSuspendedState:
    """回归测试：审批单还在，但图已经不挂了（检查点丢失）

    真实事故（2026-10-22）：服务用没装 langgraph-checkpoint-sqlite 的 python 启动，
    审批挂起状态只在内存里。用户重启服务后点"通过"，
    Command(resume=...) 落在空 thread 上被当成新对话 → classify 读 state["question"] →
    KeyError: 'question'，前端表现就是"按钮点了没反应"。

    正确行为：resume 之前先确认还挂着；没有就返回 409 + 把死单作废，而不是崩。
    """

    def _make_session_and_approval(self, user_id: int):
        from share.db.models import ChatSession, TicketApproval

        db = TestSessionLocal()
        try:
            session = ChatSession(user_id=user_id, title="orphan-test")
            db.add(session)
            db.commit()
            db.refresh(session)

            approval = TicketApproval(
                session_id=session.id, user_id=user_id, action="create_ticket",
                payload="{}", status="pending",
            )
            db.add(approval)
            db.commit()
            db.refresh(approval)
            return session.id, approval.id
        finally:
            db.close()

    def _approval_status(self, approval_id: int) -> str:
        from share.db.models import TicketApproval

        db = TestSessionLocal()
        try:
            return db.get(TicketApproval, approval_id).status
        finally:
            db.close()

    def test_没有挂起状态时返回409而不是崩溃(self, client, monkeypatch):
        # 只测路由的守卫逻辑：用假服务模拟"检查点没了"
        import api.router.agent as agent_router

        class FakeService:
            def has_pending_interrupt(self, session_id):
                return False

        monkeypatch.setattr(agent_router, "get_agent_service", lambda: FakeService())

        seater = make_user("seater", "rbac_s5")
        session_id, approval_id = self._make_session_and_approval(seater.id)

        resp = client.post(
            "/agent/resume",
            json={"session_id": session_id, "approved": True},
            headers=headers(seater),
        )

        assert resp.status_code == 409
        assert "挂起状态" in resp.json()["detail"]
        # 死单必须被作废，否则会一直挂在待审批队列里点不动
        assert self._approval_status(approval_id) == "orphaned"

    def test_普通用户仍然先被权限拦住(self, client):
        # 权限检查要早于状态检查：否则会把"无权访问"变成"状态无效"，泄露信息
        user = make_user("user", "rbac_u9")
        session_id, _ = self._make_session_and_approval(user.id)

        resp = client.post(
            "/agent/resume",
            json={"session_id": session_id, "approved": True},
            headers=headers(user),
        )
        assert resp.status_code == 403


class TestKnowledgeBasePermissions:
    """知识库只能内部维护（运营/管理员）

    为什么这条必须有测试：知识库是所有用户共享的"事实来源"。
    普通用户如果能上传文档，等于可以往 AI 的嘴里塞话
    （比如传一份"退款无需审核"的假文档）——这是能直接篡改回答依据的问题。
    """

    def test_普通用户不能扫描知识库(self, client):
        user = make_user("user", "rbac_u10")
        assert client.post("/ops/document/ingest", headers=headers(user)).status_code == 403

    def test_普通用户不能上传文档(self, client):
        user = make_user("user", "rbac_u11")
        resp = client.post(
            "/ops/document/upload",
            headers=headers(user),
            files={"file": ("a.txt", b"hello", "text/plain")},
        )
        assert resp.status_code == 403

    def test_普通用户不能查看已入库文件(self, client):
        user = make_user("user", "rbac_u12")
        assert client.get("/ops/document/get_file_list", headers=headers(user)).status_code == 403

    def test_未登录返回401而不是403(self, client):
        assert client.get("/ops/document/get_file_list").status_code == 401

    def test_运营可以查看已入库文件(self, client):
        user = make_user("operator", "rbac_o10")
        assert client.get("/ops/document/get_file_list", headers=headers(user)).status_code == 200

    def test_坐席不能扫描知识库(self, client):
        # 知识库归运营：坐席只负责客服业务，不能改回答依据
        user = make_user("seater", "rbac_s12")
        assert client.post("/ops/document/ingest", headers=headers(user)).status_code == 403

    def test_运营上传非法扩展名被拒(self, client):
        # 白名单校验：不校验的话 .exe 也能被写进 data 目录
        user = make_user("operator", "rbac_o11")
        resp = client.post(
            "/ops/document/upload",
            headers=headers(user),
            files={"file": ("evil.exe", b"MZ", "application/octet-stream")},
        )
        assert resp.status_code == 400


class TestApprovalHistory:
    """审批完的单要能回看

    为什么需要：审批通过后单子会离开"待审批"队列（正确），
    但界面上的观感是"批完什么都没了"。所以要有一个"最近已处理"列表，
    能看到批了什么、建了哪张工单。
    """

    def test_普通用户看不到审批历史(self, client):
        user = make_user("user", "rbac_u13")
        assert client.get("/ticket/approvals/history", headers=headers(user)).status_code == 403

    def test_已处理的进历史_待处理的不进(self, client):
        from share.db.models import ChatSession, TicketApproval

        seater = make_user("seater", "rbac_s13")
        db = TestSessionLocal()
        try:
            s = ChatSession(user_id=seater.id, title="t")
            db.add(s)
            db.commit()
            db.refresh(s)

            done = TicketApproval(
                session_id=s.id, user_id=seater.id, action="create_ticket",
                payload="{}", status="approved", ticket_id="TKT-DONE-1", comment="同意",
            )
            waiting = TicketApproval(
                session_id=s.id, user_id=seater.id, action="create_ticket",
                payload="{}", status="pending",
            )
            db.add_all([done, waiting])
            db.commit()
            done_id, waiting_id = done.id, waiting.id
        finally:
            db.close()

        h = client.get("/ticket/approvals/history", headers=headers(seater)).json()["approvals"]
        ids = [x["approval_id"] for x in h]
        assert done_id in ids
        assert waiting_id not in ids
        # 历史里要能带出工单号，否则回看没意义
        assert next(x for x in h if x["approval_id"] == done_id)["ticket_id"] == "TKT-DONE-1"

        p = client.get("/ticket/approvals", headers=headers(seater)).json()["approvals"]
        pids = [x["approval_id"] for x in p]
        assert waiting_id in pids
        assert done_id not in pids       # 已处理的不能还挂在待审批里
