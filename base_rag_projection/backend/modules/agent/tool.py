# agent/tool.py —— 【已废弃，仅保留作对比参考】
#
# ⚠️ 这个文件不再参与 Agent 主链路。
#
# 升级前：Agent 用 LangChain 的 `create_agent`，把下面这些 `@tool` 交给模型，
#         由**模型自己决定**要不要调、传什么参数。
# 升级后：编排改成了 LangGraph 显式状态机，检索逻辑搬到了
#         `backend/graph/nodes.py` 的 `retrieve` 节点，由**条件边**决定走向。
#
# 为什么保留这个文件：
#   它是"工具式（tool-calling）"和"节点式（graph node）"两种写法的对照样本。
#   想看同一个检索功能在两种范式下怎么写、差别在哪，对比这两个文件最快：
#       工具式：agent/tool.py      （返回字符串给模型看）
#       节点式：graph/nodes.py     （读 state、返回 dict 写回 state）
#
# 注意：如果你以后又想用 create_agent，别直接用这里的代码 ——
#       `compression_retriever` 在知识库为空时是 None，需要判空（下面已修）。

from langchain.tools import tool
from config.logger import logger


@tool(description="检索扫地机器人产品知识库，返回带来源的资料。产品使用、故障、维护、价格规格等问题调用；打招呼、闲聊、无关常识不调用")
def search_knowledge_base(query:str):
    from modules.rag.retriever import get_retriever_service
    retriever_service=get_retriever_service()

    # 知识库为空时 compression_retriever 是 None，直接 .invoke() 会 AttributeError
    if retriever_service.compression_retriever is None:
        logger.info("知识库为空，无法检索")
        return "[[NO_DOCUMENT]]没有上传任何文件，请先上传文件"

    docs=retriever_service.compression_retriever.invoke(query)
    if not docs:
        logger.info(f"未检索到相关内容，查询：{query}")
        return "[[RETRIEVAL_EMPTY]]未检索到相关内容"
    parts=[]
    for i,doc in enumerate(docs,start=1):
        source=doc.metadata.get("file_name","未知")
        parts.append(f"[参考资料{i}]{source}:{doc.page_content}")
    logger.info(f"检索到{len(parts)}条相关内容，查询：{query}")
    return "\n".join(parts)


if __name__=="__main__":
    # 手动验证（需要先完成文档入库）：
    #   cd backend && python -m agent.tool
    print(search_knowledge_base.invoke({"query": "扫拖一体机器人可以只扫地不拖地吗？"}))

