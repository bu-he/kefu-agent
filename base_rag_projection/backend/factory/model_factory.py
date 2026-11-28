from langchain_openai import ChatOpenAI
from config.settings import Settings
from config.logger import logger
from langchain_openai import OpenAIEmbeddings



setting=Settings()

model={
      "dashscope":{
            "model_name":setting.dashscope_model_name,
            "api_key":setting.dashscope_api_key,
            "base_url":setting.dashscope_base_url,
      },
      
      "deepseek":{
            "model_name":setting.deepseek_model_name,
            "api_key":setting.deepseek_api_key,
            "base_url":setting.deepseek_base_url,
      }
}

def get_model(
            provider:str|None=None,
            max_tokens:int|None=None,
            temperature:float|None=None,
           ):
      provider=provider or setting.llm_provider
      max_tokens=max_tokens or setting.max_tokens
      temperature=temperature or setting.temperature
      


      if provider not in model:
            raise ValueError(f"不支持的模型提供者：{provider}")
      
      provider_config=model[provider]
      logger.info(f"模型提供商：{provider},使用模型：{provider_config['model_name']}")

      return ChatOpenAI(
            model=model[provider]["model_name"],
            api_key=model[provider]["api_key"],
            base_url=model[provider]["base_url"],
            max_tokens=max_tokens,
            temperature=temperature,
            # 超时 + 网络层重试：不设的话，一次慢请求会把 SSE 连接挂到天荒地老
            timeout=setting.llm_timeout,
            max_retries=setting.llm_max_retries,
            # 控制“是否输出思考过程”
            extra_body = {"enable_thinking": False}
      )


def get_vision_model():
      """识图用的多模态模型

      为什么不复用 get_model：
        1) 模型名不同（文本 qwen3.7-flash / 视觉 qwen3.8-omni-flash）；
        2) 参数不同：识图只要短描述，max_tokens 给小、temperature 给 0
           （要的是"如实描述"，不是发挥）；
        3) 超时更短：用户上传图片后等 30 秒还没结果，比直接说"没识别出来"更糟。

      注意：模型名来自配置 vision_model_name。实测同一账号下
      qwen3-vl-plus 会 403（免费额度耗尽），换模型只改配置即可。
      """
      logger.info(f"识图模型：{setting.vision_model_name}")
      return ChatOpenAI(
            model=setting.vision_model_name,
            api_key=setting.dashscope_api_key,
            base_url=setting.dashscope_base_url,
            max_tokens=512,
            temperature=0,
            timeout=setting.vision_timeout,
            max_retries=1,
            # ★ 必须关掉思考：qwen 的 omni/推理型模型会把内容写进 reasoning_content，
            #   而 message.content 可能为空 —— 实测拿到的就是空字符串。
            #   关掉后 content 才有正文（和文本模型的处理保持一致）。
            extra_body={"enable_thinking": False},
      )


def embed_model():
      return OpenAIEmbeddings(
            model=setting.embedding_model_name,
            api_key=setting.dashscope_api_key,
            base_url=setting.dashscope_base_url,
            check_embedding_ctx_length=setting.check_embedding_ctx_length,
            chunk_size=setting.embedding_batch_size,
      )
