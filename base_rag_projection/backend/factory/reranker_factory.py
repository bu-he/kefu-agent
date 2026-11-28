

from typing import Any, Optional, Sequence

from pydantic import PrivateAttr

from config.logger import logger
from config.settings import Settings
from langchain_core.callbacks import Callbacks
from langchain_core.documents import BaseDocumentCompressor, Document

setting = Settings()


def _sigmoid(x: float) -> float:
    """把任意实数压到 (0, 1)

    为什么需要它：
      DashScope 的 TextReRank 返回的 relevance_score 本来就在 0~1；
      而 cross-encoder（如 bge-reranker-v2-m3）输出的是**原始 logits**，
      范围可能是 -10 ~ +10。两者量纲不同，直接拿同一个阈值比较必然出错
      （0.69 对 logits 来说意味着"接近无关"，会把几乎所有问题都拒答）。

      sigmoid 是单调的，只改变尺度不改变排序，
      归一化后两套重排器的分数就落在同一个区间，阈值可以统一讨论。
    """
    # 防止 exp 溢出（输入是 logits，极端值也兜住）
    if x >= 0:
        z = 2.718281828459045 ** (-x)
        return 1.0 / (1.0 + z)
    z = 2.718281828459045 ** x
    return z / (1.0 + z)


def _to_float(value: Any) -> float:
    """把 numpy 标量 / 单元素数组 / Python 数字统一成 float

    cross-encoder 的 predict 在不同版本里可能返回：
      [0.9, -1.2]          → 正常列表
      array([0.9, -1.2])   → numpy 数组
      array([[0.9], [..]]) → 形状 (n,1)
    这里都兜住，避免上游拿到 ndarray 后出现难懂的比较错误。
    """
    if isinstance(value, (list, tuple)):
        if len(value) == 0:
            return 0.0
        return float(value[0])
    # numpy 标量有 .item()
    item = getattr(value, "item", None)
    if callable(item):
        v = value.item()
        if isinstance(v, (list, tuple)):
            return float(v[0]) if v else 0.0
        return float(v)
    return float(value)


class DashScopeReranker(BaseDocumentCompressor):
    """DashScope 文本重排器：自己封装，替代弃用的 langchain_community 版"""
    model: str = "qwen3.7-text-rerank"
    top_n: int = 3
    api_key: str = ""

    def compress_documents(self, documents: Sequence[Document], query: str,
                           callbacks: Optional[Callbacks] = None) -> Sequence[Document]:
        from dashscope import TextReRank
        resp = TextReRank.call(
            model=self.model, query=query,
            documents=[d.page_content for d in documents],
            top_n=self.top_n, api_key=self.api_key,
        )
        if resp.status_code != 200 or not resp.output:
            raise RuntimeError(f"DashScope rerank 失败: {resp.code} {resp.message}")   # ← 错误不再被吞
        return [
            Document(
                page_content=documents[r.index].page_content,
                metadata={**documents[r.index].metadata, "relevance_score": r.relevance_score},
            )
            for r in resp.output.results   # API 已按相关性降序排好
        ]


class LocalCrossEncoderReranker(BaseDocumentCompressor):
    """本地 cross-encoder 重排器：自己封装，**保证和 API 版输出一致**

    ── 为什么不用 langchain_classic 的 CrossEncoderReranker ──────────────
    那个类只返回"排序后的文档"，**不写 relevance_score**。
    而这个项目的拒答机制依赖这个分数：

        最高分 < 阈值  →  判定"知识库答不了这个问题"  →  拒答 + 转人工

    缺了分数，`rag/retriever.py` 里的阈值判定会被跳过，
    不可答的问题照样进生成节点 —— 模型手里没有依据，只能编。
    所以这不是"少个字段"，是**整条安全兜底失效**。

    ── 这个类做四件事 ──────────────────────────────────────────────
      1. 用 cross-encoder 给每个 (query, doc) 打分
      2. 按需把分数归一化到 (0,1)（auto：模型已输出概率就不动，是原始 logits 才 sigmoid）
      3. 按分数降序排序、截断到 top_n
      4. 把分数写进 metadata["relevance_score"]

    ── 注意 ──────────────────────────────────────────────────────
    归一化后虽然量纲一致，但**两套模型的分数分布并不完全相同**。
    切换重排器后必须重新标定阈值，不能直接沿用另一套的数
    （配置里 api 和 local 各有一组阈值，见 config/settings.py）。
    """

    # 用 Any 标注：pydantic 对 Any 不做校验，可以直接放 HuggingFaceCrossEncoder 实例，
    # 不需要 arbitrary_types_allowed（那会让整个模型放开类型检查）
    cross_encoder: Any = None
    top_n: int = 3
    # "auto" / "on" / "off" —— 见 _should_sigmoid
    normalize: str = "auto"

    # pydantic 模型上不能随便加实例属性，日志去重标记要声明成 PrivateAttr
    _auto_logged: bool = PrivateAttr(default=False)

    def _should_sigmoid(self, values: list) -> bool:
        """决定要不要做 sigmoid

        ★ 这里有个实测踩出来的坑：**不能再套一层 sigmoid**。
          sentence-transformers 的 CrossEncoder 对单标签模型（num_labels=1）
          **默认已经做了 sigmoid**，所以 HuggingFaceCrossEncoder.score() 返回的
          本来就是 0~1 的概率。

          实测数据（bge-reranker-v2-m3）：
            可答问题「连不上WiFi」  → 原始 0.996
            不可答问题「支持火星语吗」→ 原始 0.009

          再套一层 sigmoid 会变成 0.730 和 0.502 ——
          本来是"0.996 vs 0.009"的干净分离，被压成"0.73 vs 0.50"，
          区分度被严重压缩，阈值会变得非常脆弱。

        所以默认 auto：先看数据。全都在 [0,1] 内就认为模型已经输出概率，不再变换；
        只有出现了负数或大于 1 的值（说明是原始 logits），才做 sigmoid。
        """
        if self.normalize == "on":
            return True
        if self.normalize == "off":
            return False
        # auto
        if values and all(0.0 <= _to_float(v) <= 1.0 for v in values):
            if not getattr(self, "_auto_logged", False):
                logger.info("本地重排器输出的分数已在 0~1 内，判定为概率值，跳过 sigmoid")
                self._auto_logged = True
            return False
        if not getattr(self, "_auto_logged", False):
            logger.info("本地重排器输出了 0~1 之外的分数（原始 logits），启用 sigmoid 归一化")
            self._auto_logged = True
        return True

    def compress_documents(self, documents: Sequence[Document], query: str,
                           callbacks: Optional[Callbacks] = None) -> Sequence[Document]:
        if not documents:
            return []

        pairs = [[query, d.page_content] for d in documents]
        raw_scores = self._score(pairs)

        if len(raw_scores) != len(documents):
            raise RuntimeError(
                f"本地重排器返回的分数个数({len(raw_scores)})与文档数({len(documents)})不一致"
            )

        use_sigmoid = self._should_sigmoid(raw_scores)

        scored = []
        for doc, raw in zip(documents, raw_scores):
            value = _to_float(raw)
            score = _sigmoid(value) if use_sigmoid else value
            scored.append((doc, score))

        # 降序：分数高的更像"能回答这个问题"
        scored.sort(key=lambda item: item[1], reverse=True)

        return [
            Document(
                page_content=doc.page_content,
                metadata={**doc.metadata, "relevance_score": float(score)},
            )
            for doc, score in scored[: self.top_n]
        ]

    def _score(self, pairs: list) -> list:
        """调用底层 cross-encoder 打分

        不同版本方法名不同：langchain 的 HuggingFaceCrossEncoder 用 .score()，
        裸 sentence_transformers 的 CrossEncoder 用 .predict()。两个都试。
        """
        for name in ("score", "predict"):
            fn = getattr(self.cross_encoder, name, None)
            if callable(fn):
                return list(fn(pairs))
        raise TypeError(
            f"底层的 cross-encoder 既没有 score() 也没有 predict()，"
            f"拿到的是 {type(self.cross_encoder).__name__}"
        )


def create_local_reranker():
    """创建本地重排器

    依赖（默认不装，torch 约 2GB）：
        pip install sentence-transformers torch
    """
    try:
        from langchain_community.cross_encoders import HuggingFaceCrossEncoder
        # 注意：真正的 sentence-transformers 依赖是在**实例化时**才导入的。
        # 所以 import 这一行不会报错，必须把实例化也包进来，
        # 否则用户只会看到一个和本项目无关的 ModuleNotFoundError。
        cross_encoder = HuggingFaceCrossEncoder(model_name=setting.cross_encoder_model_name)
    except ImportError as e:
        raise ImportError(
            "reranker_type=local 需要 sentence-transformers 和 torch，当前没装。\n"
            "  安装：pip install sentence-transformers torch   （约 2GB）\n"
            "  不想装就把 .env 里的 RERANKER_TYPE 改回 api（用 DashScope 的重排 API）"
        ) from e
    logger.info(
        f"创建本地重排器：模型 {setting.cross_encoder_model_name}，"
        f"top_n {setting.reranker_top_n}，分数归一化 {'开' if setting.local_reranker_sigmoid else '关'}"
    )
    return LocalCrossEncoderReranker(
        cross_encoder=cross_encoder,
        top_n=setting.reranker_top_n,
        normalize=setting.local_reranker_sigmoid,
    )


def create_api_reranker():
    return DashScopeReranker(
        model=setting.rerank_model_name,      # 加进 Settings，别硬编码
        top_n=setting.reranker_top_n,         # 用统一的 top_n，别写死 2
        api_key=setting.dashscope_api_key,
    )


def create_reranker():
    """
    根据配置创建重排器
    返回一个 LangChain 的 BaseDocumentCompressor（能用于 ContextualCompressionRetriever）

    两种重排器的唯一契约：返回的每个 Document 的 metadata 里
    **必须有 relevance_score，且值域是 (0, 1)** —— 上层阈值判定只认这个。
    """
    reranker_type = setting.reranker_type

    if reranker_type == "local":
        return create_local_reranker()
    elif reranker_type == "api":
        return create_api_reranker()
    else:
        raise ValueError(f"不支持的重排类型：{reranker_type}，可选：local / api")
