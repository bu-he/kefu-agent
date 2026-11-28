from fastapi import APIRouter,Depends
from modules.order import service
from share.db.database import get_db
from modules.auth.dependencies import get_current_user
from share.db.models.user import User
from sqlalchemy.orm import Session
from schemas.order import GetOrderResponse,ListOrder

import random
from decimal import Decimal

router = APIRouter(prefix="/order",tags=["order"])

@router.get("/get_orders",response_model=GetOrderResponse)
def list_orders(db:Session=Depends(get_db),current_user:User=Depends(get_current_user)):
    return {"list_orders": service.get_orders(db, current_user.id)}
    

# ── 演示用：随机下一单 ─────────────────────────────────────
# 真实项目里下单属于商品/交易域，这里只是为了"我的订单"页有数据可看。
# 三条约束：
#   1. 只能用当前登录用户的 id（绝不能收 user_id 参数，否则就是越权下单）；
#   2. 订单号走 service.generate_order_no()，避免重复点击撞唯一索引；
#   3. 商品/数量随机，状态只取"待支付 / 已支付"——造"已发货却没物流单号"
#      这种自相矛盾的数据，演示时反而显得系统有问题。
_DEMO_PRODUCTS = [
    ("智能降噪耳机", "399.00"),
    ("便携充电宝 20000mAh", "129.00"),
    ("机械键盘 87 键", "499.00"),
    ("桌面氛围灯", "89.00"),
    ("无线鼠标", "159.00"),
]


@router.post("/mock_order")
def mock_order(db:Session=Depends(get_db),current_user:User=Depends(get_current_user)):
    """演示下单：给当前用户随机生成一笔订单"""
    product_name, price = random.choice(_DEMO_PRODUCTS)
    order = service.create_order(
        db,
        user_id=current_user.id,
        order_no=service.generate_order_no(),
        product_name=product_name,
        quantity=random.randint(1, 3),
        price=Decimal(price),
        status=random.choice(["pending_payment", "paid"]),
    )
    return {"message": f"已生成演示订单 {order.order_no}", "order_no": order.order_no}
   
    

