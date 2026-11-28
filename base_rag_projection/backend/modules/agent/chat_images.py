# agent/chat_images.py —— 对话图片的存取
#
# 为什么图片要落盘、还要单独一个模块：
#   1. 前端只把图片放在内存里，刷新就没了 —— 用户反馈"历史里只显示（含图片）"。
#   2. 存进数据库（base64）不合适：历史一加载就是几 MB，备份和查询都变慢。
#   3. 存进 data/ 也不合适：那是知识库语料的扫描目录，会被入库流程当文档处理。
#
# 所以：文件存 chat_images/{session_id}/{uuid}.{ext}，数据库只存相对路径，
# 前端通过带鉴权的 /message/image/{message_id} 取图。

import base64
import binascii
import uuid

from config.logger import logger
from config.settings import Settings

settings = Settings()

# data URL 前缀 → 扩展名（只允许这三种，和 vision.validate_image 保持一致）
_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
}


def save_chat_image(session_id: int, data_url: str) -> str | None:
    """把 data URL 存成文件，返回相对路径（如 "15/ab12.png"）

    任何失败都返回 None 并打日志：**存图失败不能阻断对话**，
    大不了这条消息在历史里不显示图片。
    """
    try:
        header, _, payload = data_url.partition(",")
        mime = header[len("data:"):].split(";")[0].lower()
        ext = _EXT.get(mime)
        if not ext:
            logger.warning(f"不认识的图片类型，跳过落盘：{mime}")
            return None

        raw = base64.b64decode(payload, validate=False)
        if not raw:
            return None
        if len(raw) > settings.vision_max_bytes:
            logger.warning(f"图片超过上限（{len(raw)} bytes），跳过落盘")
            return None

        folder = settings.chat_image_dir / str(session_id)
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{uuid.uuid4().hex}{ext}"
        (folder / name).write_bytes(raw)
        return f"{session_id}/{name}"

    except (binascii.Error, ValueError, OSError) as e:
        logger.warning(f"保存对话图片失败（不影响对话）：{e}")
        return None


def resolve_chat_image(relative_path: str):
    """把相对路径还原成绝对路径（不存在则返回 None）

    为什么要做路径校验：relative_path 来自数据库，理论上安全；
    但如果哪天被写入过奇怪的值（比如 ../../etc/passwd），
    直接拼路径就会变成任意文件读取。这里只接受"两段以内、无 .."的路径。
    """
    if not relative_path:
        return None
    parts = relative_path.replace("\\", "/").split("/")
    if len(parts) > 2 or any(p in ("", ".", "..") for p in parts):
        logger.warning(f"可疑的图片路径，拒绝访问：{relative_path}")
        return None
    path = settings.chat_image_dir.joinpath(*parts)
    return path if path.is_file() else None


def delete_session_images(session_id: int) -> None:
    """删除某会话的所有图片（会话被删时调用）"""
    import shutil

    folder = settings.chat_image_dir / str(session_id)
    try:
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
    except OSError as e:
        logger.warning(f"清理会话图片失败：{e}")
