from fastapi import APIRouter
from fastapi.responses import JSONResponse

from core.runtime_state import PRELOAD

router = APIRouter(tags=["health"])


# ★ 这两个探针是 async def，不是普通的 def —— 这是有意的。
#
#   在 FastAPI 里，`def` 端点会被丢进线程池执行（默认 40 个线程）。
#   本项目的对话接口是同步的（LangGraph / Chroma / SQLite 都是同步库），
#   每个进行中的流式会话都会占住一个工作线程。
#   如果并发会话把 40 个线程全占满，`def` 写的探针也会跟着排队——
#   表现就是"服务还能用，但 /health 超时"，Docker/K8s 会误判并重启容器。
#
#   改成 async def 后，这两个探针直接在事件循环里跑（只读内存标志，不做 I/O），
#   无论线程池多忙都能立刻回答。
#
#   注意：这里刻意**不查数据库**。探针要的是"进程活着、依赖初始化成功"，
#   不是"每条链路都通"；查库会让探针自己也变慢、变成新的故障点。
@router.get("/health")
async def health():
    """存活探针

    预热失败时返回 503，而不是永远 ok：
    预热失败（检查点不可用、模型/索引加载出错）意味着**每条对话请求都会失败**，
    这种状态如果还报 ok，监控和 Docker healthcheck 就形同虚设。
    """
    if PRELOAD["error"]:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "detail": PRELOAD["error"]},
        )
    return {"status": "ok"}


@router.get("/ready")
async def ready():
    """就绪探针：检索链路 + Agent 图都准备好了才算 ready

    前端用它决定"要不要让用户发消息"（没 ready 时发送会提示模型加载中）。
    只查 retriever 不够：图没编译好、检查点打不开，一样回不了话。
    """
    from modules.rag.retriever import is_ready

    if PRELOAD["error"]:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "detail": PRELOAD["error"]},
        )
    if not is_ready() or not PRELOAD["ready"]:
        return JSONResponse(status_code=503, content={"status": "loading"})
    return {"status": "ok"}
