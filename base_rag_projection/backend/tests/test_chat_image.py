# tests/test_chat_image.py —— 对话图片的存取与鉴权
#
# 为什么单独测：
#   1. 图片存的是**文件**，路径来自数据库 —— 路径穿越是真实风险；
#   2. 图片是私聊内容，"换个用户能不能看到"必须钉死；
#   3. 存图失败不能拖垮对话（要能静默降级）。

import pytest

from modules.agent import chat_images as ci
from modules.auth.security import create_access_token, get_hash_password
from share.db.database import TestSessionLocal
from share.db.models import ChatSession, Message, User

TINY_PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture
def image_dir(tmp_path, monkeypatch):
    """把图片目录指到临时目录，别污染真实的 chat_images/"""
    monkeypatch.setattr(ci.settings, "chat_image_dir", tmp_path)
    return tmp_path


def make_user(role: str, username: str):
    db = TestSessionLocal()
    try:
        user = User(username=username, password_hash=get_hash_password("123456789"), role=role)
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id
    finally:
        db.close()


def make_session_with_image(user_id: int, image_path: str | None):
    db = TestSessionLocal()
    try:
        s = ChatSession(user_id=user_id, title="img-test")
        db.add(s)
        db.commit()
        db.refresh(s)
        msg = Message(session_id=s.id, role="user", content="看这张图",
                      image_path=image_path)
        db.add(msg)
        db.commit()
        db.refresh(msg)
        return s.id, msg.id
    finally:
        db.close()


class TestStorage:
    def test_保存返回相对路径且文件存在(self, image_dir):
        rel = ci.save_chat_image(7, TINY_PNG)
        assert rel and rel.startswith("7/")
        assert (image_dir / rel).is_file()

    def test_不支持的图片类型不落盘(self, image_dir):
        assert ci.save_chat_image(7, "data:text/plain;base64,SGVsbG8=") is None

    def test_超大图片不落盘(self, image_dir, monkeypatch):
        monkeypatch.setattr(ci.settings, "vision_max_bytes", 4)
        assert ci.save_chat_image(7, TINY_PNG) is None

    def test_解析不存在的文件返回None(self, image_dir):
        assert ci.resolve_chat_image("9/nope.png") is None

    def test_路径穿越被拒绝(self, image_dir):
        # 关键安全用例：数据库里就算被写成 ../../etc/passwd，也不能读出去
        for evil in ("../../secret.txt", "..%2fsecret", "a/../../b"):
            assert ci.resolve_chat_image(evil) is None

    def test_删除会话图片(self, image_dir):
        rel = ci.save_chat_image(11, TINY_PNG)
        assert (image_dir / rel).is_file()
        ci.delete_session_images(11)
        assert not (image_dir / "11").exists()


class TestImageApi:
    def test_未登录不能取图(self, client, image_dir):
        uid = make_user("user", "img_u1")
        rel = ci.save_chat_image(1, TINY_PNG)
        _, mid = make_session_with_image(uid, rel)
        assert client.get(f"/message/image/{mid}").status_code == 401

    def test_本人可以取图(self, client, image_dir):
        uid = make_user("user", "img_u2")
        rel = ci.save_chat_image(1, TINY_PNG)
        _, mid = make_session_with_image(uid, rel)
        headers = {"Authorization": f"Bearer {create_access_token(uid)}"}
        resp = client.get(f"/message/image/{mid}", headers=headers)
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("image/")

    def test_别人取图返回404(self, client, image_dir):
        owner = make_user("user", "img_owner")
        other = make_user("user", "img_other")
        rel = ci.save_chat_image(1, TINY_PNG)
        _, mid = make_session_with_image(owner, rel)
        headers = {"Authorization": f"Bearer {create_access_token(other)}"}
        # 用 404 而不是 403：不告诉对方"这个 id 存在"
        assert client.get(f"/message/image/{mid}", headers=headers).status_code == 404

    def test_坐席可以取用户图片(self, client, image_dir):
        # 坐席要看清用户拍的东西才能处理工单
        owner = make_user("user", "img_owner2")
        seater = make_user("seater", "img_seater")
        rel = ci.save_chat_image(1, TINY_PNG)
        _, mid = make_session_with_image(owner, rel)
        headers = {"Authorization": f"Bearer {create_access_token(seater)}"}
        assert client.get(f"/message/image/{mid}", headers=headers).status_code == 200

    def test_没有图片的消息返回404(self, client, image_dir):
        uid = make_user("user", "img_u3")
        _, mid = make_session_with_image(uid, None)
        headers = {"Authorization": f"Bearer {create_access_token(uid)}"}
        assert client.get(f"/message/image/{mid}", headers=headers).status_code == 404

    def test_历史消息带image_url(self, client, image_dir):
        uid = make_user("user", "img_u4")
        rel = ci.save_chat_image(5, TINY_PNG)
        sid, mid = make_session_with_image(uid, rel)
        headers = {"Authorization": f"Bearer {create_access_token(uid)}"}
        body = client.get(f"/message/{sid}", headers=headers).json()
        assert body[0]["image_url"] == f"/message/image/{mid}"
