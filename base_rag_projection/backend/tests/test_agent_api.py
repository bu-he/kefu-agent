# tests/test_agent_api.py —— Agent / 工单接口契约测试
#
# 测什么：接口的「形状」和「权限边界」，不测回答内容好坏
#   （回答质量属于评测，见 rag/ 目录）。
#
# 为什么这么测：回答内容要调 LLM、不稳定；但接口契约必须稳定 ——
# 字段一改名前端就崩，越权漏洞更严重。这两类问题都要用测试钉死。
#
# 这些用例刻意不调 LLM：
#   空 query 在调用图之前就被拦下
#   未登录直接 401
#   越权查询工单 → 404

import json

import pytest

from share.db.database import TestSessionLocal


def register_and_login(client, username: str) -> tuple[dict, int]:
    """注册并登录，返回 (认证头, 用户ID)

    为什么要自己拿用户ID：测越权必须有明确的"我是谁"，
    不能只靠 token 里编一个不存在的用户。
    """
    client.post("/auth/register", json={"username": username, "password": "123456789"})
    res = client.post("/auth/login", data={"username": username, "password": "123456789"})
    token = res.json()["access_token"]

    # 取用户 ID（直接查测试库，避免依赖接口是否返回 id）
    from share.db.repository import get_user_by_username
    db = TestSessionLocal()
    try:
        user = get_user_by_username(db, username)
        user_id = user.id
    finally:
        db.close()

    return {"Authorization": f"Bearer {token}"}, user_id


def make_seater_headers(username: str) -> tuple[dict, int]:
    """直接造一个坐席账号并签发 token

    为什么不走 /auth/register：注册接口**故意**只创建普通用户（防提权），
    所以测试里要坐席只能直接写库 + 自己签发 token。
    这本身也说明权限模型是可信的：接口层没法自造坐席。
    """
    from modules.auth.security import create_access_token, get_hash_password
    from share.db.models import User

    db = TestSessionLocal()
    try:
        user = User(username=username, password_hash=get_hash_password("123456789"), role="seater")
        db.add(user)
        db.commit()
        db.refresh(user)
        return {"Authorization": f"Bearer {create_access_token(user.id)}"}, user.id
    finally:
        db.close()


class TestAgentAuth:
    """权限边界：Agent 接口必须登录才能用"""

    @pytest.mark.parametrize("path", ["/agent/ask", "/agent/stream", "/agent/resume"])
    def test_未登录访问被拒(self, client, path):
        resp = client.post(path, json={"query": "你好", "session_id": 1})
        assert resp.status_code == 401

    def test_未登录不能看待审批列表(self, client):
        assert client.get("/ticket/approvals").status_code == 401


class TestAgentValidation:
    """入参校验：能在调 LLM 之前拦下的，就不要浪费一次调用"""

    def test_空query被拒(self, client):
        headers, _ = register_and_login(client, "apiuser")
        resp = client.post("/agent/stream", json={"query": "   "}, headers=headers)
        assert resp.status_code == 400

    def test_session_id必须为正数(self, client):
        headers, _ = register_and_login(client, "apiuser2")
        resp = client.post("/agent/stream", json={"query": "你好", "session_id": -1},
                           headers=headers)
        assert resp.status_code == 422   # Pydantic 校验拦截

    def test_resume入参校验(self, client):
        # 注意：/agent/resume 现在要坐席权限（403），
        # 所以"入参校验"必须用坐席身份测，否则会先被权限挡住、测不到 422。
        headers, _ = make_seater_headers("apiseater1")
        # 缺 approved 字段
        resp = client.post("/agent/resume", json={"session_id": 1}, headers=headers)
        assert resp.status_code == 422


class TestTicketEndpoints:
    """工单接口的形状与越权防护"""

    def _make_ticket(self, client, user_id: int, description: str, category: str):
        from share.db.repository import create_session, create_ticket
        db = TestSessionLocal()
        try:
            session = create_session(db, user_id=user_id)
            return create_ticket(db, user_id=user_id, session_id=session.id,
                                 description=description, category=category,
                                 status="pending")
        finally:
            db.close()

    def test_工单详情不能查别人的(self, client):
        headers_owner, owner_id = register_and_login(client, "owner")
        headers_other, other_id = register_and_login(client, "other")
        ticket = self._make_ticket(client, owner_id, "我的工单", "咨询")

        # 用 other 的身份查 owner 的工单 → 必须 404
        # （不能返回 403，否则等于告诉对方"这个工单存在，只是你没权限"）
        resp = client.get(f"/ticket/detail/{ticket.ticket_id}", headers=headers_other)
        assert resp.status_code == 404

        # 自己查自己 → 正常返回且字段齐全（前端依赖这些字段名）
        resp = client.get(f"/ticket/detail/{ticket.ticket_id}", headers=headers_owner)
        assert resp.status_code == 200
        body = resp.json()
        assert body["ticket_id"] == ticket.ticket_id
        assert body["category"] == "咨询"
        assert body["status"] == "pending"
        assert {"id", "session_id", "description", "created_at"} <= set(body)

    def test_工单列表只返回自己的(self, client):
        headers_owner, owner_id = register_and_login(client, "owner2")
        _, other_id = register_and_login(client, "other2")

        self._make_ticket(client, owner_id, "我的工单", "投诉")
        self._make_ticket(client, other_id, "别人的工单", "退款")

        resp = client.get("/ticket/list", headers=headers_owner)
        assert resp.status_code == 200
        tickets = resp.json()["tickets"]
        assert len(tickets) == 1
        assert tickets[0]["description"] == "我的工单"

    def test_待审批列表能解析payload(self, client):
        """payload 存的是 JSON 字符串，接口要解析成可读字段再返回"""
        from share.db.models import TicketApproval
        from share.db.repository import create_session

        # 待审批列表只对坐席开放（403 已由 test_rbac 覆盖），这里测解析逻辑
        headers, user_id = make_seater_headers("apiseater2")

        db = TestSessionLocal()
        try:
            session = create_session(db, user_id=user_id)
            db.add(TicketApproval(
                session_id=session.id, user_id=user_id, action="create_ticket",
                payload=json.dumps({"category": "投诉", "description": "质量太差",
                                    "question": "我要投诉"}, ensure_ascii=False),
                status="pending",
            ))
            db.commit()
        finally:
            db.close()

        resp = client.get("/ticket/approvals", headers=headers)
        assert resp.status_code == 200
        approvals = resp.json()["approvals"]
        assert len(approvals) == 1
        assert approvals[0]["category"] == "投诉"
        assert approvals[0]["question"] == "我要投诉"
        assert approvals[0]["status"] == "pending"
