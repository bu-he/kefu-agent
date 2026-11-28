from share.db import repository as repo
from sqlalchemy.orm import Session
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from share.db.models.order import ORDER_STATUS_PENDING
from core.exceptions import BusinessError, ConflictError, NotFoundError
from sqlalchemy.exc import IntegrityError



import secrets
_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"  # 只生成大写，避免口述/复制时大小写歧义
def generate_order_no(prefix: str = "ORD") -> str:
    ts = datetime.now().strftime("%Y%m%d%H%M%S")
    rand = "".join(secrets.choice(_ALPHABET) for _ in range(6))
    return f"{prefix}{ts}{rand}"  






_CENT = Decimal("0.01")


def _money(value) -> Decimal:
    """金额统一量化到分，避免 float 进 Numbers 字段带来精度误差"""
    return Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP)


def create_order(db:Session,
                 user_id:int,
                 order_no:str,
                 product_name:str,
                 quantity:int,
                 price:Decimal,
                 status:str = ORDER_STATUS_PENDING):
    """创建订单：单价由调用方给，总额在这里算好并落库

    为什么 total 不在数据库里用生成列算：
      · 真实业务里 total 可能含运费/满减/优惠券，不等于 price × quantity；
      · 订单金额是**下单时的快照**，不能被商品改价影响。
    所以写入时算一次、存下来，读取时直接展示。
    """
    if quantity <= 0:
        raise BusinessError("商品数量必须大于 0")
    unit_price = _money(price)
    if unit_price < 0:
        raise BusinessError("商品单价不能为负数")
    total = (unit_price * quantity).quantize(_CENT, rounding=ROUND_HALF_UP)

    user=repo.get_user_by_id(db,user_id)
    if not user:
        raise NotFoundError("用户不存在")
    try:
        return repo.create_order(
            db, user_id=user_id, order_no=order_no,
            product_name=product_name, quantity=quantity,
            price=unit_price, total=total, status=status,
        )
    except IntegrityError:
        db.rollback()          # 必须回滚，否则 Session 后续不可用
        raise ConflictError("订单号已存在，请更换后重试")

def get_orders(db:Session,user_id:int,):
    user=repo.get_user_by_id(db,user_id)
    if not user:
        raise NotFoundError("用户不存在")
    
    return repo.get_orders_by_user_id(db,user_id)


def get_order(db:Session,user_id:int,order_no:str):
    """按订单号查当前用户的订单（必须带 user_id，防止越权）"""
    return repo.get_order_by_user_and_order_no(db,user_id,order_no)


if __name__ == "__main__":
    from share.db.database import SessionLocal
    db = SessionLocal()
    user_id=1
    order_no=generate_order_no()
    product_name="商品A"
    quantity=2
    amount = Decimal("100.00")   # 单价
    order=create_order(db,user_id,order_no,product_name,quantity,amount)
    print(order)
    orders=get_orders(db,user_id)
    print(orders)
