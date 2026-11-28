# tests/test_graph_routing.py —— 图路由的单元测试
#
# 为什么专门测路由：
#   这次开发中踩的两个 bug 全在「接线层」，而且都**不报错**：
#     1. 一个节点同时有无条件边和条件边 → 两个下游同一步执行、写同一字段 → 报错
#     2. 条件边少接一条路 → 某个节点永远走不到（死代码），图照样编译通过
#   路由函数是纯函数（输入 state、输出字符串），最适合用测试钉住行为。
#   它们一旦写错，整个 Agent 会静默走偏，比崩溃更难发现。

import pytest

from config.settings import Settings
from modules.graph import routing

settings = Settings()


def state(**kwargs) -> dict:
    """构造一个只带关心字段的 state

    路由函数只读它需要的键，所以不需要构造完整 state ——
    这也说明路由函数和节点解耦得很干净。
    """
    # 检索非空时真实 state 一定带 documents（retrieve 节点同时写这两个字段），
    # 这里补上默认值，否则会把"命中"误判成"没命中"
    if not kwargs.get("retrieval_empty", False) and "documents" not in kwargs:
        kwargs["documents"] = [{"page_content": "测试文档"}]
    return kwargs


class TestRouteByIntent:
    """入口分岔：classify 之后往哪走"""

    @pytest.mark.parametrize("intent", ["complaint", "refund", "escalate"])
    def test_需人工的意图直接转人工(self, intent):
        # 投诉/退款/用户主动要求转人工 → 不该去检索，用户要的是人
        assert routing.route_by_intent(state(intent=intent)) == "to_escalate"

    def test_闲聊直接生成不检索(self):
        # 闲聊去检索是浪费：检索没有意义，还会多走一次重试
        assert routing.route_by_intent(state(intent="chitchat")) == "to_generate"

    def test_订单查询走工具子图(self):
        # 订单是结构化实时数据：走 function calling，不能拿去检索知识库
        assert routing.route_by_intent(state(intent="order_query")) == "to_order"

    @pytest.mark.parametrize("intent", ["qa", "", "unknown"])
    def test_产品咨询走检索(self, intent):
        # 兜底也要走检索 —— 宁可多检索一次，也不能不查就编
        assert routing.route_by_intent(state(intent=intent)) == "to_retrieve"


class TestRouteAfterRetrieve:
    """检索之后：直接生成，还是回头重试"""

    def test_检索命中直接生成(self):
        assert routing.route_after_retrieve(
            state(retrieval_empty=False, retry_count=0, intent="qa")) == "to_generate"

    def test_检索为空走模型改写(self):
        # 检索为空 → 用模型做同义词扩展改写查询，然后回到 retrieve 重试
        for intent in ("qa", "chitchat", ""):
            assert routing.route_after_retrieve(
                state(retrieval_empty=True, retry_count=0, intent=intent)
            ) == "to_broaden", f"intent={intent!r} 没走到重试节点"

    def test_重试用尽必须转人工(self):
        # ★ 最关键的一条：没有这个上限，图会无限打转、无限烧 token
        assert routing.route_after_retrieve(
            state(retrieval_empty=True, retry_count=settings.max_retry, intent="qa")
        ) == "to_escalate"

    def test_超过上限也要转人工(self):
        # 用 > 而不是 ==，防止状态被异常改写后绕过上限
        assert routing.route_after_retrieve(
            state(retrieval_empty=True, retry_count=settings.max_retry + 5, intent="qa")
        ) == "to_escalate"


class TestRouteAfterCheck:
    """自检之后：收尾还是转人工"""

    def test_自检通过则收尾(self):
        assert routing.route_after_check(state(answer_ok=True)) == "finish"

    def test_自检不通过转人工(self):
        # 设计上不再回头重写：重写只改措辞、改不了检索结果，是无效重试。
        # 宁可转人工，也不要让模型硬编。
        assert routing.route_after_check(
            state(answer_ok=False, check_reason="编造风险")) == "to_escalate"


class TestRouteAfterEscalate:
    """转人工之后：要不要建工单"""

    @pytest.mark.parametrize("intent", ["complaint", "refund"])
    def test_投诉退款要建工单(self, intent):
        # 这两类需要留痕和跟进，工单必须建
        assert routing.route_after_escalate(state(intent=intent)) == "to_ticket"

    @pytest.mark.parametrize("intent", ["qa", "escalate", "chitchat", ""])
    def test_其他转人工不建工单(self, intent):
        # 不是每个转人工都该建工单，否则工单系统会被垃圾数据淹没
        assert routing.route_after_escalate(state(intent=intent)) == "finish"


class TestGraphWiring:
    """图的接线完整性

    这里有两层，缺一不可：
      1. 结构可达：节点有没有接进边里
      2. 语义可达：有没有**某个真实输入**能选中它

    ★ 只测第一层是不够的 —— 这是真实踩过的坑：
      `broaden` 节点边接好了、compile 通过、结构可达测试也通过，
      但顺着意图追下去发现能走到 `retrieve` 的只有 `qa`，
      而 `qa` 当时被判给了另一条分支，于是 `broaden` **永远走不到**。
      图和测试都"看起来正常"，实际有一个节点是死的。
    """

    def test_图能编译(self):
        from modules.graph.builder import build_graph
        assert build_graph() is not None

    def test_结构可达_所有节点都连进了边里(self):
        """每个注册的节点都必须能从 START 沿着边走通"""
        from modules.graph.builder import build_graph

        graph = build_graph().get_graph()
        nodes = set(graph.nodes) - {"__start__", "__end__"}

        reachable = set()
        frontier = ["__start__"]
        while frontier:
            current = frontier.pop()
            if current in reachable:
                continue
            reachable.add(current)
            for edge in graph.edges:
                if edge.source == current and edge.target not in reachable:
                    frontier.append(edge.target)

        unreachable = nodes - reachable
        assert not unreachable, f"这些节点没连进边里（结构不可达）：{unreachable}"

    def test_语义可达_重试分支对真实意图有效(self):
        """能走到 retrieve 的意图，必须能触发重试分支

        这个断言把「上游意图」和「下游分支」的耦合关系钉死了。
        场景：
          - 如果以后把 complaint 也改成先检索，那 route_after_retrieve 的分支
            就要重新检查（因为 retrieval_empty 时的目标可能变了）
          - 如果只按 qa 设计重试、但 qa 被别的分支截走，就会产生死代码

        注意：这只是一个**针对已知耦合点**的检查，不是完整的语义可达性证明。
        完整的做法需要按意图模拟路径遍历（每个意图 × 各种 state 组合）。
        """
        reachable_intents = [
            intent for intent in ["qa", "complaint", "refund", "escalate", "chitchat"]
            if routing.route_by_intent(state(intent=intent)) == "to_retrieve"
        ]

        # 当前设计：只有产品咨询需要检索
        assert reachable_intents == ["qa"], (
            f"能走到 retrieve 的意图变了：{reachable_intents}。"
            "请同步检查 route_after_retrieve 的每个分支是否仍有输入能选中"
        )

        # 对唯一能到达的意图，重试分支必须有出口（不能返回一个映射表里没有的键）
        for intent in reachable_intents:
            assert routing.route_after_retrieve(
                state(retrieval_empty=True, retry_count=0, intent=intent)
            ) == "to_broaden"
            assert routing.route_after_retrieve(
                state(retrieval_empty=True, retry_count=settings.max_retry, intent=intent)
            ) == "to_escalate"
