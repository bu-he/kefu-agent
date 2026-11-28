# 多阶段构建：先用 Node 构建 Vue 前端，再把产物塞进 Python 镜像
# 这样最终镜像里没有 node_modules，也不需要单独部署一个静态服务器

# ── 阶段 1：构建前端 ──────────────────────────────────────
FROM node:22-alpine AS web
WORKDIR /web
RUN corepack enable

# 先只拷依赖清单：源码变了也能复用这一层缓存
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY frontend/ ./
RUN pnpm build

# ── 阶段 2：运行时 ───────────────────────────────────────
FROM python:3.12-slim
WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# 系统依赖：chromadb 需要编译工具链的情况很少见，但 sqlite3 是内置的
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend/ /app/backend/
# 前端产物放在 backend 的同级目录：main.py 里 FRONTEND_DIST 就是这么算的
COPY --from=web /web/dist /app/frontend/dist

WORKDIR /app/backend
EXPOSE 8000

# 健康检查直接用已有的 /health
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
