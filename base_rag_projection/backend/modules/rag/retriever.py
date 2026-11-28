from modules.rag.vectorstore import VectorStore
from config.settings import Settings
from config.logger import logger
from langchain_community.retrievers import BM25Retriever
from langchain_classic.retrievers import EnsembleRetriever
from factory.reranker_factory import create_reranker
# 重排

from langchain_classic.retrievers import ContextualCompressionRetriever
import jieba
import time


# 检索结果状态标记：用固定字符串常量，避免各处手写拼错
RETRIEVAL_EMPTY = "[[RETRIEVAL_EMPTY]]"      # 检索到了，但相关度不够 / 没有结果
NO_DOCUMENT = "[[NO_DOCUMENT]]"              # 知识库是空的，用户还没上传任何文件


class RetrieverService:
      def __init__(self):
            self.vectorstore=VectorStore()
            self.setting=Settings()
            self.reranker=create_reranker()
            self.bm25_retriever=None
            # 只在第一次发现"重排器没给分数"时告警一次，避免每次查询刷屏
            self._warned_missing_score=False
            self._ensemble_retriever=self.ensemble_retriever()

            # 组装完整的检索器（混合检索 → 重排）
            # 注意：知识库为空时 _ensemble_retriever 是 None，这里必须保护，否则启动就崩
            self.compression_retriever=None if self._ensemble_retriever is None else ContextualCompressionRetriever(
                  base_retriever=self._ensemble_retriever,
                  base_compressor=self.reranker
            )

            self._check_threshold_config()

      def _check_threshold_config(self):
            """启动时把"当前用哪套重排器、哪套阈值"打出来

            为什么必须打印：阈值和重排器是**绑定**的，混用不会报错，只会让效果
            悄悄变差（切了 local 却还在用 api 的 0.69 → 几乎全放行或全拒）。
            这类问题只能靠"看得见"来防。
            """
            reranker_name = type(self.reranker).__name__
            first = self.setting.threshold(retry=False)
            retry = self.setting.threshold(retry=True)
            logger.info(
                  f"检索配置：重排器 {reranker_name}（reranker_type={self.setting.reranker_type}），"
                  f"拒答阈值 首轮 {first:.2f} / 重试轮 {retry:.2f}"
            )
            if self.setting.reranker_type == "local":
                  logger.info(
                        "本地重排器分数实测：可答组 0.071~0.976，不可答组 0.000~0.062。"
                        "换 embedding / 换重排模型后请重跑 python -m rag.calibrate_threshold"
                  )

      def _warn_missing_score(self):
            """重排器没给分数时告警一次（只一次，避免刷屏）

            这个告警的意义：说明拒答阈值判定被跳过了。
            对客服系统来说这不是"少一个字段"，而是**编造风险的闸门被打开了**，
            所以必须让人看见，而不是安静地降级。
            """
            if self._warned_missing_score:
                  return
            self._warned_missing_score=True
            logger.warning(
                  f"重排器 {type(self.reranker).__name__} 没有返回 relevance_score，"
                  "拒答阈值判定被跳过 —— 知识库答不了的问题会被放行给模型，有编造风险。"
                  "自定义重排器请在返回的 Document.metadata 里写入 relevance_score（值域 0~1）。"
            )

      @staticmethod
      def chinese_preprocess(text: str):  # 中文分词，供 BM25 使用
            return list(jieba.cut_for_search(text))

      def ensemble_retriever(self):
            """构建 向量 + BM25 的混合检索器；知识库为空时返回 None"""
            chunk=self.vectorstore.get_all_chunks()
            if not chunk:
                  logger.info("向量库为空，混合检索器暂不构建（等待管理员上传文档）")
                  return None
            vector_retriever=self.vectorstore.get_retriever(self.setting.vector_k)
            self.bm25_retriever=BM25Retriever.from_documents(
                  chunk, k=self.setting.bm25_k, preprocess_func=self.chinese_preprocess
            )
            return EnsembleRetriever(
                  retrievers=[vector_retriever, self.bm25_retriever],
                  weights=self.setting.weights
            )

      # 重建 bm25 检索器（上传新文档后调用，让 BM25 索引包含新语料）
      def rebuild_bm25(self):
            chunk=self.vectorstore.get_all_chunks()
            if not chunk:
                  logger.info("向量库为空，跳过重建 BM25 检索器")
                  return
            self.bm25_retriever=BM25Retriever.from_documents(
                  chunk, k=self.setting.bm25_k, preprocess_func=self.chinese_preprocess
            )
            if self._ensemble_retriever is not None:
                  # EnsembleRetriever 内部按顺序持有 retrievers，第 1 个是 BM25
                  self._ensemble_retriever.retrievers[1]=self.bm25_retriever
            else:
                  # 之前是空库，现在是第一次入库 → 把整条重排链路补建起来
                  self._ensemble_retriever=self.ensemble_retriever()
                  self.compression_retriever=ContextualCompressionRetriever(
                        base_retriever=self._ensemble_retriever,
                        base_compressor=self.reranker,
                  )

      def retrieve_documents(self, query: str, top_n: int | None = None,
                             threshold: float | None = None) -> list:
            """检索并返回 Document 列表（供图节点使用，便于拿到结构化元数据）

            返回三种情况：
              1. [] 空列表且 self._ensemble_retriever is None → 知识库为空
              2. [] 空列表                                  → 检索不到 / 相关度不够
              3. [Document, ...]                            → 有效资料

            参数 threshold：本次判定用的相关度阈值。
              不传则用 setting.relevance_threshold（首轮）。
              重试轮由调用方传更严的 setting.relevance_threshold_retry ——
              因为改写查询会补充领域词、把分数人为抬高，必须用更高的门槛抵消。
            """
            documents, _ = self.retrieve_with_score(query, top_n=top_n, threshold=threshold)
            return documents

      def retrieve_with_score(self, query: str, top_n: int | None = None,
                              threshold: float | None = None) -> tuple[list, float | None]:
            """同 retrieve_documents，但额外返回「最高相关度分数」

            为什么要单独返回分数：
              上层需要根据分数决定"该不该拒答"，也需要把分数写进日志和评测，
              光有文档列表没法做这些判断。
            """
            start_time=time.perf_counter()
            if self.compression_retriever is None:
                  logger.info(f"知识库为空，无法检索。查询：{query}")
                  return [], None

            try:
                  result=list(self.compression_retriever.invoke(query) or [])
                  # 注意：这里原本有一行 print(result) 调试输出，
                  # 会把每次检索的完整 Document 原文（含知识库内容）打到控制台。
                  # 既吵，也是不必要的信息暴露，已移除 —— 需要看细节就调 logger.debug。
            except Exception as e:
                  # 重排 API 抖动 / 向量库异常：不能让整个对话崩掉，降级为「检索失败」
                  logger.exception(f"检索链路异常，降级为未检索到内容。查询：{query}，错误：{e}")
                  return [], None

            if not result:
                  logger.info(f"未检索到任何内容。查询：{query}")
                  return [], None

            # 相关度阈值判定：重排最高分低于阈值 → 认为知识库答不了这个问题（诚实拒答，交人工）
            #
            # 前提：重排器必须在 metadata 里写 relevance_score（0~1）。
            #   api  版：DashScope 直接返回 0~1
            #   local版：LocalCrossEncoderReranker 把 logits 经 sigmoid 归一化后写入
            # 如果拿不到分数，**不能静默跳过判定** —— 那等于把安全兜底关掉了，
            # 不可答的问题会被放行给模型去编。所以这里告警一次，并明确记录。
            scores=[d.metadata.get("relevance_score") for d in result]
            scores=[s for s in scores if isinstance(s,(int,float))]
            top_score=max(scores) if scores else None
            limit = self.setting.threshold() if threshold is None else threshold

            if top_score is None:
                  self._warn_missing_score()
            elif top_score < limit:
                  logger.info(
                        f"最高相关度 {top_score:.3f} 低于阈值 {limit:.2f}，判定知识库答不了。查询：{query}"
                  )
                  return [], top_score

            if top_n is not None:
                  result=result[:top_n]

            top_text = f"{top_score:.3f}" if isinstance(top_score,(int,float)) else "无分数"
            logger.info(
                  f"检索到 {len(result)} 条相关资料，最高分 {top_text}（阈值 {limit:.2f}），查询：{query}，"
                  f"耗时 {time.perf_counter()-start_time:.2f} 秒"
            )
            return result, top_score

      # 组合重检索器：返回拼好的字符串（保留给旧的工具调用方式使用）
      def search(self,query:str):
            if self.compression_retriever is None:
                  return f"{NO_DOCUMENT}没有上传任何文件，请先上传文件"

            documents=self.retrieve_documents(query)
            if not documents:
                  return f"{RETRIEVAL_EMPTY}未检索到相关内容"

            content=[]
            for i ,doc in enumerate(documents,start=1):
                  score=doc.metadata.get("relevance_score")
                  score_text=f"，相关度:{score:.3f}" if isinstance(score,(int,float)) else ""
                  content.append(f"参考资料{i}:{doc.page_content}{score_text}\n")
            return "\n".join(content)

      # 兼容旧命名（原项目里叫 retrieve）
      def retrieve(self, query: str):
            return self.search(query)


import threading

_retriever_service = None
_lock = threading.Lock()

def get_retriever_service():
    global _retriever_service
    if _retriever_service is None:
        with _lock:
            if _retriever_service is None:
                _retriever_service = RetrieverService()
    return _retriever_service

def is_ready() -> bool:
    return _retriever_service is not None


if __name__ == "__main__":
      retriever_service=get_retriever_service()

      # print(retriever_service.search("你好"))
      # docs=retriever_service.search("飞机怎么卖",top_n=3)
      # print(f"返回 {len(docs)} 条文档")
      # for d in docs:
      #       print(" -", d.metadata.get("relevance_score"), d.page_content[:40])
      docs=retriever_service.search("水箱里结了水垢，堵住了怎么办")
      print(docs)
      # print(f"返回 {len(docs)} 条文档")
      # for d in docs:
      #       print(" -", d.metadata.get("relevance_score"), d.page_content[:40])

      docs=retriever_service.search("机器人总是撞到家具，还经常绕开没有东西的地方")
      print(docs)
      # print(f"返回 {len(docs)} 条文档")
      # for d in docs:
      #       print(" -", d.metadata.get("relevance_score"), d.page_content[:40])

      
      
      
