# graph/context.py —— LangGraph 的运行时上下文（Context）
#
# State 和 Context 的分工（这是最容易混的地方）：
#
#   State   ：图内部流转的数据，会被 checkpointer 序列化保存。
#             例如：消息、意图、检索结果、重试次数。
#   Context ：本次请求能用的「外部资源」，不被序列化，每次请求由 API 层注入。
#             例如：数据库 Session、user_id、session_id。
#
# 为什么 db 绝对不能放进 State：
#   1. SQLAlchemy 的 Session 无法 JSON 序列化 → checkpointer 存的时候直接报错。
#   2. 就算能存，Session 绑定的是某一次数据库连接。
#      中断恢复可能发生在几分钟甚至第二天，那时这个连接早就失效了。
#   3. 多用户并发时，一个连接被多个请求共享会造成事务错乱。
#
# 所以：State 放「数据」，Context 放「句柄」。

from dataclasses import dataclass

from sqlalchemy.orm import Session


@dataclass
class AgentContext:
    """一次 Agent 请求的外部依赖

    注意 db: Session 这里冒号后面必须有空格。
    如果写成 db:Session（没空格），@dataclass 会把 db 当成「字段名」，
    字段名是 "db:Session" 这个非法标识符，实例化时会直接报错。
    """
    db: Session
    user_id: int
    session_id: int
    persist_messages: bool = True   # 是否把本轮问答写入 messages 表（评测时可关掉）
