# graph/routing.py —— 条件边的「分拣员」
#
# 分拣员和节点的区别（初学者最容易混的一点）：
#   节点   ：干活、读写 State，返回值是 dict（要更新的字段）
#   分拣员 ：只读 State、**不写** State，返回值是一个字符串（下一步去哪）
#
# 这个字符串必须能在 add_conditional_edges 的映射表里找到对应的键，
# 否则运行时会报错。所以下面每个 return 的取值都和 builder.py 里的键一一对应。

from config.logger import logger
from config.settings import Settings
from modules.graph.state import AgentState

settings = Settings()

# 直接转人工的意图：投诉、退款、用户主动要求转人工
_ESCALATE_INTENTS = {"complaint", "refund", "escalate"}


def route_by_intent(state: AgentState) -> str:
    """入口分叉：这个问题要不要查知识库？

    四条路：
      - 投诉/退款/转人工 → 直接转人工（不用检索，用户要的是人）
      - 订单/物流查询   → 工具调用子图（结构化实时数据，检索不出来）
      - 闲聊/打招呼     → 直接生成（检索也没用，别浪费一次检索和一次重试）
      - 其他（产品咨询）→ 先检索
    """
    intent = state.get("intent", "qa")
    if intent in _ESCALATE_INTENTS:
        return "to_escalate"
    # 订单/物流查询：结构化实时数据，走工具调用，不检索知识库
    if intent == "order_query":
        return "to_order"
    if intent == "chitchat":
        return "to_generate"
    return "to_retrieve"


def route_after_retrieve(state: AgentState) -> str:
    """检索之后：有资料就答，没资料就改写查询重试

    ★ 一个重要修正（这里原本是个死代码 bug）：
      我最初按意图分成两条重试路径：qa 走确定性关键词扩展，其他走 LLM 改写。
      但顺着意图一路追下来会发现：能走到 retrieve 的**只有 qa**
      （complaint/refund/escalate 直接转人工，chitchat 直接生成），
      于是 `else: return "to_broaden"` 这一行**永远不成立** ——
      LLM 改写节点写好了、边也接上了、但没有任何输入能选中它。

      更糟的是：真正在跑的那个（规则版，机械追加"故障 排查 说明"）
      恰恰是效果差的那个 —— 它只是把文档里的高频词拼上去，
      靠词汇匹配**抬高重排分数**（实测把"支持火星语吗"从 0.615 抬到 0.78），
      并没有让查询更接近用户真实意图。真正有用的是同义词扩展，
      那需要模型来做（"不出水" → "出水管 堵塞"）。

      所以现在只保留一条路：检索为空 → LLM 改写。
      这也印证了报告里那条判据：**结构可达 ≠ 语义可达**，
      光有边不够，还要有输入真的能走到它。
    """
    # 知识库一个文档都没有：改写查询也不会凭空变出资料，直接转人工，
    # 省掉一次注定失败的模型改写调用。
    # 注意必须放在下面的重试判断之前，否则首轮 retry_count=0 会先走 broaden。
    if state.get("retrieval_note") == "no_document":
        logger.info(f"[route] 知识库为空（{state.get('retrieval_note')}），转人工")
        return "to_escalate"

    if not state.get("retrieval_empty") and state.get("documents"):
        return "to_generate"

    if state.get("retry_count", 0) >= settings.max_retry:
        logger.info(f"[route] 检索仍为空且重试已用尽（{state.get('retry_count')}/{settings.max_retry}），转人工")
        return "to_escalate"

    return "to_broaden"



def route_after_check(state: AgentState) -> str:
    """自检之后：通过就收尾，不通过就转人工兜底

    ★ 为什么这里没有「回 generate 重写」这条路（这是个重要的设计修正）：

      最初我写了一个「自检不合格 → 回生成节点重写」的环。实际跑起来才发现问题：
      重写时下发给模型的只是同一批资料 + 一句改进建议，
      检索结果没变、上下文没变，模型能改的只有措辞，答不出新的信息。
      这种「重写」是无效重试 —— 白烧 token，还拖慢响应。

      真正有效的重试是「改变检索」而不是「改变措辞」，所以：
        - 检索为空的重试 → 放在 retrieve 之后（broaden / deterministic_retry 改查询）
        - 生成质量差的重试 → 没有可靠收益，直接转人工，让真人处理

      结论：能确定性判断的交给规则，能改检索的才叫重试，
            剩下的一律转人工兜底 —— 宁可转人工，也不要编答案。
    """
    if state.get("answer_ok"):
        return "finish"

    logger.info(f"[route] 自检未通过（{state.get('check_reason')}），直接转人工兜底")
    return "to_escalate"


def route_after_escalate(state: AgentState) -> str:
    """转人工之后：要不要建工单？

    投诉、退款这类需要留痕和跟进的问题才建工单；
    普通转人工（用户只是想找真人）只需要记录未解决问题就够了 ——
    不是每个转人工都该生成工单，否则工单系统会被垃圾数据淹没。
    """
    intent = state.get("intent", "escalate")
    if intent in {"complaint", "refund"}:
        return "to_ticket"
    return "finish"
