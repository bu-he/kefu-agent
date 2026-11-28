# core/runtime_state.py —— 进程级的运行时状态
#
# 为什么单独一个模块，而不是放在 main.py 里：
#   health 路由要读它，main 要写它。放 main 里就成了循环导入
#   （main → router.health → main），只能靠函数内延迟导入绕过，很难看。
#
# 里面存的是"启动预热的结果"：
#   ready=True  → 检索链路与 Agent 图都准备好了
#   error=None  → 没出错；非空表示预热失败，服务实际不可用
#
# 为什么需要它：预热跑在 daemon 线程里，线程里的异常**不会**让进程退出，
# 也不会影响 /health 返回 ok。如果不记下来，配置错了（比如检查点没持久化、
# 模型名写错）服务会"看起来健康、实际每条请求都失败"。

PRELOAD = {
    "ready": False,
    "error": None,
}
