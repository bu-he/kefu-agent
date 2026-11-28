# tests/test_handoff.py —— 人工接管：状态机 + 认领竞态 + 角色边界
#
# 为什么这几条必须测：
#   1. 认领是**并发**场景：两个坐席同时点"接入"，只能有一个成功。
#      测不到这个，就会出现"两个人都以为自己在服务同一个用户"。
#   2. 状态机不能乱跳：没排队就不能认领、结了单就不能再发消息。
#   3. 角色边界：普通用户不能看队列，A 坐席不能替 B 坐席回复。

import pytest

from modules.auth.security import create_access_token, get_hash_password
from share.db.database import TestSessionLocal
from share.db.models import ChatSession, Message, User
from share.db.repository import MODE_AI, MODE_CLOSED, MODE_HUMAN, MODE_WAITING, mark_session_waiting


def make_user(role: str, username: str) -> int:
    db = TestSessionLocal()
    try:
        u = User(username=username, password_hash=get_hash_password("123456789"), role=role)
        db.add(u)
        db.commit()
        db.refresh(u)
        return u.id
    finally:
        db.close()


def make_session(user_id: int, mode: str = MODE_AI) -> int:
    db = TestSessionLocal()
    try:
        s = ChatSession(user_id=user_id, title="handoff-test", mode=mode)
        db.add(s)
        db.commit()
        db.refresh(s)
        return s.id
    finally:
        db.close()


def add_msg(session_id: int, role: str, content: str) -> int:
    db = TestSessionLocal()
    try:
        m = Message(session_id=session_id, role=role, content=content)
        db.add(m)
        db.commit()
        db.refresh(m)
        return m.id
    finally:
        db.close()


def headers(uid: int) -> dict:
    return {"Authorization": f"Bearer {create_access_token(uid)}"}


class TestStateMachine:
    def test_入队幂等(self):
        """ai → waiting 只能成功一次；重复入队会把同一会话在队列里排两次"""
        uid = make_user("user", "hf_u1")
        sid = make_session(uid)

        db = TestSessionLocal()
        try:
            assert mark_session_waiting(db, sid) is True
            assert mark_session_waiting(db, sid) is False
        finally:
            db.close()

    def test_没排队不能认领(self, client):
        """直接认领一个还在 AI 模式的会话 → 409"""
        user_id = make_user("user", "hf_u2")
        seater_id = make_user("seater", "hf_s2")
        sid = make_session(user_id, MODE_AI)

        resp = client.post(f"/handoff/claim/{sid}", headers=headers(seater_id))
        assert resp.status_code == 409

    def test_结单后不能再发消息(self, client):
        user_id = make_user("user", "hf_u3")
        sid = make_session(user_id, MODE_CLOSED)

        resp = client.post("/handoff/user-message", headers=headers(user_id),
                           json={"session_id": sid, "content": "还在吗"})
        assert resp.status_code == 409


class TestClaimRace:
    def test_两个坐席只有一个能认领(self, client):
        user_id = make_user("user", "hf_u4")
        s1 = make_user("seater", "hf_s4a")
        s2 = make_user("seater", "hf_s4b")
        sid = make_session(user_id)

        db = TestSessionLocal()
        try:
            mark_session_waiting(db, sid)
        finally:
            db.close()

        r1 = client.post(f"/handoff/claim/{sid}", headers=headers(s1))
        r2 = client.post(f"/handoff/claim/{sid}", headers=headers(s2))

        assert r1.status_code == 200
        assert r2.status_code == 409       # 抢不到的人拿到冲突，而不是"也成功"

        # 会话必须挂在第一个坐席名下
        db = TestSessionLocal()
        try:
            assert db.get(ChatSession, sid).assigned_seater_id == s1
        finally:
            db.close()


class TestRoleBoundary:
    @pytest.mark.parametrize("path,method", [
        ("/handoff/queue", "get"),
        ("/handoff/mine", "get"),
    ])
    def test_普通用户不能看待接入列表(self, client, path, method):
        uid = make_user("user", "hf_u5")
        resp = getattr(client, method)(path, headers=headers(uid))
        assert resp.status_code == 403

    def test_未登录是401(self, client):
        assert client.get("/handoff/queue").status_code == 401

    def test_别人的会话不能回复(self, client):
        """A 坐席已经接了单，B 坐席不能替 A 说话"""
        user_id = make_user("user", "hf_u6")
        a = make_user("seater", "hf_s6a")
        b = make_user("seater", "hf_s6b")
        sid = make_session(user_id)

        db = TestSessionLocal()
        try:
            mark_session_waiting(db, sid)
        finally:
            db.close()
        client.post(f"/handoff/claim/{sid}", headers=headers(a))

        resp = client.post(f"/handoff/reply/{sid}", headers=headers(b),
                           json={"content": "我来插一句"})
        assert resp.status_code in (403, 409)


class TestConversation:
    def test_认领会写一条系统消息(self, client):
        user_id = make_user("user", "hf_u7")
        seater = make_user("seater", "hf_s7")
        sid = make_session(user_id)

        db = TestSessionLocal()
        try:
            mark_session_waiting(db, sid)
        finally:
            db.close()

        resp = client.post(f"/handoff/claim/{sid}", headers=headers(seater))
        assert resp.status_code == 200

        db = TestSessionLocal()
        try:
            roles = [m.role for m in db.query(Message).filter(Message.session_id == sid).all()]
            assert "system" in roles        # "坐席已接入"的痕迹，可审计
            assert db.get(ChatSession, sid).mode == MODE_HUMAN
        finally:
            db.close()

    def test_用户消息不进AI不产生assistant(self, client):
        """人工会话里用户发言只入库，不跑图 —— AI 必须闭嘴"""
        user_id = make_user("user", "hf_u8")
        seater = make_user("seater", "hf_s8")
        sid = make_session(user_id)

        db = TestSessionLocal()
        try:
            mark_session_waiting(db, sid)
        finally:
            db.close()
        client.post(f"/handoff/claim/{sid}", headers=headers(seater))

        before = client.get(f"/handoff/conversation/{sid}", headers=headers(seater)).json()
        resp = client.post("/handoff/user-message", headers=headers(user_id),
                           json={"session_id": sid, "content": "充不进电"})
        assert resp.status_code == 200

        after = client.get(f"/handoff/conversation/{sid}", headers=headers(seater)).json()
        assert len(after["messages"]) == len(before["messages"]) + 1
        assert after["messages"][-1]["role"] == "user"
        # 关键：没有新增 assistant 消息
        assert sum(1 for m in after["messages"] if m["role"] == "assistant") == \
               sum(1 for m in before["messages"] if m["role"] == "assistant")


class TestMyActiveHandoff:
    """用户端"我有没有会话在等人工"

    真实场景：用户同时开着好几个会话（换过地址/无痕窗口，last_session 各记各的），
    人工接管只发生在其中一个里。没有这个接口，用户盯着别的会话就完全不知道坐席在找他。
    """

    def test_没有等待中会话返回空(self, client):
        uid = make_user("user", "hf_u9")
        body = client.get("/handoff/my-active", headers=headers(uid)).json()
        assert body["session_id"] is None
        assert body["mode"] == "none"

    def test_排队中能查到(self, client):
        uid = make_user("user", "hf_u10")
        sid = make_session(uid)
        db = TestSessionLocal()
        try:
            mark_session_waiting(db, sid)
        finally:
            db.close()

        body = client.get("/handoff/my-active", headers=headers(uid)).json()
        assert body["session_id"] == sid
        assert body["mode"] == "waiting"

    def test_只能查到自己(self, client):
        a = make_user("user", "hf_u11")
        b = make_user("user", "hf_u12")
        sid = make_session(a)
        db = TestSessionLocal()
        try:
            mark_session_waiting(db, sid)
        finally:
            db.close()

        # b 查不到 a 的会话
        assert client.get("/handoff/my-active", headers=headers(b)).json()["session_id"] is None

    def test_未登录401(self, client):
        assert client.get("/handoff/my-active").status_code == 401


class TestAiSilenceInHumanMode:
    """人工会话里 AI 必须闭嘴（服务端兜底）

    真实事故：坐席说"你好"、用户回"你也好"，结果 AI 也回了一句
    "您好，我是扫地机器人的智能客服…"。原因是用户端状态还是 ai，
    把消息发到了 /agent/stream。只靠前端判断不可靠，服务端必须拦。
    """

    def _make_human_session(self, client) -> tuple[int, int, int]:
        user_id = make_user("user", "hf_u20")
        seater = make_user("seater", "hf_s20")
        sid = make_session(user_id)
        db = TestSessionLocal()
        try:
            mark_session_waiting(db, sid)
        finally:
            db.close()
        assert client.post(f"/handoff/claim/{sid}", headers=headers(seater)).status_code == 200
        return sid, user_id, seater

    def test_人工会话里提问不会产生AI回复(self, client):
        sid, user_id, _ = self._make_human_session(client)

        resp = client.post("/agent/stream", headers=headers(user_id),
                           json={"query": "AI 别插嘴", "session_id": sid})
        assert resp.status_code == 200
        assert "handoff_forwarded" in resp.text      # 服务端明确告知"已转给坐席"

        db = TestSessionLocal()
        try:
            rows = db.query(Message).filter(Message.session_id == sid).order_by(Message.id).all()
            # 用户消息入库了（坐席能看到），但没有新增 assistant 消息
            assert rows[-1].role == "user"
            assert rows[-1].content == "AI 别插嘴"
            assert not any(m.role == "assistant" and m.content == "AI 别插嘴" for m in rows)
        finally:
            db.close()

    def test_非流式接口同样拦住(self, client):
        sid, user_id, _ = self._make_human_session(client)
        resp = client.post("/agent/ask", headers=headers(user_id),
                           json={"query": "再问一次", "session_id": sid})
        assert resp.status_code == 200
        assert "人工" in resp.json()["response"]


class TestRehandoff:
    """同一会话可以反复转人工（结单后还能再转）

    真实故障：用户第一次转人工、结单后再点"转人工"，系统完全没反应。
    根因是 mark_session_waiting 只允许 ai → waiting，closed 状态下被静默拒绝。
    """

    def test_结单后可以重新排队(self):
        uid = make_user("user", "hf_u21")
        sid = make_session(uid, MODE_CLOSED)

        db = TestSessionLocal()
        try:
            assert mark_session_waiting(db, sid) is True
            s = db.get(ChatSession, sid)
            assert s.mode == MODE_WAITING
            # 上一轮的坐席/结单时间必须清掉，否则界面会显示"已由 xx 服务"却还在排队
            assert s.assigned_seater_id is None
            assert s.closed_at is None
        finally:
            db.close()

    def test_closed会话再提问会回到ai(self):
        from share.db.repository import reopen_session_for_ai

        uid = make_user("user", "hf_u22")
        sid = make_session(uid, MODE_CLOSED)

        db = TestSessionLocal()
        try:
            assert reopen_session_for_ai(db, sid) is True
            assert db.get(ChatSession, sid).mode == MODE_AI
        finally:
            db.close()
