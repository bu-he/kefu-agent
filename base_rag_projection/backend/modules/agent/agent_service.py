# agent/agent_service.py —— Agent 服务层
#
# 这个文件现在的职责变得很薄，只做四件事：
#   1. 组装本次请求的 Context（db / user_id / session_id）
#   2. 调 graph.stream(...)，把图产生的事件翻译成前端的 SSE 事件
#   3. 处理 interrupt（审批挂起）的检测与返回
#   4. 处理 resume（人工审批后恢复执行）
#
# 业务逻辑全部搬到 graph/nodes.py 里了。
# 这是这次升级最重要的一个变化：
#   升级前：这个文件里用 create_agent 把「编排」交给了框架黑盒
#   升级后：编排在 graph/builder.py 里显式声明，这里只管「跑图 + 传数据」

import threading
from typing import Iterator

from langchain_core.messages import AIMessageChunk, HumanMessage
from langgraph.types import Command
from sqlalchemy.orm import Session

from config.logger import logger
from config.settings import Settings
from modules.conversation.service import ConversationService
from modules.graph.builder import build_graph
from modules.graph.context import AgentContext
from modules.graph.state import new_state
from modules.ops.trace import TraceRecorder




_settings = Settings()

# 并发闸门：同时在跑的 Agent 请求上限。
# 用 BoundedSemaphore 而不是计数器 + 锁：release 次数多于 acquire 时会直接报错，
# 把"忘了配对"这种 bug 立刻暴露出来，而不是静默地把上限越放越大。
_AGENT_SLOTS = threading.BoundedSemaphore(_settings.max_concurrent_agent)

# 事件类型常量：前端按 type 区分渲染方式
EVENT_TOKEN = "token"                        # 正文增量（逐字流式）
EVENT_STATUS = "status"                      # 阶段提示（正在检索 / 正在生成…）
EVENT_INTENT = "intent"                      # 意图识别结果
EVENT_RETRIEVAL = "retrieval"                # 检索结果
EVENT_SELF_CHECK = "self_check"              # 答案自检结果
EVENT_RETRY = "retry"                        # 触发重写
EVENT_ESCALATE = "escalate"                  # 转人工
EVENT_TICKET_DRAFT = "ticket_draft"          # 工单草稿生成
EVENT_APPROVAL_REQUIRED = "approval_required"  # ★ 需要人工审批（图已挂起）
EVENT_APPROVAL = "approval"                  # 审批结果
EVENT_TICKET_CREATED = "ticket_created"      # 工单创建成功
EVENT_STATS = "stats"                        # 本轮统计
EVENT_DONE = "done"                          # 结束
EVENT_ERROR = "error"                        # 错误


class AgentService:
    """客服 Agent 服务

    注意：这个类不持有任何请求级状态（db / session_id 都不存成属性）。
    每次调用都把上下文当参数传进去，所以它是线程安全、可复用的单例。
    """

    def __init__(self):
        self.conversation_service = ConversationService()
        self.graph = build_graph()

    # ── 内部工具 ────────────────────────────────────────────

    @staticmethod
    def _config(session_id: int) -> dict:
        """图的运行配置

        thread_id 是 checkpointer 用来区分不同会话的键。
        这里直接用 session_id：一个客服会话 ↔ 一条图状态线，
        中断、恢复、多轮记忆全都自动绑到这个会话上。
        """
        return {"configurable": {"thread_id": str(session_id)}}

    @staticmethod
    def _split_chunk(chunk):
        """兼容不同版本的 stream 返回格式

        stream_mode 传单个字符串时返回 (mode, data)；
        传列表时返回 (mode, data, meta)。
        这里统一成 (mode, data)，meta 由调用方按需取。
        """
        if isinstance(chunk, tuple) and len(chunk) >= 2:
            return chunk[0], chunk[1]
        return None, chunk

    @staticmethod
    def _pending_interrupt(snapshot) -> dict | None:
        """检查图是不是挂起在 interrupt 上，返回待审批内容

        ★ 这里踩过一个坑，值得记下来：
          在 LangGraph 1.x 里，「图挂起了」这个信息**不在** state.values 里。
          我一开始写 `state_values.get("__interrupt__")`，结果永远取不到 None，
          于是图明明挂起了，接口却当成正常结束返回 —— 静默失效，最难查的那种 bug。

          正确的取法有两个，都要试：
            1. snapshot.interrupts —— 状态快照的属性（get_state 返回的对象）
            2. update 流里顶层名为 "__interrupt__" 的那一项
          这里两种都做兼容，哪个有就用哪个。
        """
        if snapshot is None:
            return None

        # 途径 1：状态快照的 interrupts 属性
        raw = getattr(snapshot, "interrupts", None)
        if raw:
            first = raw[0]
            value = getattr(first, "value", None)
            if value is not None:
                return value

        # 途径 2：values 里可能带 __interrupt__（部分版本/部分调用方式）
        values = getattr(snapshot, "values", None) or {}
        raw = values.get("__interrupt__")
        if raw:
            first = raw[0] if isinstance(raw, (list, tuple)) else raw
            return getattr(first, "value", None) or (first if isinstance(first, dict) else None)

        return None

    @staticmethod
    def _extract_interrupt_from_update(payload) -> dict | None:
        """从 updates 流的一帧里提取 interrupt 内容

        custom + updates 双流模式下，图挂起时会出现一个顶层名为 __interrupt__ 的更新项。
        它的值是一个 Interrupt 对象元组，真正的 payload 在 .value 里。
        """
        if not isinstance(payload, dict):
            return None
        raw = payload.get("__interrupt__")
        if not raw:
            return None
        first = raw[0] if isinstance(raw, (list, tuple)) else raw
        return getattr(first, "value", None) or (first if isinstance(first, dict) else None)

    @staticmethod
    def _iter_answer_tokens(chunk) -> Iterator[dict]:
        """把 messages 流里「生成节点」的 token 转成事件

        ★ 两个坑，都踩过了：

        坑 1：stream_mode 传列表时，返回的是 2 元组 (mode, payload)，
              payload 内部才是 (message, metadata)。
              不是 3 元组 (mode, data, meta) —— 按 3 元组写会一直取不到数据。

        坑 2：messages 流里装着**所有** LLM 调用的输出，不只是正文。
              意图分类节点也在调 LLM，它逐字吐出来的 "chitchat"
              会被用户看到（等于把内部实现抖出去了）。
              所以必须用 metadata 里的 langgraph_node 过滤，只要 generate 节点。

        坑 3：同一个回答会来**两遍**。
              generate 节点内部用 _llm.stream() 逐 token 产出（这才是正文流），
              但它同时又 return 了一条完整 AIMessage 写回 state ——
              LangGraph 会把写回的那条也作为 messages 事件推出来。
              实测：84 个 AIMessageChunk（合计 484 字）+ 1 个完整 AIMessage（484 字），
              前端照单全收就变成"回答显示两遍"。
              修法：**只认 AIMessageChunk**（真正的增量），完整 AIMessage 丢掉。
              副作用可接受：如果 LLM 调用失败、一个 chunk 都没有，
              前端还有 done.answer 兜底渲染。
        """
        if not (isinstance(chunk, tuple) and len(chunk) >= 2):
            return
        mode, payload = chunk[0], chunk[1]
        if mode != "messages":
            return
        if not (isinstance(payload, tuple) and len(payload) == 2):
            return

        message, meta = payload
        if not isinstance(meta, dict) or meta.get("langgraph_node") != "generate":
            return
        # ★ 只认增量 chunk。完整 AIMessage 是"节点把回答写回 state"产生的回声，
        #   收下就会让前端把同一段回答显示两遍（见上面坑 3）。
        if not isinstance(message, AIMessageChunk):
            return

        text = message.content or ""
        if text:
            yield {"event": EVENT_TOKEN, "content": text}

    def _persist_user_message(self, db: Session, session_id: int, user_id: int,
                              query: str, image_path: str | None = None) -> None:
        """把用户提问写入 messages 表

        失败只记日志，不能影响对话 —— 记录是辅助功能，
        不该因为它出问题就让用户问不了话。

        image_path：这一轮附带的图片（相对 chat_image_dir）。
        有了它，用户重新进会话时历史里才能看到当初发的图。
        """
        try:
            self.conversation_service.add_message(
                db, user_id=user_id, session_id=session_id,
                role="user", content=query, image_path=image_path,
            )
        except Exception as e:
            logger.warning(f"用户提问入库失败（不影响对话）：{e}")
            try:
                db.rollback()
            except Exception:
                pass

    # ── 挂起状态查询（审批前的前置校验）────────────────────

    def has_pending_interrupt(self, session_id: int) -> bool:
        """该会话当前是否真的"挂起等审批"？

        为什么必须查：
          审批单存在 ≠ 图还挂着。检查点丢失（服务重启、换了解释器、内存版检查点）后，
          审批单仍在数据库里，但 Command(resume=...) 会落在一个**空 thread** 上 ——
          LangGraph 会把它当成"新一轮对话的输入"从 START 开始跑，
          classify 读不到 question，直接 KeyError，前端表现为"点了没反应"。

          所以 resume 之前必须先确认：这里有挂起状态，否则给用户一句能看懂的话。
        """
        try:
            snapshot = self.graph.get_state(self._config(session_id))
        except Exception as e:
            logger.warning(f"读取会话 {session_id} 的图状态失败：{e}")
            return False
        return self._pending_interrupt(snapshot) is not None

    # ── 非流式调用 ──────────────────────────────────────────

    def run(self, db: Session, query: str, session_id: int, user_id: int,
            image: str | None = None) -> dict:
        """一次性拿完整回答（不带中间事件）

        返回 dict 而不是字符串：因为调用方还需要知道
        有没有转人工、有没有建工单，这些信息对前端很有用。

        注意：invoke 模式不产生 custom 事件流，所以轨迹只能记最小集
        （意图/检索/自检这些在 trace 里会是空的）。要完整的运营指标，
        走 /agent/stream —— 那才是主路径。
        """
        # 非流式接口也支持带图：识图同样是"进图之前"完成，只把文字带进 state
        image_note = ""
        if image:
            from modules.agent.vision import describe_image

            vision = describe_image(image)
            if vision.ok:
                image_note = vision.description

        # if not (query or "").strip():
        #     query = "请根据我上传的图片判断设备状态，并告诉我该怎么处理。"

        state = new_state(
            question=query,
            messages=[HumanMessage(content=query)],
            image_note=image_note,
        )
        recorder = TraceRecorder(session_id=session_id, user_id=user_id, question=query)
        self._persist_user_message(db, session_id, user_id, query)
        try:
            result = self.graph.invoke(
                state,
                config=self._config(session_id),
                context=AgentContext(db=db, user_id=user_id, session_id=session_id),
            )
        except Exception as e:
            recorder.mark_error(f"{type(e).__name__}: {e}")
            recorder.save(db)
            raise

        answer = result.get("answer", "")
        recorder.intent = result.get("intent") or ""
        recorder.retrieval_count = len(result.get("documents") or [])
        recorder.retry_count = int(result.get("retry_count") or 0)
        recorder.escalated = bool(result.get("need_escalate"))
        recorder.ticket_id = result.get("ticket_id")
        recorder.save(db, answer)

        return {
            "answer": answer,
            "ticket_id": result.get("ticket_id"),
            "escalated": bool(result.get("need_escalate")),
            "trace_id": recorder.trace_id,
        }

    # ── 流式调用（主入口）────────────────────────────────────

    def stream(self, db: Session, query: str, session_id: int, user_id: int,
               image: str | None = None) -> Iterator[dict]:
        """执行图并把事件流式吐出来

        为什么同时开三个 stream_mode：
          - "custom"  ：节点里 _emit() 推的阶段事件（意图、检索、自检、token 用量…）
          - "messages"：LLM 逐 token 的正文增量
          - "updates" ：用来捕获图挂起时的 __interrupt__ 帧

        image：用户上传的图片（data URL）。**在图之外**先识别成文字，
        再把文字放进 state —— 图片本身绝不进 state（会撑爆检查点库）。
        """
        # ── 多模态：先识图，再进图 ──────────────────────────
        

        image_note = ""
        image_failed = False
        if image:
            from modules.agent.vision import describe_image

            vision = describe_image(image)
            # 先把识别结果推给前端：用户能立刻看到"系统看到了什么"，
            # 也方便排查"为什么答非所问"（可能识别就错了）
            yield vision.as_event()
            if vision.ok:
                image_note = vision.description
            else:
                # ★ 必须把"失败"这个事实传进图，不能只是静默丢掉。
                #   否则会出现这种隐蔽的错误回答：用户换了一张新图（另一个故障），
                #   识别失败 → 生成节点却从会话历史里把上一轮的内容抄了出来，
                #   看起来"系统看懂了图"，其实是复述上文。见 image_failed 的用法。
                image_failed = True
                logger.warning(f"图片识别失败，本轮只能按文字回答：{vision.error}")

        # 用户只发了图、没写字：图上没有文字问题。
        # ★ 这里要区分两个东西：
        #   raw_query —— 用户原话（可能为空），只用于**入库和展示**，绝不加料；
        #   query     —— 送进图的"有效问题"，为空时给一句默认，否则意图分类、
        #                改写、生成都拿不到输入（分类甚至可能误判成闲聊）。
        #   之前是直接把默认问句写进 query 再入库，历史里就凭空多出一句
        #   用户根本没说过的话。
        raw_query = (query or "").strip()
        if not raw_query:
            query = "请根据我上传的图片判断设备状态，并告诉我该怎么处理。"

        state = new_state(
            question=query,
            messages=[HumanMessage(content=query)],
            image_note=image_note,
            image_failed=image_failed,
        )
        interrupt_payload = None
        sources: list = []

        # 轨迹收集器：把这一轮的决策、耗时、token 汇总成一行落库，
        # 运营看板的所有指标都从它派生（为什么不在节点里写库：节点不该关心存储）
        recorder = TraceRecorder(session_id=session_id, user_id=user_id, question=query)

        # ★ 先把用户提问入库，再执行图。
        #
        #   为什么不放在 finish 节点里写：因为 finish **不一定被执行**。
        #   图在 approval_gate 挂起等人审批时，流程停在半路，
        #   用户的问题就永远不会被保存 —— 历史记录里这一轮凭空消失。
        #   放在这里，无论后面是正常结束、转人工还是挂起等待，提问都不会丢。
        #
        #   代价：如果图执行时抛异常（LLM 全挂），也会留下一条没有回复的提问。
        #   这是有意选择的偏向 —— 用户问过什么，比"记录是否完美对称"更重要。
        #
        # 图片先落盘再入库：这样用户重新进会话，历史里还能看到当初发的图，
        # 而不是只剩一句"（含图片）"。存图失败不影响对话（image_path 为 None）。
        image_path = None
        if image:
            from modules.agent.chat_images import save_chat_image

            image_path = save_chat_image(session_id, image)

        # 图片存成功 → content 就是用户原话（前端会把图显示出来）；
        # 存失败 → 加"（含图片）"标记，至少让人知道这一轮用户发过图。
        # ★ 用 raw_query 而不是 query：query 可能已经被补成默认问句，
        #   把它写进历史等于"伪造用户发言"。
        # ★ 纯图片且没写字时 content 会是空串，而 add_message 拒绝空内容，
        #   结果这条消息根本入不了库。用"（含图片）"占位（前端渲染时会剥掉）。
        if image_path:
            content = raw_query or "（含图片）"
        elif image:
            content = "（含图片）" + raw_query
        else:
            content = raw_query
        self._persist_user_message(
            db, session_id, user_id, content, image_path=image_path,
        )

        # ── 并发闸门 ────────────────────────────────────────
        # 不做排队等待，直接快速失败：客服场景里"稍后重试"比"等 30 秒然后超时"体验好，
        # 也避免几十个请求一起挂在 LLM 上把内存和连接池拖垮（雪崩）。
        if not _AGENT_SLOTS.acquire(blocking=False):
            logger.warning("Agent 并发已满，拒绝新请求")
            recorder.mark_error("concurrency_limit")
            recorder.save(db)
            yield {"event": EVENT_ERROR, "message": "当前咨询人数较多，请稍后再试"}
            return

        try:
            for chunk in self.graph.stream(
                state,
                config=self._config(session_id),
                context=AgentContext(db=db, user_id=user_id, session_id=session_id),
                stream_mode=["custom", "messages", "updates"],
            ):
                mode, data = self._split_chunk(chunk)

                if mode == "custom" and isinstance(data, dict):
                    recorder.feed(data)          # 埋点：只观察，不改数据
                    if data.get("event") == "retrieval":
                        sources = data.get("sources") or sources
                    # 节点推的阶段事件直接透传
                    yield data
                    continue

                if mode == "updates":
                    # 图挂起时，这一帧里会出现顶层 __interrupt__ 项
                    found = self._extract_interrupt_from_update(data)
                    if found:
                        interrupt_payload = found
                    continue

                # 生成节点的 token → 正文增量
                yield from self._iter_answer_tokens(chunk)

        except Exception as e:
            logger.exception(f"Agent 图执行异常：{type(e).__name__}: {e}")
            recorder.mark_error(f"{type(e).__name__}: {e}")
            recorder.save(db)
            yield {"event": EVENT_ERROR, "message": "服务器内部错误，请稍后重试"}
            return
        finally:
            # 无论正常结束、抛异常还是客户端断开（GeneratorExit），都必须归还名额
            _AGENT_SLOTS.release()

        # 图跑完（或被 interrupt 挂起）后，从状态里取最终结果
        snapshot = self.graph.get_state(self._config(session_id))
        # 两条路都查一遍：updates 流里拿到的，或状态快照上的
        interrupt_payload = interrupt_payload or self._pending_interrupt(snapshot)
        state_values = getattr(snapshot, "values", None) or {}

        if interrupt_payload:
            # ★ 走到这里说明图挂起了，等人工审批。
            #   注意：这不是错误，也不是超时，是设计好的「等人类做决定」。
            logger.info(f"图已挂起，等待人工审批：{interrupt_payload}")
            recorder.interrupted = True
            recorder.escalated = True
            recorder.save(db, state_values.get("answer", ""))
            yield {"event": EVENT_APPROVAL_REQUIRED, "payload": interrupt_payload}
            yield {"event": EVENT_DONE, "answer": state_values.get("answer", ""),
                   "interrupted": True, "sources": sources}
            return

        # 兜底：图里没上报 escalate 但状态里标记了要转人工
        recorder.escalated = recorder.escalated or bool(state_values.get("need_escalate"))
        answer = state_values.get("answer", "")
        recorder.save(db, answer)

        yield {
            "event": EVENT_DONE,
            "answer": answer,
            "ticket_id": state_values.get("ticket_id"),
            "escalated": state_values.get("need_escalate", False),
            # 引用溯源：前端据此显示"参考来源"；即便错过 retrieval 事件也能拿到
            "sources": sources,
            "trace_id": recorder.trace_id,
        }

    # ── 人工审批后恢复执行 ───────────────────────────────────

    def resume(self, db: Session, session_id: int, user_id: int,
               approved: bool, comment: str = "") -> Iterator[dict]:
        """人工审批完成 → 让挂起的图从断点继续往下走

        关键点：这里传的是 Command(resume=...) 而不是新的初始 state。
        LangGraph 会从 checkpointer 里把挂起时的状态读回来，
        approval_gate 节点的 interrupt() 那一行会拿到 resume 的值继续执行。

        skip_db_write=True：这一轮的问答在第一次请求时已经入库了，
        恢复执行不能再写一次，否则历史记录里会出现重复消息。
        """
        logger.info(f"恢复会话 {session_id} 的图执行，审批结果：{'通过' if approved else '拒绝'}")

        config = self._config(session_id)

        try:
            for chunk in self.graph.stream(
                Command(resume={"approved": approved, "comment": comment}),
                config=config,
                context=AgentContext(db=db, user_id=user_id,
                                     session_id=session_id, persist_messages=True),
                stream_mode=["custom", "messages", "updates"],
            ):
                mode, data = self._split_chunk(chunk)

                if mode == "custom" and isinstance(data, dict):
                    yield data
                    continue

                if mode == "updates":
                    continue

                yield from self._iter_answer_tokens(chunk)

        except Exception as e:
            logger.exception(f"恢复图执行失败：{type(e).__name__}: {e}")
            yield {"event": EVENT_ERROR, "message": "恢复执行失败，请稍后重试"}
            return

        snapshot = self.graph.get_state(config)
        state_values = getattr(snapshot, "values", None) or {}
        yield {
            "event": EVENT_DONE,
            "answer": state_values.get("answer", ""),
            "ticket_id": state_values.get("ticket_id"),
            "escalated": state_values.get("need_escalate", False),
        }


# ══════════════════════════════════════════════════════════
# 单例（与项目里 rag/retriever.py 保持同样的写法）
# ══════════════════════════════════════════════════════════

_agent_service = None
_lock = threading.Lock()


def get_agent_service() -> AgentService:
    global _agent_service
    if _agent_service is None:
        with _lock:
            if _agent_service is None:
                _agent_service = AgentService()
    return _agent_service


if __name__ == "__main__":
    # 手动冒烟测试：python -m agent.agent_service
    from share.db.database import SessionLocal
    from share.db.init_db import init_db

    init_db()
    session = SessionLocal()
    service = get_agent_service()

    question = "扫地机器人连不上WiFi怎么办"
    print(f"\n提问：{question}\n" + "-" * 50)
    for event in service.stream(session, query=question, session_id=1, user_id=1):
        print(event)
