# graph/nodes.py —— 图里的每个「工位」
#
# 节点的三条规则（记住就不会写错）：
#   1. 参数里的 state 是当前整张共享状态表，能读任意字段。
#   2. 返回值是 dict，只写「我要改的那几格」。
#   3. 没返回的字段，框架自动保留原值。
#
# 节点分两类：
#   - 纯节点：只读 state，不需要外部资源 → def xxx(state)
#   - 需要查数据库：额外声明 runtime: Runtime[AgentContext] → 框架自动注入
#
# 注意：节点不是工具，不再由模型决定调不调、传什么参数。
#       走哪条路由 routing.py 里的条件边决定，写死、可控、可测。

import json
import re
import time
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from config.logger import logger
from config.settings import Settings
from factory.model_factory import get_model
from modules.graph.context import AgentContext
from modules.graph.state import AgentState
from utils.prompt_loader import load_prompt

settings = Settings()

# 各节点共用一个 LLM 实例。（意图分类其实可以用更便宜的小模型，见报告里的优化方向）
_llm = get_model()


# ══════════════════════════════════════════════════════════
# 事件发射：把 Agent 的「中间步骤」推给前端
# ══════════════════════════════════════════════════════════
#
# 为什么需要它：
#   以前用 create_agent，中间过程是黑盒，前端只能看到最后一段文字。
#   现在流程是显式的，就可以把「正在检索」「自检未通过，正在重写」
#   这些状态实时推给用户 —— 这是「可观测」的第一步，
#   也是客服系统里让用户愿意等待的关键（用户知道系统在干活）。

def _emit(event: str, **data) -> None:
    """发送一个自定义流事件

    只在 stream 模式下有效；invoke（非流式）调用时没有 writer，
    会抛异常，所以这里必须吞掉 —— 不能让「记录日志失败」影响主流程。
    """
    try:
        from langgraph.config import get_stream_writer
        get_stream_writer()({"event": event, **data})
    except Exception:
        pass   # 非流式调用 / 框架版本差异，静默忽略

# 系统内部标记，不允许出现在给用户看的文本里
_INTERNAL_MARKS = ("[[RETRIEVAL_EMPTY]]", "[[NO_DOCUMENT]]", "[[ESCALATED]]")

# 意图 → 工单分类的映射
_TICKET_CATEGORY = {
    "complaint": "投诉",
    "refund": "退款",
    "escalate": "咨询",
}


# ══════════════════════════════════════════════════════════
# 小工具函数
# ══════════════════════════════════════════════════════════

def _clean_text(text: str) -> str:
    """去掉模型可能复述出来的内部标记和参考资料前缀"""
    if not text:
        return ""
    for mark in _INTERNAL_MARKS:
        text = text.replace(mark, "")
    return text.strip()


def _build_context(documents: list) -> str:
    """把检索结果拼成给模型看的参考资料文本"""
    if not documents:
        return "（无参考资料）"
    parts = []
    for i, doc in enumerate(documents, start=1):
        source = doc.get("source") or "未知来源"
        parts.append(f"[资料{i}] 出处：{source}\n{doc.get('content', '')}")
    return "\n\n".join(parts)


def _usage_pair(obj: Any) -> tuple[int, int]:
    """从 LLM 响应/流式分片里取 (输入 tokens, 输出 tokens)

    取不到返回 (0, 0)：埋点缺失不该影响主流程。
    流式响应里 usage 通常只在最后一个分片出现，所以调用方要"取到就覆盖"。
    """
    try:
        usage = getattr(obj, "usage_metadata", None) or {}
        if usage:
            return int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
    except Exception:
        pass
    return 0, 0


def _emit_usage(node: str, tokens_in: int, tokens_out: int) -> None:
    """上报一次 LLM 调用的 token 用量

    为什么要有这个事件：成本是运营看板的必看指标，而 token 用量只有节点自己知道。
    节点算完直接推给服务层，由 TraceRecorder 累计落库 —— 节点不碰数据库。
    """
    if tokens_in or tokens_out:
        _emit("llm_usage", node=node, tokens_in=tokens_in, tokens_out=tokens_out)


def _brief(text: str, limit: int = 80) -> str:
    """把一段长描述压成一句人话（用于回给用户的正文）

    视觉模型的输出是给"机器"看的：带序号、带"这是一张……的截图"这种铺垫。
    直接贴给用户很啰嗦，所以：
      · 先去掉序号标记和开头的套话
      · 再按句号截到 limit 字以内，尽量整句
    """
    if not text:
        return ""
    cleaned = text.replace("\n", " ").strip()
    for prefix in ("这是一张", "这张图片是", "图片显示", "截图显示"):
        if cleaned.startswith(prefix):
            # 不做激进删除，只把开头的"这是一张……"略过，保留后面的实质内容
            break
    # 去掉 "1) 2) 3)" 这类序号
    import re
    cleaned = re.sub(r"\b[1-9]\)\s*", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    if len(cleaned) <= limit:
        return cleaned
    # 按标点找最近的句末，避免把一句话截断
    cut = cleaned[:limit]
    for sep in ("。", "；", "！", "？"):
        idx = cut.rfind(sep)
        if idx >= limit * 0.4:
            return cut[: idx + 1]
    return cut + "…"


def _parse_json_loose(text: str) -> dict:
    """宽松地解析模型返回的 JSON

    模型经常在 JSON 外面套 markdown 代码块，或者加一句解释。
    这里做两层容错：先直接解析，失败就截取第一个 { 到最后一个 } 再解析。
    还失败就返回空 dict，由调用方走兜底逻辑。
    """
    if not text:
        return {}
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(cleaned[start:end + 1])
        except Exception:
            pass
    logger.warning(f"自检结果无法解析为 JSON，按合格处理。原文：{text[:120]}")
    return {}


def _history(messages: list, limit: int) -> list:
    """取最近若干条历史消息（只保留 user/assistant 的自然语言，跳过工具消息）"""
    history = []
    for msg in messages:
        if isinstance(msg, (HumanMessage, AIMessage)) and not isinstance(msg, ToolMessage):
            if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
                continue   # 只带工具调用的 AI 消息对用户没意义，跳过
            if msg.content:
                history.append(msg)
    return history[-limit:]


# ══════════════════════════════════════════════════════════
# 节点 1：意图分类
# ══════════════════════════════════════════════════════════

def classify_intent(state: AgentState) -> dict:
    """判断用户这句话属于哪一类，决定后面走哪条路

    为什么单独做成一个节点，而不是让模型自己决定：
      路由决策被显式化以后，可以单独评测（意图分类准确率）、
      可以单独统计（各意图占比）、可以单独换模型（小模型省钱）。
    """
    question = state["question"]
    prompt = load_prompt("intent_classify_prompt_path").format(question=question)

    try:
        response = _llm.invoke(prompt)
    except Exception as e:
        # LLM 挂了不能让整个对话崩：降级为知识问答路径，后面检索兜底
        logger.exception(f"意图分类调用失败，降级为 qa：{e}")
        return {"intent": "qa"}

    raw = (response.content or "").strip().lower()
    # 模型可能返回多余字符，做一次包含匹配（注意顺序：先匹配更具体的）
    intent = "qa"
    for candidate in ("refund", "complaint", "escalate", "order_query", "chitchat"):
        if candidate in raw:
            intent = candidate
            break

    _emit_usage("classify", *_usage_pair(response))
    logger.info(f"[classify] 问题「{question}」→ 意图 {intent}（模型原始输出：{raw[:30]}）")
    _emit("intent", intent=intent)
    return {"intent": intent}


# ══════════════════════════════════════════════════════════
# 节点 1.5：多轮指代消解（把"它/这个/那款"补成完整问题）
# ══════════════════════════════════════════════════════════

# 出现这些词，说明这句话在"接上文"，单独拿去检索多半搜不到东西
_ANAPHORA_WORDS = (
    "它", "他", "她", "这个", "那个", "这款", "那款", "这台", "那台",
    "上面", "刚才", "前面", "还有呢", "然后呢", "那要是", "那如果",
    "多久", "多少钱", "怎么办",   # 极短追问常见形态
)


def _looks_anaphoric(question: str) -> bool:
    """判断这句话是不是依赖上文

    为什么要先判断再调模型：
      指代消解要额外一次 LLM 调用。绝大多数首轮提问是完整的
      （"扫地机器人连不上WiFi怎么办"），对它做消解纯属浪费。
      只有"短句 / 含代词"才值得花这次调用。
    """
    q = (question or "").strip()
    if not q:
        return False
    if len(q) <= 8:
        return True
    return any(w in q for w in _ANAPHORA_WORDS)


def contextualize(state: AgentState) -> dict:
    """把依赖上文的问题补全，写进 query 供后续检索使用

    关键设计：**只改检索用的 query，不改 question**
      · query       → 参与检索/改写，需要完整语义
      · question    → 用于生成回答和写库，保持用户原话
      如果两个都改，回答会变成"复述一个用户没说过的问题"，很怪。

    没有上文、或不依赖上文时直接返回空 dict（不改任何字段），
    这样既省一次调用，也不影响首轮问答。
    """
    question = state["question"]
    history = _history(state["messages"], settings.history_limit)

    if not history or not _looks_anaphoric(question):
        return {}

    recent = "\n".join(
        f"{'用户' if isinstance(m, HumanMessage) else '客服'}：{(m.content or '')[:200]}"
        for m in history[-4:]
    )
    prompt = load_prompt("context_resolve_prompt_path").format(
        history=recent, question=question
    )

    try:
        response = _llm.invoke(prompt)
        _emit_usage("contextualize", *_usage_pair(response))
        standalone = _clean_text(response.content or "").replace("\n", " ").strip()
    except Exception as e:
        # 消解失败不影响主流程：退回原问题，检索照常进行
        logger.warning(f"[contextualize] 指代消解失败，使用原问题：{e}")
        return {}

    if not standalone or standalone == question:
        return {}

    logger.info(f"[contextualize] 「{question}」→ 补全为「{standalone}」")
    _emit("context_resolved", question=question, rewritten=standalone)
    return {"query": standalone}


# ══════════════════════════════════════════════════════════
# 节点 2：知识检索
# ══════════════════════════════════════════════════════════

def retrieve(state: AgentState) -> dict:
    """拿 query（重试时用改写后的 query_hint）去查知识库

    这个节点不负责重试，只负责「如实报告检索结果」。
    要不要重试是条件边的事 —— 这是职责分离，也是图比一条直线强的地方。
    """
    from modules.rag.retriever import get_retriever_service

    query = state.get("query_hint") or state["query"]

    # 用户发了图：把识别结果拼进检索词。
    #
    # ★ 曾经这里只拼前 60 字，结果踩了个很隐蔽的坑：
    #   视觉模型的描述是「铺垫在前、结论在后」——
    #     "这是一张系统界面截图。画面左侧有红色圆形图案，右侧显示 ERROR E3 和 WHEEL STUCK。……轮子卡住"
    #   前 60 字刚好把「轮子卡住」截掉了，而知识库里真正能匹配的正是
    #   「驱动轮/万向轮缠绕毛发 → 清理轮组」（故障排除.txt 第 6 条）。
    #   于是检索分只有 0.51（阈值 0.69）→ 明明有标准答案却转人工。
    #   实测：改成拼完整描述后，同一张图命中 0.72+，能直接用知识库里的步骤回答。
    #
    #   长度上界保留 200 字，只是防止极端长的描述把查询撑爆。
    image_note = (state.get("image_note") or "").strip()
    if image_note:
        query = f"{query} {image_note[:200]}".strip()
    retriever = get_retriever_service()

    # 先区分「知识库是空的」和「检索不到」——这两种情况给用户的话术完全不同
    if retriever.compression_retriever is None:
        logger.info("[retrieve] 知识库为空，用户还没上传任何文档")
        return {
            "documents": [],
            "knowledge_base": True,
            "retrieval_empty": True,
            "retrieval_note": "no_document",
        }

    # 重试轮要用更严的阈值：因为改写查询补充了领域词，会把分数人为抬高
    # ★ 用 settings.threshold() 统一取，它会按 reranker_type 自动选 api / local 那一套。
    #   如果这里直接写 settings.relevance_threshold，切到本地重排后仍在用 api 的尺度，
    #   阈值会静默失效（全拒或全放），而且不会有任何报错。
    is_retry = state.get("retry_count", 0) > 0
    threshold = settings.threshold(retry=is_retry)

    documents, top = retriever.retrieve_with_score(query, threshold=threshold)

    if not documents:
        top_text = f"{top:.3f}" if isinstance(top, (int, float)) else "无分数"
        logger.info(f"[retrieve] 未检索到足够相关的资料。查询：{query}，最高分 {top_text}，阈值 {threshold:.2f}")
        _emit("retrieval", count=0, top_score=top, query=query, threshold=threshold)
        return {
            "documents": [],
            "retrieval_empty": True,
            "retrieval_note": "empty",     # 相关度不够 或 确实没有
        }

    items = [
        {
            "content": doc.page_content,
            "source": doc.metadata.get("file_name", "未知来源"),
            "score": doc.metadata.get("relevance_score"),
        }
        for doc in documents
    ]
    logger.info(f"[retrieve] 命中 {len(items)} 条，最高相关度 {top}，阈值 {threshold:.2f}，查询：{query}")

    # 引用溯源：把"这段回答依据了哪几份资料"推给前端
    # 客服场景里这不是装饰 —— 用户问"你依据哪条政策"，客服答不出来就不可信。
    sources = [
        {
            "index": i,
            "source": it["source"],
            "score": round(it["score"], 4) if isinstance(it["score"], (int, float)) else None,
            "snippet": (it["content"] or "")[:120],
        }
        for i, it in enumerate(items, start=1)
    ]

    _emit("retrieval", count=len(items), top_score=top, query=query,
          threshold=threshold, is_retry=is_retry, sources=sources)
    return {
        "documents": items,
        "retrieval_empty": False,
        "retrieval_note": "",
    }


# ══════════════════════════════════════════════════════════
# 节点 3：生成回答
# ══════════════════════════════════════════════════════════

def generate_answer(state: AgentState) -> dict:
    """基于检索资料生成回答（真流式：用 llm.stream 逐 token 产出）

    为什么要用 stream 而不是 invoke：
      图会把 LLM 的每个 chunk 通过 stream_mode="messages" 抛出去，
      这样用户是「边生成边看到字」，而不是等十几秒一次性蹦出一整段。
      对客服场景来说，首字延迟（TTFT）直接影响用户是否愿意等。

    重写时会带上上一轮自检给出的 suggestion，
    所以「重试」是有信息增量的，不是把同一个问题再问一遍。
    """
    question = state["question"]
    context = _build_context(state["documents"])


    # ★ 源头防线：产品咨询类问题一旦没有参考资料，就不要调 LLM。
    #   为什么：模型面对"没有资料 + 有个问题"时，几乎必然会用参数量里的通用知识补全，
    #   最后输出一段听起来很合理、但跟本产品毫无关系的内容。
    #   这种编造靠自检去拦是「事后补救」，不如从源头不给它编的机会 ——
    #   顺带还省掉一次 LLM 调用的钱和延迟。
    # ★ 注意 image_note 这个例外：
    #   用户发了图时，"没有检索资料"不等于"没有依据" —— 图片识别结果本身就是依据。
    #   如果这时还按"无资料就不许调 LLM"，用户会看到
    #   "抱歉，我在产品资料里没有查到" 而屏幕上明明写着 ERROR E3，体验很荒谬。
    # ★ 图片识别失败且没有检索资料：直接请用户重传/用文字描述。
    #   这比让 LLM 对着"什么情况"硬答要诚实得多，也省一次调用。


        
        

    if state.get("image_failed") and not state.get("documents") :
        answer = (
            "抱歉，这次的图片没能识别成功。\n"
            "您可以重新上传一张更清晰的图片，或者用文字描述一下现象"
            "（比如屏幕上显示什么、哪个指示灯在闪、有没有异响或异味），"
            "我再帮您判断。"
        )
        logger.info("[generate] 图片识别失败且无检索资料 → 请用户重传，不调用 LLM")
        return {"answer": answer, "messages": [AIMessage(content=answer)]}

    if (state.get("intent") == "qa"
            and not state.get("documents")
            and not state.get("image_note")):
        answer = "抱歉，我在产品资料里没有查到相关内容。"
        logger.info("[generate] 产品咨询但无参考资料 → 不调用 LLM，直接如实告知")
        return {"answer": answer, "messages": [AIMessage(content=answer)]}

    prompt = load_prompt("answer_generate_prompt_path").format(
        context=context, question=question
    )

    # 图片识别结果作为额外依据注入（放在"改进建议"之前，让建议始终是最后一段）
    if state.get("image_failed"):
        # ★ 识别失败时必须显式告诉模型"这张图没读到"，而不是让它自己发挥。
        #   真实事故：用户换了一张新图问"什么情况"，识图因模型名配错而失败，
        #   生成节点却从会话历史里把上一轮的 ERROR E3 抄了出来，
        #   看上去"系统看懂了新图"，实际上完全没看。
        #   这种"看起来对"的错误比直接报错危险得多。
        prompt += (
            "\n\n## 注意：本轮图片识别失败\n"
            "用户上传了一张图片，但系统**没有**读出其中的任何内容。\n"
            "请严格遵守：\n"
            "1) 不要猜测或编造图片里有什么；\n"
            "2) 不要声称你看到了图片里的内容或文字；\n"
            "3) 如果回答需要图片信息，请明确请用户重新上传，或用文字描述现象"
            "（屏幕上显示什么、哪个灯在闪、有没有异味/异响）。\n"
            "对话历史里可能有更早的图片描述，但那**不是**本轮这张图，不要当成同一张。"
        )
    elif state.get("image_note"):
        prompt += (
            "\n\n## 用户上传的图片（视觉模型识别结果）\n"
            f"{state['image_note']}\n"
            "请把这段内容当作事实依据，与上面的资料一起回答。"
            "如果图片显示的是故障现象或错误码，优先给出针对该现象的排查步骤；"
            "资料里没有覆盖到时，可以给出通用排查建议，"
            "但必须明确写出「以下为通用建议，具体以说明书或人工客服确认为准」，"
            "并且不得编造型号、价格、保修期、零件编号这类具体参数。"
        )
        if not state.get("documents"):
            # 没有资料时特别说明：否则模型容易把"无参考资料"理解成"什么都不该说"，
            # 只回一句"没查到"，白白浪费已经识别出来的图片信息。
            prompt += (
                "\n\n注意：本轮**没有检索到产品资料**，但图片识别结果是可用的依据。"
                "请基于图片内容给出你的判断和通用排查建议（并标注这是通用建议），"
                "不要只回复「没查到相关资料」。"
            )

    # 自检给过改进建议 → 附在最后，引导这次重写
    if state.get("suggestion"):
        prompt += f"\n\n## 上一版回答的问题与改进要求\n{state['suggestion']}"

    # 带最近几轮历史，让回答能接上下文（比如"那它的滤网呢"）
    history = _history(state["messages"], settings.history_limit)
    max_retry = max(settings.max_retry, 1)
    attempt = state.get("retry_count", 0) + 1

    pieces: list[str] = []
    usage_in = usage_out = 0
    try:
        start = time.perf_counter()
        for chunk in _llm.stream(history + [HumanMessage(content=prompt)]):
            piece = getattr(chunk, "content", "") or ""
            if piece:
                pieces.append(piece)
            # 流式响应里 usage 只在最后一个分片出现，取到就覆盖
            ti, to = _usage_pair(chunk)
            if ti or to:
                usage_in, usage_out = ti, to
        content = _clean_text("".join(pieces))
        _emit_usage("generate", usage_in, usage_out)
        logger.info(
            f"[generate] 第 {attempt}/{max_retry + 1} 次生成完成，"
            f"耗时 {time.perf_counter() - start:.2f}s，"
            f"输入 {usage_in} / 输出 {usage_out} tokens"
        )
    except Exception as e:
        logger.exception(f"[generate] 生成失败：{e}")
        content = "抱歉，回答生成时出现了问题，请稍后再试或转人工客服。"

    # 用 AIMessage 追加进 messages，让 checkpointer 记住这轮回答
    return {"answer": content, "messages": [AIMessage(content=content)]}


# ══════════════════════════════════════════════════════════
# 节点 4：答案自检
# ══════════════════════════════════════════════════════════

def self_check(state: AgentState) -> dict:
    """检查回答质量，不合格就交给条件边决定「重写」还是「转人工」

    这一层是防止幻觉的关键：生成节点只负责写，
    自检节点独立判断"有没有编造""有没有答非所问"。
    两个职责分开，才能单独评测、单独替换。
    """
    answer = state.get("answer", "")
    if not answer.strip():
        return {"answer_ok": False, "check_reason": "回答为空"}

    # ★ 确定性规则优先于 LLM 判断（重要）
    #   产品咨询类问题如果一条资料都没检索到，那回答必然是编的 ——
    #   因为生成节点手里根本没有可依据的资料。这种情况直接判不合格，
    #   不问 LLM。
    #
    #   为什么必须这么做：实测发现，LLM 自检员面对「参考资料为空」时，
    #   经常认为「回答看起来挺有条理，合格」。一旦判合格，重试机制就被架空了，
    #   系统会拿一段编造的内容直接回复用户 —— 这是 RAG 客服最严重的故障。
    #
    #   能确定性判断的，就不要交给模型。模型只负责它真正擅长的模糊判断。
    #
    #   ★ 有图片时例外：图片识别结果也是"资料"。把它一起判成"无依据"，
    #     等于把用户提供的证据丢掉，还会把本来能答的问题推给人工。
    if (state.get("intent") == "qa"
            and not state.get("documents")
            and not state.get("image_note")):
        logger.info("[self_check] 产品咨询但无任何参考资料，直接判不合格（确定性规则）")
        return {
            "answer_ok": False,
            "check_reason": "检索为空，回答缺乏资料依据，存在编造风险",
            "suggestion": "请只回答「没有查到相关资料」，不要编造任何产品信息。",
        }

    # ★ 把图片识别结果也交给自检员。
    #
    #   不交的后果（实测）：用户发了报错截图，生成节点其实答得不错，
    #   但自检员只看得到"参考资料"，发现为空 → 判"回答缺乏依据、疑似编造" → 转人工。
    #   于是用户拍了照、系统也看懂了图，最后却收到"抱歉我没能给出准确答复"。
    #   自检员必须知道"除了资料，还有一张图"。
    check_context = _build_context(state["documents"])
    if state.get("image_note"):
        check_context += f"\n\n[用户上传图片的识别结果（可作为依据）]\n{state['image_note']}"
    if state.get("image_failed"):
        # 识别失败 = 这一轮没有任何图片信息。要把这个事实告诉自检员，
        # 否则回答里凭空冒出"图片显示……"也能被判合格。
        check_context += "\n\n[本轮用户上传的图片识别失败，没有任何图片内容可用]"

    prompt = load_prompt("answer_check_prompt_path").format(
        question=state["question"],
        context=check_context,
        answer=answer,
    )

    # ★ 有图片时的判定口径补充。
    #   否则会出现这种荒谬情况：图片上白纸黑字写着 "WHEEL STUCK"，回答据此说
    #   "轮子被卡住了，建议检查是否缠绕毛发"，自检员却判"资料里没有 E3，属编造" → 转人工。
    #   用户看到的是合理建议，系统却认为自己答错了。
    #   口径：允许"从可见文字出发的通用排查建议"，但必须标注依据不足/以人工为准，
    #   且不许虚构产品参数（型号、价格、保修期、零件号）—— 那些才是真幻觉。
    if state.get("image_note"):
        prompt += (
            "\n\n## 本次判定补充说明\n"
            "本次回答可以依据「用户上传图片的识别结果」。\n"
            "如果回答已经明确说明『资料未覆盖 / 以下为通用建议 / 以人工客服为准』，"
            "并且没有虚构产品参数（型号、价格、保修期、具体零件编号），应判为合格。\n"
            "只有当回答凭空编造了上述参数、或完全无视图片内容时，才判不合格。"
        )
    elif state.get("image_failed"):
        prompt += (
            "\n\n## 本次判定补充说明\n"
            "本轮用户上传了图片，但系统识别失败，**没有任何图片内容可用**。\n"
            "如果回答声称「图片显示……」或引用了图片里的文字/错误码，属于凭空编造，应判不合格。\n"
            "如果回答如实说明「图片没识别成功，请重传或描述现象」，应判合格。"
        )

    try:
        response = _llm.invoke(prompt)
        result = _parse_json_loose(response.content or "")
    except Exception as e:
        # 自检本身失败 → 不要卡住流程，按合格处理（宁可放过，不要无限重试）
        logger.exception(f"[self_check] 自检调用失败，按合格处理：{e}")
        return {"answer_ok": True, "check_reason": ""}

    ok = bool(result.get("ok", True))
    reason = str(result.get("reason", "") or "")
    suggestion = str(result.get("suggestion", "") or "")
    _emit_usage("self_check", *_usage_pair(response))
    logger.info(f"[self_check] 结果：{'合格' if ok else '不合格'} {reason}")

    _emit("self_check", ok=ok, reason=reason, suggestion=suggestion)
    return {
        "answer_ok": ok,
        "check_reason": reason,
        "suggestion": suggestion,
    }


# ══════════════════════════════════════════════════════════
# 节点 5：改写查询（专为「重试」服务）
# ══════════════════════════════════════════════════════════

def broaden_query(state: AgentState) -> dict:
    """检索失败时用模型改写查询，提高下一次检索的命中率

    改写后的查询写进 query_hint，条件边把流程送回 retrieve 节点，
    图上形成一个环：retrieve → broaden → retrieve

    为什么用模型改写而不是机械追加关键词：
      机械追加（如"故障 排查 说明"）只是把文档里的高频词拼到查询后面，
      靠词汇匹配**抬高重排分数**，并没有让查询更接近用户真实意图 ——
      实测它把不可答问题「支持火星语吗」的分数从 0.615 刷到 0.78，
      等于绕过质量闸门。真正有用的是**同义词扩展**
      （"不出水" → "出水管 堵塞"），这需要模型来做。
    """
    question = state["question"]
    prompt = load_prompt("query_rewrite_prompt_path").format(question=question)

    response = None
    try:
        response = _llm.invoke(prompt)
        rewritten = _clean_text(response.content or "").replace("\n", " ").strip()
    except Exception as e:
        logger.exception(f"[broaden] 改写失败，退回原问题：{e}")
        rewritten = question

    if response is not None:
        _emit_usage("broaden", *_usage_pair(response))

    # 兜底：改写结果为空或没变化，就手工补上领域词，保证这一轮确实"变宽了"
    if not rewritten or rewritten == question:
        rewritten = f"{question} 故障 排查 说明"

    retry_count = state.get("retry_count", 0) + 1
    logger.info(f"[broaden] 「{question}」→「{rewritten}」（第 {retry_count} 次重试）")

    _emit("retry", retry_count=retry_count, rewritten=rewritten, reason=state.get("check_reason", "") or "检索未命中")
    return {"query_hint": rewritten, "retry_count": retry_count}


# ══════════════════════════════════════════════════════════
# 节点 6：转人工
# ══════════════════════════════════════════════════════════

def escalate(state: AgentState, runtime: Runtime[AgentContext]) -> dict:
    """转人工：记录未解决问题（回流给知识库运营）+ 给用户话术

    「记录未解决问题」是这套系统最有运营价值的一环：
    它把"AI 答不上来的问题"变成知识库的待补清单，
    形成「用户提问 → 失败归因 → 补文档 → 命中率提升」的闭环。
    """
    ctx = runtime.context
    question = state["question"]

    # 失败归因：区分转人工的真实原因。
    # ★ 顺序很重要：先看意图（投诉/退款是用户诉求本身就该转），
    #   再看检索失败，最后才看用户是不是直接喊了"转人工"。
    #   顺序写反了会把"投诉"记成"用户主动要求转人工"，运营统计就全错了。
    intent = state.get("intent", "")
    note = state.get("retrieval_note", "")

    if intent == "complaint":
        reason = "用户投诉"
        answer = "非常抱歉给您带来了不好的体验，已为您转接人工客服专员处理，请稍候。"
    elif intent == "refund":
        reason = "用户申请退款"
        answer = "已收到您的退款申请，正在为您转接人工客服核实处理，请稍候。"
    elif note == "no_document":
        reason = "知识库为空（管理员未上传文档）"
        answer = "当前还没有上传任何产品资料，请先上传文档后再提问；也可以直接转人工客服。"
    elif note == "empty":
        reason = "知识库缺少相关内容"
        answer = "抱歉，这个问题我在产品资料里没有查到，已为您转接人工客服，请稍候。"
    elif state.get("check_reason"):
        reason = f"回答质量不合格：{state['check_reason']}"
        answer = "抱歉，我没能给出准确的答复，已为您转接人工客服，请稍候。"
    else:
        reason = "用户主动要求转人工"
        answer = "好的，正在为您转接人工客服，请稍候。"

    # ★ 用户发了图、但资料里没覆盖时，别只回一句"没查到"。
    #
    #   实测场景：用户拍了一张显示 "ERROR E3 / WHEEL STUCK" 的屏幕，
    #   系统识图也读对了，但知识库里没有这个错误码 → 走的是 note=="empty" 分支
    #   → 回一句"这个问题在产品资料里没有查到"。用户会觉得"我照片都给你了，你看不懂吗"。
    #
    #   正确做法：把"我们看到了什么"写进回答（这是事实，不是编造），
    #   同时如实说明资料没覆盖、已转人工。工单里也带上，坐席一眼就知道故障码。
    image_note = (state.get("image_note") or "").strip()
    if (state.get("image_failed")
            and (note in {"empty", "no_document"} or state.get("check_reason"))):
        # 识别失败时，绝不能引用图片内容 —— 只能请用户重传或用文字描述。
        answer = (
            "抱歉，这次的图片没能识别成功，我无法据此判断故障。\n"
            "您可以重新上传一张更清晰的图片，或直接用文字描述现象"
            "（屏幕显示什么、哪个灯在闪、有没有异响），已同时为您转接人工客服。"
        )
    elif image_note and (note in {"empty", "no_document"} or state.get("check_reason")):
        brief = _brief(image_note)
        answer = (
            f"我从您上传的图片里看到：{brief}\n"
            "针对这个现象，现有产品资料里没有对应说明，"
            "已为您转接人工客服进一步确认处理方案。"
        )

    # ★ 只有「知识缺口」才记进 no_answer_questions。
    #
    #   为什么：这张表的下游是「未解决率」和「知识库补漏清单」。
    #     · 投诉 / 退款 → 是业务流程，不是"知识库没覆盖"
    #     · 用户主动要转人工 → 是用户选择，不是系统答不上来
    #   如果把这三类也记进来，"未解决率"就退化成"转人工率"（实测 72%），
    #   补漏清单里还会冒出"我要投诉"这种根本不需要写文档的噪音条目。
    is_knowledge_gap = (
        intent not in {"complaint", "refund", "escalate"}
        and (note in {"no_document", "empty"} or bool(state.get("check_reason")))
    )

    if ctx.persist_messages and is_knowledge_gap:
        try:
            conversation_service = _conversation_service()
            conversation_service.add_no_answer_question(
                ctx.db, question=question, user_id=ctx.user_id, session_id=ctx.session_id
            )
        except Exception as e:
            # 记录失败不能影响用户拿到回复
            logger.exception(f"[escalate] 记录未解决问题失败：{e}")
    elif ctx.persist_messages:
        logger.info(f"[escalate] 非知识缺口（{intent or '未知意图'}），不记入未解决问题表")

    logger.info(f"[escalate] 转人工，原因：{reason}")

    # ★ 真正把会话放进"人工排队"（这之前"转人工"只是句台词）
    #
    #   哪些情况入队：
    #     · 用户主动要人工（intent=escalate）
    #     · 知识缺口（没资料 / 自检不合格）—— 用户确实需要人来解决
    #   哪些情况**不**入队：
    #     · 投诉 / 退款 —— 它们走工单 + 审批（prepare_ticket → approval_gate），
    #       会话本身还是 AI 在服务，不该同时出现在人工队列里，否则坐席会看到
    #       "一单还在等审批、又冒出一条待接入"的重复任务。
    #
    #   入队后 AI 这边就结束了（本轮回复已发出），后面由坐席在 /handoff 里接管。
    if ctx.persist_messages and intent not in {"complaint", "refund"}:
        try:
            from share.db.repository import mark_session_waiting

            if mark_session_waiting(ctx.db, ctx.session_id):
                # 推给前端：立刻切换到"排队中"的界面，不用等用户刷新
                _emit("handoff_waiting", session_id=ctx.session_id)
                logger.info(f"[escalate] 会话 {ctx.session_id} 已进入人工排队")
        except Exception as e:
            # 入队失败不影响用户已经拿到的回复
            logger.warning(f"[escalate] 会话入队失败（不影响回复）：{e}")

    _emit("escalate", reason=reason, question=question)
    return {
        "need_escalate": True,
        "escalation_reason": reason,
        "answer": answer,
        "answer_ok": True,
        "messages": [AIMessage(content=answer)],
    }


# ══════════════════════════════════════════════════════════
# 节点 7：准备工单（写草稿 + 创建审批单）
# ══════════════════════════════════════════════════════════

def _conversation_service():
    """延迟导入 ConversationService

    为什么不在文件顶部 import：
      这个模块会被 builder 导入，而 builder 又会调用 ConversationService。
      延迟导入可以避免「模块级循环导入」这种难查的问题，
      同时让这个文件在没配置数据库时也能被单独导入测试。
    """
    from modules.conversation.service import ConversationService
    return ConversationService()


def prepare_ticket(state: AgentState, runtime: Runtime[AgentContext]) -> dict:
    """把待办事项落成「工单草稿 + 待审批记录」

    注意这里只创建**审批单**（status=pending），不创建 Ticket。
    真正的工单要等人工审批通过后，由 create_ticket 节点写入。
    这就是 Human-in-the-loop 的核心思想：
      Agent 可以准备动作，但高风险动作的执行权交给人类。
    """
    ctx = runtime.context
    intent = state.get("intent", "escalate")
    category = _TICKET_CATEGORY.get(intent, "咨询")
    description = (
        f"用户问题：{state['question']}\n"
        f"转人工原因：{state.get('escalation_reason', '')}\n"
        f"AI 已给出的回复：{state.get('answer', '')}"
    )
    # 有图片就把识别结果写进工单：坐席不用再问"什么错误码"，
    # 也便于以后把这类故障码沉淀成知识库条目（补漏清单的来源之一）
    if (state.get("image_note") or "").strip():
        description += f"\n图片识别：{state['image_note'].replace(chr(10), ' ')[:200]}"

    approval_id = None
    if ctx.persist_messages:
        approval_id = _create_approval(db=ctx.db, payload={
            "category": category,
            "description": description,
            "question": state["question"],
            "escalation_reason": state.get("escalation_reason", ""),
            "user_id": ctx.user_id,
            "session_id": ctx.session_id,
        })

    logger.info(f"[prepare_ticket] 工单草稿已生成，分类：{category}，审批单：{approval_id}")

    _emit("ticket_draft", approval_id=approval_id, category=category,
          description=description, needs_approval=not settings.ticket_auto_approve)
    return {
        "need_escalate": True,
        "ticket_category": category,
        "ticket_description": description,
        "approval_id": approval_id,
        "approval_status": "pending",
    }


def _create_approval(db, payload: dict) -> int | None:
    """创建一条待审批记录，返回审批单 ID"""
    from share.db.models import TicketApproval

    approval = TicketApproval(
        session_id=payload["session_id"],
        user_id=payload["user_id"],
        action="create_ticket",
        payload=json.dumps(payload, ensure_ascii=False),
        status="pending",
    )
    db.add(approval)
    db.commit()
    db.refresh(approval)
    return approval.id


# ══════════════════════════════════════════════════════════
# 节点 8：人工审批（图的「挂起点」）
# ══════════════════════════════════════════════════════════

def approval_gate(state: AgentState) -> dict:
    """高风险动作的人工审批闸门

    interrupt() 会把整个图的执行「冻结」在这里：
      - 当前状态被 checkpointer 存盘
      - 这次 HTTP 请求正常返回（带上待审批内容），不是超时也不是报错
      - 人工在前端点了通过/拒绝后，调用 /agent/resume 从这一行继续往下走

    这是普通函数做不到的事：函数执行到一半就死了，中间状态全丢。
    图之所以能做到，是因为每一步状态都被 checkpointer 持久化了。
    """
    if settings.ticket_auto_approve:
        # Demo / 开发模式：不阻塞，直接放行
        logger.info("[approval_gate] 自动审批已开启，直接放行")
        _emit("approval", approval_id=state.get("approval_id"),
              status="approved", comment="自动审批")
        return {"approval_status": "approved", "approval_comment": "自动审批"}

    logger.info("[approval_gate] 需要人工审批，图在此挂起（interrupt）")

    decision = interrupt({
        "type": "ticket_approval",
        "approval_id": state.get("approval_id"),
        "category": state.get("ticket_category"),
        "description": state.get("ticket_description"),
        "question": state.get("question"),
        "message": "该请求涉及投诉/退款，需要人工确认后才能创建工单",
    })

    # 只有 resume 之后才会执行到这里，decision 就是 Command(resume=...) 传入的值
    approved = bool(decision.get("approved")) if isinstance(decision, dict) else False
    comment = decision.get("comment", "") if isinstance(decision, dict) else ""

    logger.info(f"[approval_gate] 人工审批结果：{'通过' if approved else '拒绝'}，意见：{comment}")

    _emit("approval", approval_id=state.get("approval_id"),
          status="approved" if approved else "rejected", comment=comment)
    return {
        "approval_status": "approved" if approved else "rejected",
        "approval_comment": comment,
    }


# ══════════════════════════════════════════════════════════
# 节点 9：工单落库（审批通过后才执行）
# ══════════════════════════════════════════════════════════

def create_ticket(state: AgentState, runtime: Runtime[AgentContext]) -> dict:
    """审批通过 → 真正创建工单；被拒绝 → 什么也不做

    为什么要把「准备」和「落库」拆成两个节点：
      因为它们中间隔着人类审批。拆开以后，
      "要不要建工单"这个决策点和"怎么建工单"这个执行点各自独立、各自可测。
    """
    ctx = runtime.context
    approved = state.get("approval_status") == "approved"
    approval_id = state.get("approval_id")

    # ── ① 幂等闸门：原子抢占这张审批单 ──────────────────────
    # 只有"把 pending 改成最终状态"成功的那一次请求，才有资格继续建单。
    # 双击 / 重放 / 两个坐席同时点，都只会有一个赢家。
    claimed = True
    if ctx.persist_messages and approval_id:
        claimed = _finalize_approval(
            db=ctx.db,
            approval_id=approval_id,
            new_status="approved" if approved else "rejected",
            comment=state.get("approval_comment", ""),
        )

    if not claimed:
        logger.warning(f"[create_ticket] 审批单 {approval_id} 已被处理过，跳过（幂等保护）")
        _emit("approval_duplicate", approval_id=approval_id)
        return {
            "ticket_id": None,
            "answer": state.get("answer", "") + "\n\n（该审批单已处理过，未重复创建工单。）",
        }

    if not approved:
        logger.info("[create_ticket] 审批未通过，不创建工单")
        return {
            "ticket_id": None,
            "answer": state.get("answer", "") + "\n\n（该请求需人工确认，已转交人工客服跟进。）",
        }

    ticket_no = None
    if ctx.persist_messages:
        try:
            service = _conversation_service()
            ticket = service.create_ticket(
                ctx.db,
                description=state.get("ticket_description", ""),
                status="pending",
                category=state.get("ticket_category", "咨询"),
                user_id=ctx.user_id,
                session_id=ctx.session_id,
            )
            ticket_no = ticket.ticket_id
        except Exception as e:
            logger.exception(f"[create_ticket] 创建工单失败：{e}")
            # ★ 必须回滚：SQLAlchemy 的 Session 在 flush 失败后会进入
            #   「pending rollback」状态，不回滚的话后面所有操作都会报
            #   PendingRollbackError，连回复消息都存不进去。
            _safe_rollback(ctx.db)
            return {"ticket_id": None, "answer": "工单创建失败，已记录，请稍后联系人工客服。"}

        if approval_id:
            _attach_ticket(ctx.db, approval_id, ticket_no)

    logger.info(f"[create_ticket] 工单创建成功：{ticket_no}")

    final_answer = state.get("answer", "") + f"\n\n已为您创建工单，工单号：{ticket_no}。"

    # 有工单时，这条最终回复由本节点落库（finish 会跳过，避免存半成品）
    if ctx.persist_messages:
        try:
            _conversation_service().add_message(
                ctx.db, user_id=ctx.user_id, session_id=ctx.session_id,
                role="assistant", content=final_answer,
            )
        except Exception as e:
            logger.exception(f"[create_ticket] 回复入库失败：{e}")
            _safe_rollback(ctx.db)

    _emit("ticket_created", ticket_id=ticket_no, category=state.get("ticket_category"))
    return {
        "ticket_id": ticket_no,
        "answer": final_answer,
    }


# ══════════════════════════════════════════════════════════
# 节点 10：收尾（终结节点）
# ══════════════════════════════════════════════════════════
#
# 为什么需要它？
#   如果让所有分支直接连到 END，就没有一个「统一收口」的地方。
#   加了这个节点以后，无论走哪条路径，最后都经过它 ——
#   日志汇总、指标统计、消息入库都放这里，只写一次。
#
#   这是图设计里很常见的一个模式：终结节点负责「结算」。
#   副作用（写数据库）集中在一处，出错时只需要查一个地方。

def finish(state: AgentState, runtime: Runtime[AgentContext]) -> dict:
    """统一收尾：生成本轮统计 + 把问答写进 messages 表"""
    ctx = runtime.context

    stats = {
        "intent": state.get("intent"),
        "retry_count": state.get("retry_count", 0),
        "documents": len(state.get("documents", [])),
        "escalated": state.get("need_escalate", False),
        "ticket_id": state.get("ticket_id"),
        "answer_ok": state.get("answer_ok"),
    }
    logger.info(f"[finish] 本轮统计：{stats}")

    _emit("stats", **stats)

    # 把这一轮的回答落库。
    #
    # ★ 用户问题不在这里写：它在请求开始时就已经入库了（见 agent_service.stream）。
    #   原因是这个节点**不一定被执行** —— 如果图在 approval_gate 挂起等人审批，
    #   流程就停在半路，根本走不到 finish。
    #   早期版本把「用户问题 + 回答」都放在这里写，结果挂起路径一条消息都没存，
    #   用户的提问直接丢了。教训：**副作用要放在一定会执行的地方**。
    if ctx.persist_messages and state.get("answer") and not state.get("ticket_id"):
        # 注意这个 not ticket_id 条件：
        #   没有工单时，回答在 escalate / generate 阶段就定稿了 → 这里存。
        #   有工单时，回答还要在 create_ticket 里追加工单号 → 交给那个节点存，
        #   否则历史记录里会留一条"没有工单号"的半成品回复。
        try:
            service = _conversation_service()
            service.add_message(
                ctx.db, user_id=ctx.user_id, session_id=ctx.session_id,
                role="assistant", content=state["answer"],
            )
        except Exception as e:
            # 落库失败不影响用户已经拿到的回答
            logger.exception(f"[finish] 消息入库失败：{e}")
            _safe_rollback(ctx.db)

    # 注意：这里不再发 done 事件。
    # done 由 agent_service 层在图执行结束后统一发（那时才拿得到最终 answer），
    # 两边都发会导致前端收到两个 done。
    return {}


def _safe_rollback(db) -> None:
    """尽力回滚事务，本身失败也不抛异常

    事务出错后的清理动作不该再引发新异常，否则会把真正的错误盖掉。
    """
    try:
        db.rollback()
    except Exception as e:
        logger.warning(f"[rollback] 回滚失败：{e}")


# ══════════════════════════════════════════════════════════
# 节点 11：订单 / 物流查询（function calling 子图）
# ══════════════════════════════════════════════════════════
#
# 为什么单独一个节点而不是塞进 generate：
#   generate 是"拿资料写答案"，订单是"调函数拿结构化数据"，两者输入输出完全不同。
#   这里把「模型选工具 → 执行 → 组织语言」整体交给 order_agent 子图，
#   主图只负责"什么时候进这个分支"。

_ORDER_NO_IN_TEXT = re.compile(r"ORD\d{14}[A-Z0-9]{6}", re.IGNORECASE)


def _last_ai_text(messages: list) -> str:
    """取子图里最后一条"不带工具调用"的 AI 消息作为最终答复"""
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and not getattr(msg, "tool_calls", None):
            return _clean_text(msg.content or "")
    return ""


def _tool_result_ok(msg: ToolMessage) -> bool:
    """工具返回的 JSON 里 ok 是否为真（解析失败按成功处理，不阻塞主流程）"""
    try:
        return bool(json.loads(msg.content or "{}").get("ok", True))
    except Exception:
        return True


def _order_fallback(db, user_id: int, question: str) -> str:
    """模型不可用 / 不支持 tool calling 时的确定性兜底

    不经过模型，直接用正则抽单号 + 查库 + 模板拼话术。
    宁可回答得生硬一些，也不能因为模型侧问题让订单查询整体失效。
    """
    from modules.order.tools import lookup_order

    match = _ORDER_NO_IN_TEXT.search(question or "")
    data = lookup_order(db, user_id=user_id, order_no=match.group(0) if match else None)

    orders = data.get("orders") or []
    if not orders:
        return data.get("ask_user") or "未查询到相关订单，请提供订单号后再试。"

    lines = []
    for item in orders:
        line = (f"订单 {item['order_no']}：{item['product']} ×{item['quantity']}，"
                f"金额 ¥{item['total']}，状态「{item['status_text']}」")
        if item.get("has_tracking"):
            line += f"，物流单号 {item['tracking_no']}"
        lines.append(line)

    if len(lines) == 1:
        note = data.get("note") or ""
        return lines[0] + (f"。{note}" if note else "。")
    return "我查到以下订单：\n" + "\n".join(lines) + "\n" + (data.get("ask_user") or "")


def query_orders(state: AgentState, runtime: Runtime[AgentContext]) -> dict:
    """订单 / 物流查询节点：走 order_agent 子图（模型选工具，代码给数据）"""
    from modules.graph.order_agent import build_order_agent

    ctx = runtime.context
    question = state.get("question") or ""

    try:
        result = build_order_agent().invoke(
            {"messages": [HumanMessage(content=question)]},
            config={
                "configurable": {"user_id": ctx.user_id},
                # 子图内部的 agent⇄tools 循环也受这个上限保护
                "recursion_limit": 12,
            },
        )
        messages = result.get("messages", [])

        # 把工具调用过程推给前端，让用户看到"正在查询订单"
        for msg in messages:
            if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
                for call in msg.tool_calls:
                    _emit("tool_call", name=call.get("name"), args=call.get("args"))
            elif isinstance(msg, ToolMessage):
                _emit("tool_result", name=getattr(msg, "name", "query_order"),
                      ok=_tool_result_ok(msg))

        answer = _last_ai_text(messages)
        if answer:
            logger.info(f"[order] 查询完成：{answer[:60]}")
            return {"answer": answer, "answer_ok": True}
        logger.warning("[order] 子图没有产出最终文本，走确定性兜底")
    except Exception as e:
        logger.exception(f"[order] 工具调用失败，走确定性兜底：{type(e).__name__}: {e}")

    return {"answer": _order_fallback(ctx.db, ctx.user_id, question), "answer_ok": True}


def _finalize_approval(db, approval_id: int, new_status: str, comment: str) -> bool:
    """把审批单从 pending **原子地**改成最终状态，返回"这次是不是我改的"

    为什么要用 UPDATE ... WHERE status='pending' 这种写法（CAS）：
      两个坐席同时点"通过"、或者用户双击、或者接口被重放时，
      两条请求都会走到 create_ticket。如果只做"读一下状态再判断"，
      两条都会读到 pending，于是**各建一张工单** —— 重复建单。
      把判断放进 WHERE 里，数据库保证只有一个 UPDATE 的 rowcount=1，
      另一个拿到 0，就知道"这单已经被别人处理了"。

    为什么直接改成最终状态、而不是先改成 processing：
      改成 processing 后如果进程崩了，这行会永远卡在中间态，
      而且 /ticket/approvals 只查 pending，它就从队列里消失了 —— 变成幽灵数据。
      直接落最终态最坏情况是"状态已批但工单没建成"，可补救；
      而重复建单是不可逆的。
    """
    from sqlalchemy import update
    from share.db.models import TicketApproval

    result = db.execute(
        update(TicketApproval)
        .where(TicketApproval.id == approval_id, TicketApproval.status == "pending")
        .values(status=new_status, comment=comment)
    )
    db.commit()
    return (result.rowcount or 0) == 1


def _attach_ticket(db, approval_id: int, ticket_id: str) -> None:
    """把工单号回填到审批单，形成双向追溯"""
    from share.db.models import TicketApproval

    approval = db.get(TicketApproval, approval_id)
    if approval is None:
        logger.warning(f"[approval] 审批单不存在：{approval_id}")
        return
    approval.ticket_id = ticket_id
    db.commit()
