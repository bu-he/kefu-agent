# graph/checkpointer.py —— 图状态的持久化
#
# checkpointer 是 interrupt（中断）能work的前提：
#   图被 interrupt 挂起时，当前状态必须存到某个地方，
#   否则进程一重启、请求一结束，状态就没了，也就无从「恢复」。
#
# 两种实现的取舍：
#   SqliteSaver  ：状态存到磁盘 SQLite 文件，重启服务后还能恢复（生产可用）
#   InMemorySaver：状态存内存，进程重启即丢失（只适合开发和测试）
#
# 这里做成工厂函数 + 自动降级：
#   装了 langgraph-checkpoint-sqlite 就用 SqliteSaver，
#   没装就自动降级到内存版并打印警告，保证项目不会因为缺一个包就跑不起来。
#
# 安装命令：pip install langgraph-checkpoint-sqlite

import threading

from config.logger import logger
from config.settings import Settings

settings = Settings()

_checkpointer = None
_lock = threading.Lock()


def get_checkpointer():
    """获取全局唯一的 checkpointer 实例

    为什么要全局唯一 + 加锁：
      每次请求都新建一个 SqliteSaver 会重复打开数据库连接，
      而且 InMemorySaver 每次新建就等于「状态全丢」。
      单例 + 双检锁是项目里既有的模式（见 rag/retriever.py），保持一致。
    """
    global _checkpointer
    if _checkpointer is not None:
        return _checkpointer

    with _lock:
        if _checkpointer is not None:
            return _checkpointer

        try:
            from langgraph.checkpoint.sqlite import SqliteSaver

            settings.checkpoint_dir.mkdir(parents=True, exist_ok=True)
            db_path = settings.checkpoint_dir / "checkpoints.db"
            # 注意：这里长连接不关闭，所以需要 check_same_thread=False
            import sqlite3
            conn = sqlite3.connect(str(db_path), check_same_thread=False)
            _checkpointer = SqliteSaver(conn)
            logger.info(f"checkpointer 使用 SqliteSaver，持久化文件：{db_path}")

        except ImportError:
            # ★ 关键保护：HITL 打开时，内存检查点是**一定会出事**的配置。
            #
            #   真实故障（2026-10-22）：服务用没装该包的 python 启动 → 降级为内存版，
            #   审批挂起的状态只存在进程里。当时点"通过"是好的（同一个进程）。
            #   但重启服务（换成装了包的 venv）后，内存状态没了：
            #   前端点"通过" → 后端拿一个空 thread 去 Command(resume=...) →
            #   LangGraph 把它当成**新一轮对话的输入** → classify 读 state["question"] →
            #   KeyError: 'question'，按钮点了没反应。
            #
            #   这种"跨进程才暴露"的问题最难查，所以宁可启动就失败：
            #   要么装上包，要么显式把 TICKET_AUTO_APPROVE 打开（不需要恢复能力）。
            if not settings.ticket_auto_approve:
                raise RuntimeError(
                    "启动失败：当前配置 TICKET_AUTO_APPROVE=false（需要人工审批），"
                    "但未安装 langgraph-checkpoint-sqlite，审批挂起的状态无法持久化。\n"
                    "后果：服务重启后，待审批单点『通过』会报 KeyError: 'question'（图被当成新对话从头跑）。\n"
                    "修复（任选其一）：\n"
                    "  1) 用装了依赖的解释器启动：在项目 venv 里 pip install langgraph-checkpoint-sqlite==3.1.2\n"
                    "     并确认启动命令用的是这个 venv 的 python（不是系统全局 python）\n"
                    "  2) 或者把 TICKET_AUTO_APPROVE 设为 true（不需要人工审批，也就不需要恢复状态）"
                )

            from langgraph.checkpoint.memory import InMemorySaver

            _checkpointer = InMemorySaver()
            logger.warning(
                "未安装 langgraph-checkpoint-sqlite，已降级为 InMemorySaver："
                "**服务重启后中断的会话将无法恢复**。"
                "生产环境请执行：pip install langgraph-checkpoint-sqlite"
            )

    return _checkpointer
