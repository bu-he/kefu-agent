# modules/order/tools.py —— 订单查询工具（供 function calling 使用）
#
# 为什么订单不用检索（RAG），而用工具调用：
#   1. 订单是结构化数据：靠"单号精确匹配"而不是"语义相似"；
#   2. 是实时数据：下单/发货后马上要能查到，不可能等向量入库；
#   3. 按用户隔离：工具里强制 user_id 过滤，检索层做不到行级权限；
#   4. 查询是只读操作，没有副作用，适合交给模型决定"什么时候调"。
#
# ★ 安全红线：user_id 只能从运行时 config 注入，**绝不能出现在工具参数里**。
#   一旦它进了 args_schema，模型就能伪造 {"user_id": 1} 去查别人的订单。

import re

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from config.logger import logger
from modules.order import service as order_service
from share.db.database import SessionLocal

# 与 service.generate_order_no 的格式保持一致：ORD + 14 位时间 + 6 位字母数字
ORDER_NO_RE = re.compile(r"^ORD\d{14}[A-Z0-9]{6}$")

# 状态码 → 中文。映射放在代码里，模型只负责组织句子，
# 否则同一个 refunding 会被模型说成"退款中/退款处理中/正在退钱"三种版本。
_STATUS_TEXT = {
    "pending_payment": "待支付",
    "paid": "已支付，等待发货",
    "shipped": "已发货",
    "completed": "已完成",
    "cancelled": "已取消",
    "refunding": "退款处理中",
    "refunded": "已退款",
}

# 没给单号时最多列几笔，避免把整个订单列表倒给模型
_RECENT_LIMIT = 3


class QueryOrderInput(BaseModel):
    """工具入参

    只有 order_no 一个字段：任何与"查谁"相关的信息都不允许由模型决定。
    """
    order_no: str | None = Field(
        default=None,
        description=(
            "订单号，通常以 ORD 开头（ORD + 14 位数字 + 6 位字母数字）。"
            "用户明确提供了才填；没有提供就留空，服务端会返回最近几笔订单供选择。"
            "禁止猜测或改写订单号。"
        ),
    )


def normalize_order_no(raw: str | None) -> str:
    """把用户/模型给的订单号整理成规范形式

    真实输入里常见："订单号：ORD2026..."、"ord2026... "、"ORD 2026..."。
    统一去掉前缀文字、空格，并转大写。
    """
    if not raw:
        return ""
    text = raw.strip().upper().replace(" ", "")
    # 去掉"订单号/单号:"这类前缀（中文冒号、英文冒号都处理）
    text = re.sub(r"^(订单号|单号|ORDER)[:：]?", "", text)
    return text


def build_order_view(order) -> dict:
    """把 ORM 对象转成"可展示、可序列化"的精简视图

    不直接 dump 整行：user_id、内部主键、updated_at 对模型没有价值，
    还会扩大泄露面。
    """
    return {
        "order_no": order.order_no,
        "product": order.product_name,
        "quantity": order.quantity,
        "price": f"{order.price:.2f}",
        "total": f"{order.total:.2f}",
        "status": order.status,
        "status_text": _STATUS_TEXT.get(order.status, order.status),
        "tracking_no": order.tracking_no,
        "has_tracking": bool(order.tracking_no),
        "created_at": order.created_at.strftime("%Y-%m-%d %H:%M"),
    }


def _logistics_note(view: dict) -> str:
    """物流说明：只有单号，没有轨迹

    没接快递 100 / 快递鸟这类接口之前，绝不能描述"到哪了"——
    编一条看起来合理的轨迹比说"查不到"更糟。
    """
    if view["status"] in ("shipped", "completed"):
        if view["has_tracking"]:
            return f"物流单号 {view['tracking_no']}，可在承运商官网查询最新轨迹。"
        return "商家已发货，但系统里还没有物流单号，建议联系人工核实。"
    if view["status"] == "paid":
        return "已支付，等待仓库发货。"
    if view["status"] == "pending_payment":
        return "尚未支付，支付后才会安排发货。"
    return ""


def lookup_order(db: Session, user_id: int, order_no: str | None = None) -> dict:
    """订单查询的纯业务逻辑（不依赖 LangChain，方便单测与兜底复用）

    返回结构固定，模型和代码兜底都按这个结构消费：
      ok       查询本身是否成功（False 表示内部错误/参数非法）
      found    找到几笔
      orders   订单视图列表（最多 3 笔）
      note     物流说明
      ask_user 需要用户补充信息时的提示语
    """
    normalized = normalize_order_no(order_no)

    if normalized and not ORDER_NO_RE.match(normalized):
        return {
            "ok": False,
            "reason": "invalid_format",
            "found": 0,
            "orders": [],
            "ask_user": "订单号格式不正确，应为 ORD + 14 位数字 + 6 位字母数字，请核对后重新提供。",
        }

    if normalized:
        order = order_service.get_order(db, user_id=user_id, order_no=normalized)
        if order is None:
            # 不区分"不存在"和"不是你的订单"：否则等于告诉对方这个单号存在，
            # 可以被用来批量试探他人订单。
            return {
                "ok": True,
                "found": 0,
                "orders": [],
                "ask_user": "未找到该订单，请核对订单号后再试。",
            }
        view = build_order_view(order)
        return {
            "ok": True,
            "found": 1,
            "orders": [view],
            "note": _logistics_note(view),
        }

    # 没给单号：最多列最近 3 笔供用户选择，不做任何猜测
    orders = order_service.get_orders(db, user_id)[:_RECENT_LIMIT]
    if not orders:
        return {
            "ok": True,
            "found": 0,
            "orders": [],
            "ask_user": "您还没有订单记录。",
        }
    views = [build_order_view(o) for o in orders]
    return {
        "ok": True,
        "found": len(views),
        "orders": views,
        "note": _logistics_note(views[0]) if len(views) == 1 else "",
        "ask_user": (
            "请告诉我具体是哪一笔订单，或直接提供订单号。"
            if len(views) > 1 else ""
        ),
    }


@tool("query_order", args_schema=QueryOrderInput)
def query_order(order_no: str | None = None, config: RunnableConfig = None) -> dict:
    """查询当前登录用户本人的订单状态、金额和物流信息。

    适用场景：
      - "我的订单到哪了"
      - "发货了吗 / 什么时候发货"
      - "物流单号是多少" / "物流怎么不动了"
      - "我买的东西是什么状态"

    不适用场景（不要调用本工具）：
      - 申请退款、退货、取消订单 → 属于退款流程，需要人工审批
      - 投诉物流或商品质量 → 应转人工坐席

    用户没有提供订单号时传空即可，服务端会返回最近几笔订单供其选择；
    **禁止猜测或编造订单号**。
    """
    configurable = (config or {}).get("configurable", {}) or {}
    user_id = configurable.get("user_id")
    if not user_id:
        logger.error("[query_order] 缺少 user_id，拒绝执行")
        return {"ok": False, "reason": "unauthorized", "ask_user": "登录状态异常，请重新登录后再试。"}

    db = SessionLocal()
    try:
        result = lookup_order(db, user_id=int(user_id), order_no=order_no)
        logger.info(
            f"[query_order] 用户 {user_id} 查询订单："
            f"输入={order_no!r} 命中={result.get('found')}"
        )
        return result
    except Exception:
        logger.exception("[query_order] 查询失败")
        # 工具异常必须转成结构化结果，否则会让整张图崩掉
        return {"ok": False, "reason": "internal_error", "ask_user": "查询暂时失败，请稍后再试或转人工。"}
    finally:
        db.close()
