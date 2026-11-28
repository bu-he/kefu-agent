from ..models import UserOrder
from datetime import datetime
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session


def create_order(db:Session,user_id:int,status:str,order_no:str,product_name:str,quantity:int,price,total):
    order=UserOrder(
        user_id=user_id,status=status,order_no=order_no,
        product_name=product_name,quantity=quantity,price=price,total=total
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order
    return order

def get_orders_by_user_id(db:Session,user_id:int):
    stmt = (
        select(UserOrder)
        .where(UserOrder.user_id == user_id)
        .order_by(UserOrder.updated_at.desc())
    )
    return list(db.execute(stmt).scalars().all())



def get_order_by_user_and_order_no(db:Session,user_id:int,order_no:str):
     # 订单号随机后缀大小写混排，而工具层会统一转大写后传入；
     # 用 lower() 两侧比较，避免"用户给对了单号却查不到"。
     stmt=select(UserOrder).where(
         UserOrder.user_id==user_id,
         func.lower(UserOrder.order_no)==order_no.lower(),
     )
     return db.execute(stmt).scalars().first()
     



def update_order_status(db:Session,user_id:int,order_no:str,status:str):
     order=get_order_by_user_and_order_no(db,user_id,order_no)
     if not order :
         return None
     order.status=status
     db.commit()
     db.refresh(order)
     return order

def delete_order(db:Session,user_id:int,order_no:str):
    order=get_order_by_user_and_order_no(db,user_id=user_id,order_no=order_no)
    if order is None :
        return None 
    db.delete(order)
    db.commit()
    return True
        








