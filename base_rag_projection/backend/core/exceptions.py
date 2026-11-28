# 业务异常基类
class BusinessError(Exception):
    """业务异常基类：可预期的错误都继承它"""
    status_code = 400
    default_message = "业务处理失败"

    def __init__(self, message: str | None = None):
        self.message = message or self.default_message
        super().__init__(self.message)

class AuthError(BusinessError):
    status_code = 401
    default_message = "认证失败"

class NotFoundError(BusinessError):
    status_code = 404
    default_message = "资源不存在或无权访问"

class ForbiddenError(BusinessError):
    """无权限（已登录，但角色不够）

    和 AuthError(401) 的区别要分清：
      401 = 你是谁我不知道 → 请先登录
      403 = 我知道你是谁，但你不能干这事 → 别白费力气
    混用会导致前端不知道该"跳登录页"还是"提示无权限"。
    """
    status_code = 403
    default_message = "无权限执行该操作"

class ConflictError(BusinessError):
    """状态冲突：请求本身合法，但当前状态不允许这么做

    典型场景：坐席点"通过"时，这张审批单对应的挂起状态已经不存在了
    （服务重启过 / 检查点没持久化 / 已被别人处理）。
    这时既不是 400（参数没错）也不是 404（审批单确实在），用 409 最准确。
    """
    status_code = 409
    default_message = "当前状态不允许该操作"
