# share/db/models/order.py —— 用户订单表
#
# 为什么客服系统需要订单：
#   售后类问题（"我的订单到哪了""这个能退吗""买贵了能补差价吗"）光靠知识库答不了，
#   必须先按订单号查到这笔订单的真实状态，AI 才能给出有依据的回答，
#   否则只能让用户自己去找订单，体验极差。

from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

# 订单状态：金额相关的展示/判断都依赖它，所以集中定义，避免各处写字符串
ORDER_STATUS_PENDING = "pending_payment"   # 待支付
ORDER_STATUS_PAID = "paid"                 # 已支付，待发货
ORDER_STATUS_SHIPPED = "shipped"           # 已发货
ORDER_STATUS_COMPLETED = "completed"       # 已完成
ORDER_STATUS_CANCELLED = "cancelled"       # 已取消
ORDER_STATUS_REFUNDING = "refunding"       # 退款中
ORDER_STATUS_REFUNDED = "refunded"         # 已退款


class UserOrder(Base):
    __tablename__ = "user_orders"

    # 金额与数量不允许出现负数/零，放在数据库层兜底
    # （SQLite 不强制外键，但 CHECK 约束是强制生效的）
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_user_orders_quantity_positive"),
        CheckConstraint("price >= 0", name="ck_user_orders_price_non_negative"),
        CheckConstraint("total >= 0", name="ck_user_orders_total_non_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    # 归属用户：客服只能看到本人的订单，按用户查订单也走这个索引
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), nullable=False, index=True
    )

    # 订单号：业务主键，客服和用户沟通时用的就是它，必须唯一
    order_no: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )

    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    # 金额一律用 Numeric 而非 Float：Float 存钱会有精度误差（0.1+0.2 那类问题），
    # 退款/补差价的计算不能建立在近似值上。
    #
    # price 是**下单时的单价快照**，不是商品当前售价：
    # 商品改价后历史订单金额不能跟着变。
    # total 是**成交总额快照**，由 service 在写入时算好并落库
    # （含运费/折扣时 total ≠ price × quantity，所以不能靠数据库重算）。
    # 不设默认值：漏传价格会直接报错，而不是静默产生 0 元订单。
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)

    status: Mapped[str] = mapped_column(
        String(20), default=ORDER_STATUS_PAID, nullable=False, index=True
    )

    # 物流单号：未发货时为空，所以 nullable
    tracking_no: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now, nullable=False
    )
