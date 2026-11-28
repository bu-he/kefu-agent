# tests/test_order_tools.py —— 订单查询工具与业务逻辑
#
# 这里测的是"工具背后的确定性逻辑"（归一化、视图、权限过滤），
# 不调用真实 LLM：模型选不选工具属于 prompt/模型问题，不该混进单测。

from datetime import datetime
from decimal import Decimal

from modules.order import service as order_service
from modules.order.tools import build_order_view, lookup_order, normalize_order_no
from share.db import repository as repo
from share.db.database import TestSessionLocal


ORDER_NO = "ORD20260101120000ABC123"


def _make_user(username="u_order"):
    db = TestSessionLocal()
    user = repo.create_user(db, username, "hash")
    db.commit()
    return db, user


def _make_order(db, user_id, order_no=ORDER_NO, status="shipped", tracking_no="SF123"):
    order = order_service.create_order(
        db, user_id=user_id, order_no=order_no,
        product_name="扫地机器人 X3", quantity=1, price=Decimal("1999.00"),
    )
    if status != order.status or tracking_no:
        order.status = status
        order.tracking_no = tracking_no
        db.commit()
    return order


class TestNormalize:
    def test_去掉前缀空格并转大写(self):
        assert normalize_order_no(" 订单号：ord20260101120000abc123 ") == ORDER_NO

    def test_空值返回空串(self):
        assert normalize_order_no(None) == ""
        assert normalize_order_no("   ") == ""


class TestBuildView:
    def test_状态映射与金额格式(self):
        class Fake:
            order_no = ORDER_NO
            product_name = "扫地机器人 X3"
            quantity = 2
            price = Decimal("1999.5")
            total = Decimal("3999.00")
            status = "refunding"
            tracking_no = None
            created_at = datetime(2026, 1, 1, 12, 0)

        view = build_order_view(Fake())
        assert view["status_text"] == "退款处理中"
        assert view["price"] == "1999.50"
        assert view["total"] == "3999.00"
        assert view["has_tracking"] is False


class TestLookupOrder:
    def test_创建订单时按单价乘数量算总额(self):
        db, user = _make_user("calc_user")
        order = order_service.create_order(
            db, user_id=user.id, order_no="ORD20260101120000CALC01",
            product_name="滤网", quantity=3, price=Decimal("99.99"),
        )
        assert order.price == Decimal("99.99")
        assert order.total == Decimal("299.97")
        db.close()

    def test_精确命中返回一笔(self):
        db, user = _make_user()
        _make_order(db, user.id)
        data = lookup_order(db, user.id, ORDER_NO)
        assert data["found"] == 1
        assert data["orders"][0]["order_no"] == ORDER_NO
        assert data["orders"][0]["has_tracking"] is True
        assert "物流单号" in data["note"]
        db.close()

    def test_无单号返回最近订单并要求选择(self):
        db, user = _make_user()
        _make_order(db, user.id, order_no=ORDER_NO)
        _make_order(db, user.id, order_no="ORD20260101120000XYZ789")
        data = lookup_order(db, user.id, None)
        assert data["found"] == 2
        assert data["ask_user"]
        db.close()

    def test_不能查别人的订单(self):
        db, owner = _make_user("owner")
        _, other = _make_user("other")
        _make_order(db, owner.id)
        data = lookup_order(db, other.id, ORDER_NO)
        # 统一按"未找到"处理，不暴露该单号是否存在
        assert data["found"] == 0
        assert "未找到" in data["ask_user"]
        db.close()

    def test_格式非法直接拒绝(self):
        db, user = _make_user()
        data = lookup_order(db, user.id, "12345")
        assert data["ok"] is False
        assert data["reason"] == "invalid_format"
        db.close()

    def test_无订单用户(self):
        db, user = _make_user("empty_user")
        data = lookup_order(db, user.id, None)
        assert data["found"] == 0
        assert "还没有订单" in data["ask_user"]
        db.close()
