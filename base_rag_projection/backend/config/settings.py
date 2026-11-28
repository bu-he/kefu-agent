from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path
from utils.filepath import get_file_base
BASE_DIR=get_file_base()


class Settings(BaseSettings):
    """
    配置类
    """
 

    # model_name
    
    embedding_model_name:str="qwen3.7-text-embedding-flash"
    
    
    #语言模型配置 默认配置
    llm_provider:str="dashscope"  # dashscope or deepseek
    max_tokens:int=4096
    temperature:float=0.5
    
    # dashscope
    dashscope_model_name:str="deepseek-v4.1-flash"
    # 两家 key 都改成可选：只用一家时不必给另一家编一个假 key。
    # 选了哪家就必须有哪家的 key，由下面的 _require_provider_key 校验。
    dashscope_api_key:str|None=None
    dashscope_base_url:str="https://dashscope.aliyuncs.com/compatible-mode/v1"

    # deepseek
    deepseek_model_name:str="deepseek-v4.1-flash"
    deepseek_api_key:str|None=None
    deepseek_base_url:str="https://api.deepseek.com"

    # 嵌入模型
    check_embedding_ctx_length:bool=False
    embedding_batch_size:int=20
    
    # 重排api模型配置
    rerank_model_name:str="qwen3.7-text-rerank"
    reranker_type:str="api"     # api（DashScope，默认）/ local（本地 cross-encoder）

    # 本地重排器分数归一化策略（auto / on / off）
    #
    # ★ auto（默认，建议就用它）：
    #     sentence-transformers 的 CrossEncoder 对单标签模型默认**已经做过 sigmoid**，
    #     所以 HuggingFaceCrossEncoder 返回的本来就是 0~1 概率。
    #     实测 bge-reranker-v2-m3：可答问题 0.996、不可答 0.009 —— 区分度非常干净。
    #     如果这时再套一层 sigmoid，会压成 0.730 / 0.502，
    #     把"几乎完全分开"的两组挤到 0.5~0.73，阈值会变得极其脆弱。
    #     auto 的做法：看实际分数——都在 [0,1] 内就不动，出现负数/大于 1 才 sigmoid。
    #
    # on  ：强制 sigmoid（换成输出原始 logits 的重排模型时用）
    # off ：强制不变换（确认模型输出就是概率时用）
    local_reranker_sigmoid:str="auto"

    # ── 拒答阈值 ────────────────────────────────────────────────
    # 含义：重排最高分低于阈值 → 判定"知识库答不了这个问题" → 诚实拒答 + 转人工
    #
    # ★ 为什么 api 和 local 要有两组阈值：
    #   两套重排模型的分数分布不一样。虽然本地分数已经 sigmoid 归一化到 0~1，
    #   但"0.7 意味着多相关"这件事，两个模型的标尺并不相同。
    #   混用会直接导致：要么把能答的问题全拒掉，要么把答不了的全放进来。
    #
    # ── api 重排器（DashScope，实测标定）───────────────────────
    # 标定脚本：rag/calibrate_threshold.py
    #   可答组 20 条 → 0.764 ~ 1.000
    #   不可答组 8 条 → 0.339 ~ 0.615，其中 5 条直接无结果
    #   两组完全分离 → 取中点 0.69，该阈值下误拒 0%、误放 0%
    relevance_threshold:float=0.69

    # api 重排器的重试轮阈值（比首轮更严）
    #
    # 历史：原来是为了对付"机械追加关键词"把分数刷高（0.615 → 0.78 骗过 0.69）。
    # 现在重试已改成模型做同义词扩展、不再刷分，但**错误代价不对称**：
    #   误拒 → 转人工，代价小；误放 → 拿不相关资料编答案，代价大。
    # 所以保留偏严的 0.85。
    # ⚠️ 待办：改写方式变了，这个值应当重新实测（目前是保守取值，非标定结论）。
    relevance_threshold_retry:float=0.85

    # ── local 重排器（本地 cross-encoder）─────────────────────
    #
    # ★ 实测标定（bge-reranker-v2-m3，自动识别为"已输出概率、不再 sigmoid"）：
    #     可答组 20 条 → min 0.071 / median 0.846 / max 0.976
    #     不可答组 8 条 → min 0.000 / median 0.001 / max 0.062
    #   两组分离，但**间隙只有 0.062 ~ 0.071**，非常窄。
    #
    #   为什么取 0.08 而不是间隙中点 0.067：
    #     错误代价不对称 —— 误拒只是转人工，误放却是拿不相关资料编答案。
    #     0.08 在危险侧（不可答组）留了 0.018 的余量，
    #     代价是把一条 0.071 的可答问题误拒掉（1/20）。
    #
    #   ⚠️ 这个间隙很窄，说明样本量不够（20/8 条）。真正上线前应该：
    #       · 把可答组/不可答组各扩到 50+ 条
    #       · 换 embedding 或换重排模型后必须重跑：python -m rag.calibrate_threshold
    relevance_threshold_local:float=0.08

    # local 重排器的重试轮阈值
    #
    # ★ 实测（rag/calibrate_retry_threshold.py，强制改写后重新检索）：
    #     可答组·重试轮   → min 0.181 / median 0.940 / max 0.995
    #     不可答组·重试轮 → min 0.000 / median 0.005 / max 0.156
    #
    # ★ 为什么不是取中点 0.17：
    #   改写是**非确定性**的（LLM 温度不为 0），同一条问题不同次改写分数会变。
    #   实测中就撞到过一次：不可答的「支持火星语吗」改写成
    #   「扫地机器人 火星语 支持 语言 识别」后拿到 0.288，
    #   早就超过了 0.17 —— 那种情况下系统会把"答不了的问题"放行去生成。
    #   所以阈值必须压住"最坏情况"，而不是这一轮采样到的最大值。
    #
    # ★ 为什么是 0.45：
    #   两组的"山谷"落在 0.29 ~ 0.59（可答组第 4 条 0.594、不可答最坏 0.288），
    #   阈值放在山谷中间时，两侧余量最大而且错误数不变：
    #        t=0.21 → 误拒 1/20，但挡不住 0.288 那次
    #        t=0.45 → 误拒 3/20（那 3 条本来就该转人工），危险侧余量 0.16
    #   在客服场景里"误拒=转人工"远比"误放=编答案"便宜，所以选 0.45。
    relevance_threshold_retry_local:float=0.45

    def threshold(self, retry: bool = False) -> float:
        """按当前重排器类型取对应的拒答阈值

        为什么要有这个方法：阈值必须跟重排器绑定。
        如果让调用方自己写 `settings.relevance_threshold`，
        一旦切到 local，就会在毫不知情的情况下用了一把错的尺子。
        统一走这里，切换重排器只需要改 reranker_type 一个字段。
        """
        if self.reranker_type == "local":
            return self.relevance_threshold_retry_local if retry else self.relevance_threshold_local
        return self.relevance_threshold_retry if retry else self.relevance_threshold

    # ── LangGraph 编排相关 ──────────────────────────────
    # 图状态持久化目录（checkpointer 用，SQLite 文件）
    checkpoint_dir:Path=BASE_DIR/"checkpoints"

    # 检索失败后的最大改写重试次数（图里的循环上限，防止无限重试烧 token）
    max_retry:int=1

    # 工单自动审批开关（只用于开发/Demo）
    #   False（默认，安全）：投诉/退款会 interrupt 挂起，等坐席点"通过"才建工单
    #   True：不中断、自动通过，仅建议本地演示时通过环境变量打开
    # 默认 False 的原因是"自动批准退款/建单"在生产是事故，宁可默认拦下来。
    ticket_auto_approve:bool=False

    # 从第几轮开始把历史消息喂给模型（控制上下文长度，防止 token 爆炸）
    history_limit:int=10

    # ── 生产化：超时 / 重试 / 并发 ──────────────────────
    # LLM 单次调用超时（秒）。不设的话，一次慢请求会把 SSE 连接一直挂着。
    llm_timeout:int=60
    # LLM 网络层重试次数（SDK 内部重试，不是图里的业务重试）
    llm_max_retries:int=2
    # 同时在跑的 Agent 请求上限。超过就快速失败并提示"系统繁忙"，
    # 而不是让所有请求一起排队、一起变慢（雪崩）。
    max_concurrent_agent:int=4

    # ── 人工接管 ────────────────────────────────────────
    # 排队超时（分钟）：用户转人工后超过这个时间仍无人接入，自动转回 AI。
    # 否则会话会永远挂在 waiting，坐席队列里堆着没人处理的任务。
    # <=0 表示关闭超时（不做任何回收）。
    handoff_wait_timeout_minutes:int=10

    # ── 多模态识图 ──────────────────────────────────────
    # 是否允许用户在对话里上传图片（客服场景：拍故障灯 / 拍错误码 / 拍配件）
    vision_enabled:bool=True
    #
    # ★ 选模型时要把两类"不能用"分清楚（实测 2026-10-23）：
    #
    #   A. 协议不匹配 —— 换哪个账号都用不了，除非为它单独写调用分支：
    #      · qwen-image-3.0  图像**生成**（文生图）→ 404 model_not_supported
    #      · qwen-mt-uni     **翻译**服务：走 input.target_lang / input.source_texts /
    #                        input.fileUrl，连纯文本请求都 400 missing required field。
    #                        控制台把它标成"多模态模型"（它能翻译图片），
    #                        但"多模态标签"≠"支持 chat/completions 的 image_url 输入"。
    #
    #   B. 额度不足 —— 开通/充值即可，代码一行都不用改：
    #      · qwen3-vl-plus / qwen-vl-ocr / qwen-vl-ocr-2025-11-20
    #        → 403 AllocationQuota.FreeTierOnly: Free quota exhausted
    #
    #   本账号实测可用（2026-10-23，全部能正确读出"左红右蓝"）：
    #      qwen3.8-omni-flash、qwen3.5-omni-plus(-2026-03-15)、
    #      qwen3.5-omni-flash(-2026-03-15)、qwen3-omni-flash
    #
    #   自己账号能用哪些：python -m agent.vision_probe（自动发现 + 逐个实测）
    #                     python -m agent.vision_probe --list（只看候选，不花钱）
    vision_model_name:str="qwen3.8-omni-flash"
    # 单张图片大小上限（base64 之后会再涨约 1/3）
    vision_max_bytes:int=4*1024*1024
    vision_timeout:int=30
    #
    # 对话图片的落盘目录（历史消息里要能看到发过的图，所以必须持久化）。
    # 为什么单独一个目录、不放进 data/：
    #   data/ 是知识库语料的扫描目录，把聊天图片混进去会被入库流程当成文档处理。
    chat_image_dir:Path=BASE_DIR/"chat_images"

    # ── 账号与权限 ──────────────────────────────────────
    # 种子账号（seat01 / admin01）的初始密码，首次建库时写入。
    # 必填：不给默认值，避免忘了覆盖就带着公开的默认密码上线。
    seater_password:str
    # 可选：管理员 / 运营种子账号的独立初始密码；不配则沿用 SEATER_PASSWORD
    admin_password:str|None=None
    operator_password:str|None=None

    # ── 运营看板 ────────────────────────────────────────
    # 看板默认统计窗口（天）
    ops_default_days:int=7
    # "Top N 未解决问题"里的 N
    ops_top_n:int=5
    # 聚类相似度阈值（重叠系数）：越高越严，簇越碎
    ops_cluster_threshold:float=0.5


    # rag
    chunk_size:int=200
    chunk_overlap:int=30

    # 分隔符
    separators:list=["\n\n","\n","?","。",""]
    # 业务主库文件（用户/会话/工单/订单/轨迹），不是 RAG 向量库。
    # 默认 backend/kefu.db；可用环境变量 DB_FILE 或 backend/.env 里的 DB_FILE 覆盖。
    db_file:str|None=None
    # 数据目录
    data_dir:Path=BASE_DIR/"data"
  
    # vectorstore
    persist_directory:Path=BASE_DIR/"chroma"/"chroma_db"
    collection_name:str="rag_collection"
    # 检索
        # 用于向量j检索的k值
    vector_k:int=6
    # bm25检索的k值
    bm25_k:int=6
    # 重排top_n（实验记录：top_n=5 时 Hit@5=Hit@3=90%，第4-5位无增益，维持 3）
    reranker_top_n:int=3
    # 混合检索权重
    weights:list=[0.6,0.4]
    # cross_encoder模型
    cross_encoder_model_name:str="BAAI/bge-reranker-v2-m3"
   
    # 认证密钥
    secret_key:str
    ALGORITHM:str="HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES:int = 60 * 24   

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @model_validator(mode="after")
    def _require_provider_key(self):
        """按当前 provider 校验对应密钥

        两家 key 都是可选的，但"选了哪家就必须有哪家的 key"。
        这样做的好处：只用 DashScope 的部署不需要为 DeepSeek 编一个假 key，
        而错误配置会在启动时报出明确原因，而不是等到第一次调模型才 401。
        """
        if self.llm_provider == "deepseek":
            if not self.deepseek_api_key:
                raise ValueError("llm_provider=deepseek 时必须配置 DEEPSEEK_API_KEY")
        elif not self.dashscope_api_key:
            raise ValueError("llm_provider=dashscope 时必须配置 DASHSCOPE_API_KEY")
        return self
if __name__=="__main__":
     print("BASE_DIR:",BASE_DIR)
    


