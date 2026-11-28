# auth/roles.py —— 基于角色的访问控制（RBAC）
#
# 为什么单独一个文件：
#   之前所有接口都只校验"登录了没有"，于是任何普通用户都能
#   调用 /agent/resume 批准自己的退款申请、也能看到所有用户的待审批工单。
#   权限判断必须有一个**唯一的出口**，否则每个路由各写一遍必然漏。
#
# 三个角色：
#   user   普通用户：聊自己的会话、看自己的工单
#   seater 坐席：+ 看待审批列表、审批工单、看运营看板
#   admin  管理员：等同 seater（预留后续系统配置权限）
#
# 为什么普通用户注册时不能指定角色：
#   否则任何人都能注册成 seater 给自己批退款 —— 这是最典型的提权漏洞。
#   坐席账号只能由种子数据或管理员创建。

from fastapi import Depends

from modules.auth.dependencies import get_current_user
from share.db.models import User
from core.exceptions import ForbiddenError

ROLE_USER = "user"
ROLE_SEATER = "seater"
ROLE_ADMIN = "admin"
ROLE_OPERATOR = "operator"


SEATER_ROLES = {ROLE_SEATER, ROLE_ADMIN}   # 客服域：审批 / 工单 / 人工会话
OPERATOR_ROLES = {ROLE_OPERATOR, ROLE_ADMIN}    # 运营域：看板 / 轨迹；管理员有所有权限

def role_of(user: User | None) -> str:
    """取用户角色，兜底为 user（老库迁移过来的行可能没有 role）"""
    role = getattr(user, "role", None)
    return role or ROLE_USER


def require_seater(current_user: User = Depends(get_current_user)) -> User:
    """坐席及以上权限

    用法：
        @router.post("/agent/resume")
        def resume(..., current_user: User = Depends(require_seater)):
    """
    if role_of(current_user) not in SEATER_ROLES:
        raise ForbiddenError("该操作需要坐席或管理员权限，请联系管理员开通")
    return current_user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    """管理员权限（预留给系统配置类接口）"""
    if role_of(current_user) != ROLE_ADMIN:
        raise ForbiddenError("该操作需要管理员权限")
    return current_user

def require_operator(current_user: User = Depends(get_current_user)) -> User:
    """运营端权限"""
    if role_of(current_user) not in OPERATOR_ROLES:
        raise ForbiddenError("该操作需要运营端或管理员权限，请联系管理员开通")
    return current_user
