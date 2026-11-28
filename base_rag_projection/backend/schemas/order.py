from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field

class ListOrder(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    order_no: str = Field(description="订单号")
    product_name: str = Field(description="商品名称")
    price: float = Field(description="商品单价")
    quantity: int = Field(description="商品数量")
    total: float = Field(description="商品总金额")
    status: str = Field(description="订单状态")
    tracking_no: str | None = Field(default=None, description="物流单号")
    created_at: datetime = Field(description="订单创建时间")
    updated_at: datetime = Field(description="订单更新时间")

class GetOrderResponse(BaseModel):
    list_orders: list[ListOrder] = Field(description="订单列表")