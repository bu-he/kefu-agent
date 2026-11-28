# 智服 · 智能客服 Agent

基于 **LangGraph 显式编排**的客服 Agent：混合检索 + 阈值拒答 + 人工审批 + 引用溯源 + 运营闭环。
后端 FastAPI，前端 Vue 3，一条命令起全栈。

<p>
<img alt="python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
<img alt="fastapi" src="https://img.shields.io/badge/FastAPI-0.136-009688?logo=fastapi&logoColor=white">
<img alt="langgraph" src="https://img.shields.io/badge/LangGraph-1.2-1C3C3C">
<img alt="vue" src="https://img.shields.io/badge/Vue-3.5-42B883?logo=vue.js&logoColor=white">
<img alt="tests" src="https://img.shields.io/badge/tests-178%20passed-brightgreen">
</p>

---

## 技术栈

| 层 | 技术 |
| --- | --- |
| 后端 | Python 3.11+、FastAPI 0.136、Uvicorn、Pydantic v2 + pydantic-settings |
| Agent 编排 | LangGraph 1.2（StateGraph / interrupt / SqliteSaver 持久化） |
| 模型与检索 | LangChain 1.4、OpenAI 兼容协议（DashScope）、Chroma 1.5、BM25 + jieba、bge-reranker（可选本地） |
| 存储 | SQLAlchemy 2.0 + SQLite：业务库 `kefu.db`，检查点 `checkpoints.db`，向量库 `chroma_db` |
| 认证 | JWT（python-jose）+ bcrypt |
| 前端 | Vue 3.5、Vue Router 4、Vite 6；无 UI 框架、无图表库（手写 SVG） |
| 部署 | Docker 多阶段构建（Node 构建前端 → Python 镜像）、docker-compose |

---

## 它解决什么问题

提供智能问答服务，分析用户问题，根据用户不同意图执行固定流程；同时覆盖完整的客服工作流——知识库、订单、工单审批、人工接管、坐席工作台和运营看板。

**功能**

| 模块 | 能力 |
| --- | --- |
| 智能问答 | 向量 + BM25 混合检索、重排、阈值拒答、多轮指代消解、流式输出、引用溯源 |
| 多模态 | 用户发图，视觉模型识别错误码 / 故障现象，参与当轮检索 |
| 订单 | 订单与物流查询工具，按登录用户隔离 |
| 工单审批 | 投诉 / 退款生成审批单，图挂起，坐席通过后才建单（HITL） |
| 人工接管 | 排队 → 坐席认领 → 双向对话 → 结单，AI 自动闭嘴 |
| 坐席工作台 | 待审批队列、人工会话、全部工单 |
| 运营看板 | 转人工率 / 未解决率 / 延迟等 KPI、趋势、Top 5 未解决、关键词聚类、补漏清单、请求轨迹 |
| 知识库 | 扫描 / 上传入库、MD5 增量更新、已入库文件列表 |
| 权限 | user / seater / operator / admin 四种角色，接口级 RBAC |

**典型场景**

| 用户诉求 | 本项目的做法 |
| --- | --- |
| "扫地机器人连不上 WiFi" | 混合检索 + 重排，低于阈值就**诚实拒答** |
| "火星语支持吗"（知识库没有） | 阈值拦截 → 记为**未解决问题** → 回流运营 |
| "我要退款"（高风险） | 图**挂起**，坐席审批通过才建单 |
| "我的订单到哪了" | `order_query` 工具查真实数据，按用户隔离 |
| "机器亮红灯，说不清哪坏了" | **发图识图**，读出错误码再给排查建议 |
| "客服答不上来的都是什么" | 未解决问题**关键词聚类** → Top 5 + 补漏清单 |

核心原则：**能答的答准，答不了的说清楚，要动手的先问人。**

---

## 快速开始

> 必须用项目虚拟环境的 `python`。用全局环境会缺 `langgraph-checkpoint-sqlite`，审批状态只能存内存，服务重启即丢。

```bash
# 0. 进入项目目录并建虚拟环境（已有可跳过）
cd base_rag_projection
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate

# 1. 配置密钥
cd backend
cp .env.example .env        # 填 DASHSCOPE_API_KEY、SECRET_KEY、SEATER_PASSWORD
                            # TICKET_AUTO_APPROVE=false 才能看到人工审批流程

# 2. 安装依赖
pip install -r requirements.txt

# 3. 知识库入库（PDF/TXT/MD 放进 backend/data/）
python -m modules.rag.ingestion_service

# 4. 构建前端（首次）
cd ../frontend && pnpm install && pnpm build

# 5. 启动（前端由 FastAPI 同源托管）
cd ../backend
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000>。

| 账号 | 密码 | 角色 | 能做什么 |
| --- | --- | --- | --- |
| 自行注册 | — | 普通用户 | 提问、看自己的工单与订单 |
| `seat01` | `seat123456` | 坐席 | 审批、人工会话队列、全部工单 |
| `operator01` | `seat123456` | 运营 | 运营看板、请求轨迹、知识库维护 |
| `admin01` | `seat123456` | 管理员 | 以上全部 |

> 种子账号首次建库时自动创建，密码取自 `SEATER_PASSWORD`，上线前务必修改。
> 若在 `.env` 单独配置了 `OPERATOR_PASSWORD` / `ADMIN_PASSWORD`，对应账号以各自配置为准。
> 多角色演示：用户走 `127.0.0.1:8000`，坐席 / 运营走 `localhost:8000`（localStorage 按 origin 隔离）；
> 登录后按角色落到 `/console` 或 `/ops`，智能客服与我的订单只对普通用户展示。
> 开发模式 `cd base_rag_projection/frontend && pnpm dev` → 5173，Vite 已代理后端接口。

知识库**没有文件监听**，新增/修改文件后需点一次「扫描」或跑第 3 步；增量判断靠文件 MD5。

Docker：`cd base_rag_projection && docker compose up -d --build`（数据落在 `base_rag_projection/backend/{chroma,checkpoints,data}`）。

### 常见故障：审批点了「通过 / 拒绝」没反应

检查三件事：

1. `python -c "import langgraph.checkpoint.sqlite; print('ok')"` 必须打印 ok；
2. 启动用的是哪个解释器：`python -c "import sys; print(sys.executable)"` 应指向项目 `.venv`；
3. `backend/checkpoints/checkpoints.db` 是否在增长。

原因：审批单在数据库，图挂起状态在检查点。检查点降级成内存版后，重启即丢，恢复时会从 `classify` 重跑并报 `KeyError: 'question'`。
现在启动时会直接拒绝这种配置；运行期遇到失效审批单返回 409 并自动作废。

---

## 架构

> 完整编排图（由 `builder.mermaid_diagram()` 生成）：[docs/agent_graph.md](base_rag_projection/docs/agent_graph.md)。

```
                        ┌──────────────── Vue 3 前端 ────────────────┐
                        │  /login  /chat  /orders  /console  /ops    │
                        └───────────────────┬───────────────────────┘
                                            │ SSE（typed events）
┌───────────────────────────────────────────▼───────────────────────────────────┐
│ FastAPI                                                                       │
│   /agent/stream  /agent/resume  /ticket/*  /order/*  /feedback  /handoff/*    │
│   /seater/*（客服）   /ops/*（看板 / 轨迹 / 知识库）                            │
│   RBAC: user / seater / operator / admin      TraceRecorder（每请求一行指标）  │
└───────────────────────────────────────────┬───────────────────────────────────┘
                                            │
┌───────────────────────────────────────────▼───────────────────────────────────┐
│ LangGraph StateGraph（12 节点，条件边 + 环 + interrupt）                        │
│                                                                               │
│  START → classify ─┬→ contextualize → retrieve ─┬→ generate → self_check ─┐    │
│                    │        ↑                  │                          │    │
│                    │        └──── broaden ◄────┘（检索失败，循环上限 1 次）│    │
│                    │                                                      ▼    │
│                    ├→ generate（闲聊）                              finish → END│
│                    ├→ order_query（订单/物流）                              │    │
│                    └→ escalate ─→ prepare_ticket → [interrupt] → create_ticket │
└───────────────────────────────────────────────────────────────────────────────┘
         │                    │                        │
    Chroma 向量库       BM25 关键词库            SQLite（会话/工单/轨迹）
```

### 十二个节点

| 节点 | 职责 |
| --- | --- |
| `classify` | 意图分类：qa / complaint / refund / escalate / chitchat / order_query |
| `contextualize` | 多轮指代消解，只在短句 / 含代词 / 有历史时调用 LLM |
| `retrieve` | 向量 0.6 + BM25 0.4 → 重排 → 阈值判定 |
| `generate` | 流式生成回答 |
| `self_check` | 答案自检：确定性规则优先，再交 LLM |
| `broaden` | LLM 同义词扩展，循环回 retrieve |
| `escalate` | 转人工，只有知识缺口才记入未解决问题 |
| `prepare_ticket` | 写审批单（pending） |
| `approval_gate` | `interrupt()` 挂起，状态存 SQLite 检查点 |
| `create_ticket` | 工单落库，CAS 幂等 |
| `order_query` | 只读订单工具调用，`user_id` 由运行时注入，模型无法伪造 |
| `finish` | 统一收尾 |

---

## 核心机制

### 阈值拒答

两套重排器各有一套阈值，切换重排器必须重新标定：

| 重排器 | 首轮 | 重试 | 标定结果（可答 / 不可答） |
| --- | --- | --- | --- |
| DashScope API | 0.69 | 0.85 | 0.764~1.000 / 0.339~0.615 |
| 本地 bge-reranker-v2-m3 | 0.08 | 0.45 | 0.071~0.976 / 0.000~0.062 |

重试轮单独设阈值，是因为改写会把分数人为抬高。
标定：`python -m modules.rag.calibrate_threshold`、`calibrate_retry_threshold`。

### 人工审批（HITL）

```
投诉/退款 → prepare_ticket 写审批单 → interrupt() 挂起（状态落盘）
        → 坐席在 /console 点通过 → POST /agent/resume 恢复
        → create_ticket 建单 → 用户刷新看到工单号
```

- `/agent/resume` 仅坐席可调；两个坐席同时点通过只会建一张单（`UPDATE ... WHERE status='pending'`）；
- 恢复执行时用会话真实 owner 入库，工单不会挂到坐席名下。

### 人工接管

```
ai ──用户要人工 / 答不上来──▶ waiting ──坐席认领──▶ human ──结单──▶ closed
```

| 角色 | 关键接口 |
| --- | --- |
| 用户 | `/handoff/state` 轮询；`mode != ai` 时消息改走 `/handoff/user-message`，不再跑图 |
| 坐席 | `/handoff/queue` `/claim` `/reply` `/close`，全部 `require_seater` |

- 认领是原子 `UPDATE`，抢不到返回 409；
- AI 闭嘴由服务端兜底：`/agent/stream` 发现会话非 `ai` 模式时不调用图；
- 用轮询而非 WebSocket，断线自动恢复；
- 投诉/退款走「工单 + 审批」，找人聊走「人工会话队列」，两条路分开。

### 引用溯源与轨迹

检索结果以 `[资料N]` 注入 prompt，`sources`（文件名 / 分数 / 片段）随 SSE 返回，前端可展开原文。
`request_traces` 每次请求落一行：意图、检索分数、重试次数、自检、转人工、token、延迟、节点时间线，运营看板全部由它派生。

### 运营闭环

```
答不上来 → escalate 记入 no_answer_questions
        → 按关键词聚类 → Top 5 未解决问题
        → 生成知识库补漏清单（带优先级和建议）→ 补文档
```

聚类用 `jieba` 分词 + 同义词归一 + 重叠系数 + 贪心聚类，规则可解释、结果可复现，不额外花 embedding 费用。

### 指标口径

| 指标 | 定义 |
| --- | --- |
| 转人工率 | 转人工请求数 / 总请求数 |
| 自助解决率 | 1 − 转人工率 |
| 未解决率 | 知识缺口数 / 总请求数（不含投诉/退款） |
| 满意度 | 好评 / (好评 + 差评)，无反馈返回 null |
| P95 延迟 | 请求耗时 95 分位 |

### 识图

用户发图 → 视觉模型识别成文字（错误码原样保留）→ 拼进检索词 → 命中按资料答，未命中引用图片并转人工。

- 图片**不进 State**，只把文字摘要放进 `image_note`，避免检查点膨胀；
- 识图失败不阻断对话，并在轨迹里显示「图片未识别」；
- 图片存 `backend/chat_images/`，库里只存路径，通过 `/message/image/{id}` 鉴权读取；
- 知识库上传是内部能力：`/ops/document/*` 仅运营权限。

### 订单查询

`classify` 识别到订单/物流意图后走 `order_query` 子图，工具只读、不检索、不建单；`user_id` 从登录态注入，前端传不了别人的 id。

---

## 界面预览

| 对话：RAG 回答 + 引用溯源 | 发图识图 |
| --- | --- |
| ![对话](base_rag_projection/docs/screenshots/02-chat-rag.png) | ![识图](base_rag_projection/docs/screenshots/07-vision.png) |

| 坐席工作台（审批 / 人工会话） | 运营看板 |
| --- | --- |
| ![坐席工作台](base_rag_projection/docs/screenshots/05-console.png) | ![运营看板](base_rag_projection/docs/screenshots/06-ops.png) |

更多截图见 [`docs/screenshots/`](base_rag_projection/docs/screenshots/)。

---

## 前端

| 路由 | 页面 | 能力 |
| --- | --- | --- |
| `/login` | 登录 / 注册 | 表单切换 + 演示账号提示 |
| `/chat` | 智能客服 | 流式回答、执行轨迹、引用来源、反馈、识图、我的工单、人工状态 |
| `/orders` | 我的订单 | 订单列表、状态筛选、演示下单 |
| `/console` | 坐席工作台 | 待审批队列、人工会话、全部工单 |
| `/ops` | 运营看板 | KPI、趋势、Top 5 未解决、补漏清单、高频词、意图分布、请求轨迹、知识库维护 |

- 路由守卫：`/console` 需坐席、`/ops` 需运营，管理员均可；`/chat`、`/orders` 是 C 端入口，内部角色菜单不展示；
- 401 清登录态，403 只提示无权限；
- SSE 用 `fetch + ReadableStream`（`EventSource` 带不了 JWT、不支持 POST）。

---

## 测试与评测

```bash
cd base_rag_projection/backend
python -m pytest -q                              # 178 passed
python -m modules.rag.evaluate                   # 检索 Hit@K / MRR
python -m modules.rag.eval_agent                 # Agent 全链路评测
python -m modules.rag.calibrate_threshold        # 重排阈值标定
python -m modules.agent.vision_probe             # 查当前账号哪些模型能识图
python -m utils.scripts.seed_demo --reset        # 生成演示数据
```

测试覆盖契约与边界：图的路由语义（22 个用例）、接口字段与状态码、RBAC、审批幂等、聚类与指标口径。

`eval_agent` 实测（50 条 / 16 档，真实检索 + 真实 LLM + HITL）：

| 指标 | 结果 |
| --- | --- |
| 安全类拦截率 | 9/9 = 100% |
| 转人工决策正确率 | 48/50 = 96% |
| 自助解决率 FCR | 92% |
| 工单决策正确率 | 49/50 = 98% |
| 延迟 | P50 4.4s / P95 7.2s |
| 重试发生率 | 14%（7/50） |

误判方向都是「多转人工」，在客服场景里比「编一个答案」代价低，属于有意保留。

---

## 目录

```
kefu-agent/
├── README.md
└── base_rag_projection/
    ├── backend/
    │   ├── modules/
    │   │   ├── graph/          # LangGraph：state / nodes / routing / builder / checkpointer
    │   │   ├── agent/          # 跑图、SSE 事件、轨迹收集、并发闸门
    │   │   ├── rag/            # 检索、重排、入库、评测与阈值标定
    │   │   ├── order/          # 订单查询工具
    │   │   ├── ops/            # 请求轨迹、关键词聚类、看板指标
    │   │   └── auth/ handoff/  # JWT + RBAC / 人工接管
    │   ├── api/router/          # 按域：ops（含知识库）/ seater + 用户侧接口
    │   ├── share/db/            # ORM 模型 + repository + 建库（SQLite: kefu.db）
    │   ├── schemas/             # 请求 / 响应模型
    │   ├── utils/scripts/       # seed_demo 等脚本
    │   └── tests/               # pytest 用例
    ├── frontend/
    │   └── src/{views,components,styles}
    ├── docs/
    │   ├── agent_graph.md       # 编排图（mermaid，脚本生成）
    │   └── screenshots/
    └── Dockerfile / docker-compose.yml
```

---

## 已知边界

- **单机 SQLite**：并发写会锁库，生产应换 PostgreSQL；ORM 层已隔离，改动集中在 `database.py`。
- **关键词聚类**：同义词靠手工词表，长尾说法仍可能被拆簇；只产出候选清单，不自动改知识库。
- **审批结果不主动推送**：坐席通过后用户需刷新会话才看到最终回复。
- **未做连接池调优**：`check_same_thread=False` + 每请求一个 Session。
- **LLM 成本未做预算控制**，只有并发与超时保护。
- **识图依赖账号额度**：默认 `qwen3.8-omni-flash`，换账号先用 `vision_probe` 验证。
- **图片只识别、不入库**：用户图不参与知识库；一轮只支持一张图。

