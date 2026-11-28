# agent/vision.py —— 图片识别（多模态）
#
# 客服场景为什么要识图：
#   用户描述故障最难说清楚 —— "机器亮红灯，屏幕上有字母"。
#   让他拍一张照，直接读出 "ERROR E3 / WHEEL STUCK"，比问十轮都准。
#
# 三个设计决定：
#   1. **只把"文字描述"送进图**，不把图片本身放进 State。
#      State 会被 checkpointer 序列化存盘，塞一张 base64 图片会让检查点库迅速膨胀。
#      正确做法：进图之前先识别，图只留下文本摘要。
#   2. **失败不阻断对话**。识图挂了（额度、超时、格式不对）就当作"没传图片"，
#      继续用文字回答，并如实告诉用户"图片没识别成功"。
#      否则用户会因为一张图彻底问不了问题。
#   3. **模型名可配置**。实测同一账号下 qwen3-vl-plus 报 403 而
#      qwen3.8-omni-flash 可用，写死模型等于把项目绑死在某个账号上。

import base64
import binascii

from langchain_core.messages import HumanMessage

from config.logger import logger
from config.settings import Settings

settings = Settings()

# 提示词要点：
#   · 要求"只描述看到的东西"，不猜型号、不编故障原因 —— 幻觉从这里就掐掉
#   · 明确输出为一段可被后续检索/生成利用的短描述
VISION_PROMPT = (
    "你是客服系统的图片识别助手。请客观描述这张图片：\n"
    "1) 画的是什么（设备、配件、界面截图还是包装）；\n"
    "2) 如果图片里有文字、数字、错误码、指示灯颜色，请**原样抄下来**；\n"
    "3) 如果能看出明显异常（如卡住、破损、积水），指出来。\n"
    "只描述你真正看到的内容，不要猜测型号，不要给维修建议。"
    "用中文回答，控制在 120 字以内。"
)

# 允许的图片类型（data URL 前缀）
_ALLOWED_PREFIXES = ("data:image/png;", "data:image/jpeg;", "data:image/jpg;", "data:image/webp;")


class VisionResult:
    """识图结果：成功与否 + 文本描述 + 用量"""

    def __init__(self, ok: bool, description: str = "", error: str = "",
                 tokens_in: int = 0, tokens_out: int = 0):
        self.ok = ok
        self.description = description
        self.error = error
        self.tokens_in = tokens_in
        self.tokens_out = tokens_out

    def as_event(self) -> dict:
        return {
            "event": "image_recognized",
            "ok": self.ok,
            "description": self.description,
            "error": self.error,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
        }


def _decode_size(data_url: str) -> int:
    """估算图片原始字节数（data URL 里 base64 之后的长度 * 3/4）"""
    _, _, b64 = data_url.partition(",")
    return len(b64) * 3 // 4


def validate_image(data_url: str) -> str:
    """校验前端传来的 data URL，返回错误信息（空串 = 合法）

    为什么要校验而不是直接透传：
      这是用户可控的输入，会进到第三方模型的请求体里。
      不限制类型和大小，等于把"任意大文件 + 任意 MIME"交给上游。
    """
    if not data_url.startswith("data:"):
        return "图片格式不正确（需要 data URL）"
    if not data_url.startswith(_ALLOWED_PREFIXES):
        return "只支持 PNG / JPEG / WebP 图片"
    if _decode_size(data_url) > settings.vision_max_bytes:
        return f"图片太大，请压缩到 {settings.vision_max_bytes // (1024 * 1024)}MB 以内"
    _, _, b64 = data_url.partition(",")
    try:
        base64.b64decode(b64[:64] + "=" * ((4 - len(b64[:64]) % 4) % 4), validate=False)
    except (binascii.Error, ValueError):
        return "图片数据损坏，请重新上传"
    return ""


def _extract_text(response) -> str:
    """从模型响应里取正文

    为什么要这么绕：多模态/推理型模型的返回结构有好几种形态 ——
      · content 是字符串（最常见）
      · content 是内容块列表（[{"type":"text","text":"..."}]）
      · content 为空，正文在 additional_kwargs["reasoning_content"] 里
    实测 qwen3.8-omni-flash 在没关思考时给出的就是第三种。
    三种都兜住，换模型时才不会莫名其妙"识别不出东西"。
    """
    content = getattr(response, "content", "")
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(block.get("text") or "")
            else:
                parts.append(str(block))
        content = "".join(parts)

    text = (content or "").strip()
    if text:
        return text

    extra = getattr(response, "additional_kwargs", None) or {}
    for key in ("reasoning_content", "reasoning"):
        value = extra.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def describe_image(data_url: str) -> VisionResult:
    """调用视觉模型，把图片转成一段文字描述

    任何失败都返回 ok=False 的 VisionResult，**不抛异常**：
    调用方（Agent 服务）据此决定继续还是提示用户，而不是让整轮对话挂掉。
    """
    if not settings.vision_enabled:
        return VisionResult(False, error="当前未开启图片识别")

    problem = validate_image(data_url)
    if problem:
        return VisionResult(False, error=problem)

    try:
        from factory.model_factory import get_vision_model

        model = get_vision_model()
        message = HumanMessage(content=[
            {"type": "text", "text": VISION_PROMPT},
            {"type": "image_url", "image_url": {"url": data_url}},
        ])
        response = model.invoke([message])
        text = _extract_text(response)
        usage = getattr(response, "usage_metadata", None) or {}
        tokens_in = int(usage.get("input_tokens") or 0)
        tokens_out = int(usage.get("output_tokens") or 0)

        if not text:
            return VisionResult(False, error="模型没有返回识别结果")
        logger.info(f"[vision] 识图成功：{text[:60]}…（{tokens_in}/{tokens_out} tokens）")
        return VisionResult(True, description=text, tokens_in=tokens_in, tokens_out=tokens_out)

    except Exception as e:
        # 常见原因：模型没有额度（403）、模型名写错（400）、网络超时
        reason = str(e)
        if "Free quota exhausted" in reason or "403" in reason:
            reason = f"识图模型 {settings.vision_model_name} 额度不可用（{reason[:80]}）"
        logger.warning(f"[vision] 识图失败（不影响文字回答）：{reason[:200]}")
        return VisionResult(False, error=reason[:200])
