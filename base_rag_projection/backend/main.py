from contextlib import asynccontextmanager
from pathlib import Path
import threading
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from api.router import (agent, auth, feedback, health, message, ops,
                        order, seater, session, ticket)
from config.logger import logger
from config.settings import Settings
from share.db.init_db import init_db
from core.handlers import register_exception_handlers

settings = Settings()

# 前端构建产物目录（Vue 版）。存在就顺带托管，这样生产环境只需要起一个进程。
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


def _preload():
    """后台预热：把最贵的初始化挪出关键路径

    为什么必须放后台线程：
      实测（热缓存）import agent.agent_service 要 6.9s（冷启动 21.6s，
      里面是 langchain/langgraph 全家桶），get_retriever_service() 还要 4.6s。
      启动时同步做完，/health 会有十几秒不可用，容器健康检查直接判定失败。

    为什么两个都要调：
      · get_retriever_service()  —— 贵在"模型 + 索引"（4.6s）
      · get_agent_service()      —— 调用本身只有 42ms（建图 + 打开检查点），
        但它会触发上面那条 7~22s 的 import 链。不预热的话，这段耗时
        会落到**第一个用户的请求**上，首字延迟直接变成十几秒。

    失败要能被看见：
      线程里的异常不会让进程退出，也不会影响 /health。所以这里捕获后写进
      core.runtime_state，由 /health、/ready 返回 503 —— 否则会出现
      "服务看起来健康、实际每条请求都失败"这种最难查的状态。
    """
    from core.runtime_state import PRELOAD

    start = time.perf_counter()
    try:
        # 先检索链路（更慢、更核心），再 Agent 图
        from modules.rag.retriever import get_retriever_service

        get_retriever_service()
        t_retriever = time.perf_counter()

        from modules.agent.agent_service import get_agent_service

        get_agent_service()
        t_agent = time.perf_counter()

        PRELOAD["ready"] = True
        PRELOAD["error"] = None
        logger.info(
            f"预热完成：检索链路 {t_retriever - start:.2f}s，"
            f"Agent 图 {t_agent - t_retriever:.2f}s"
        )
    except Exception as e:
        PRELOAD["error"] = f"{type(e).__name__}: {e}"
        PRELOAD["ready"] = False
        logger.critical(
            f"预热失败，服务不可用（/health 会返回 503）：{type(e).__name__}: {e}"
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    start = time.perf_counter()
    threading.Thread(target=_preload, daemon=True).start()
    logger.info(f"启动初始化完成，耗时 {time.perf_counter() - start:.2f} 秒")
    yield


app = FastAPI(
    title="智能客服 Agent",
    description="LangGraph 编排 + RAG 检索 + 人工审批 + 运营看板",
    version="2.0.0",
    lifespan=lifespan,
)
register_exception_handlers(app)

# ── CORS ─────────────────────────────────────────────────
# 开发时前端跑在 Vite（5173），生产时由本服务托管（同源，不需要 CORS）。
origins = [
    "http://localhost",
    "http://localhost:3000",
    "http://localhost:5173",      # Vite dev server
    "http://localhost:8080",
    "http://127.0.0.1",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:5500",
    "http://127.0.0.1:8080",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── 路由 ─────────────────────────────────────────────────
app.include_router(health.router)
app.include_router(auth.router)
app.include_router(session.router)
app.include_router(message.router)
app.include_router(agent.router)
app.include_router(ticket.router)
app.include_router(feedback.router)
app.include_router(order.router)
# 按域聚合：seater = /handoff/* + /seater/*；ops = /ops/*（含知识库）
app.include_router(seater.router)
app.include_router(ops.router)



@app.get("/api/info")
def info():
    """给前端用的元信息（不要求登录）"""
    return {
        "name": "智能客服 Agent",
        "version": "2.0.0",
        "frontend_built": FRONTEND_DIST.exists(),
        "features": ["RAG 检索", "多轮指代", "人工审批", "引用溯源", "运营看板"],
    }


# ── 前端静态托管（放最后，避免盖住 API 路由）────────────
# 用 hash 路由（vue-router createWebHashHistory），
# 所以不需要"未知路径回退到 index.html"这类 SPA 服务器配置。
if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="web")
    logger.info(f"已托管前端构建产物：{FRONTEND_DIST}")
else:
    @app.get("/")
    def hello():
        return {
            "message": "Hello World",
            "hint": "前端尚未构建。开发请用 Vite：cd frontend && pnpm dev；或构建：pnpm build",
        }
