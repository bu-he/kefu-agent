# agent/vision_probe.py —— 查当前账号到底哪个模型能识图
#
# 为什么需要这个工具：
#   模型市场里有 178 个模型，名字很像但能力完全不同：
#     qwen-image-3.0  → 图像**生成**（文生图），不能看图
#     qwen-mt-uni     → 机器**翻译**
#     qwen-vl-*       → 视觉语言（可能没额度）
#     omni-*          → 多模态（通常可用）
#   靠猜名字的结果就是 404 / 403，而且报错信息不会告诉你"该用哪个"。
#
# 用法：
#   cd backend
#   python -m agent.vision_probe            # 用默认候选列表逐个实测
#   python -m agent.vision_probe qwen3.8-omni-flash qwen3-vl-plus
#
# 它会：自动生成一张带错误码的小图 → 逐个模型发过去 → 打印是否可用。

import base64
import json
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

if sys.stdout.encoding is None or sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from config.settings import Settings  # noqa: E402

# 硬编码的兜底候选（自动发现失败时用）
DEFAULT_CANDIDATES = [
    "qwen3.8-omni-flash",
    "qwen3-omni-flash",
    "qwen3-vl-plus",
    "qwen-vl-ocr",
]

PROMPT = "这张图左半边和右半边分别是什么颜色？只回答两个颜色，用顿号分隔。"

# 自动发现时的过滤规则
#
# 为什么要"发现"而不是写死列表：
#   模型市场里名字相似的模型能力完全不同，而且每个账号的额度也不一样。
#   写死列表会得出错误结论 —— 比如"只支持 omni 系列"，
#   实际上 vl 系列只是这个账号没额度，换个账号就能用。
_VISION_HINTS = ("vl", "omni", "vision")
_EXCLUDE_HINTS = (
    "realtime",     # 实时音视频流，接口形态不同
    "image",        # qwen-image-* 是文生图 / 图生图，不是"看图"
    "embedding",    # 向量化
    "rerank",       # 重排
    "-tts",         # 语音合成
    "-asr",         # 语音识别
)


def discover_candidates(limit: int = 12) -> list[str]:
    """从 /models 里挑出"名字看起来能看图"的模型

    注意：这只是**初筛**。名字里有 vl/omni 不代表一定支持
    OpenAI 兼容协议的 image_url 输入，也不代表有额度 —— 所以必须逐个实测。
    """
    s = Settings()
    req = urllib.request.Request(
        s.dashscope_base_url.rstrip("/") + "/models",
        headers={"Authorization": f"Bearer {s.dashscope_api_key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode())
    except Exception as e:
        print(f"（自动发现失败，改用内置候选：{type(e).__name__}）")
        return list(DEFAULT_CANDIDATES)

    ids = [m.get("id") or "" for m in data.get("data", [])]
    picked = []
    for mid in ids:
        low = mid.lower()
        if not any(h in low for h in _VISION_HINTS):
            continue
        if any(x in low for x in _EXCLUDE_HINTS):
            continue
        if mid and mid not in picked:
            picked.append(mid)
    return picked[:limit] or list(DEFAULT_CANDIDATES)


def _png(width: int, height: int, pixels: list[list[tuple[int, int, int]]]) -> bytes:
    """纯标准库生成 PNG（不依赖 Pillow）

    为什么要自己拼：为了一个探测脚本去装 Pillow 不值得，
    而"不带图的文本请求"又测不出视觉能力。
    """
    raw = b""
    for row in pixels:
        raw += b"\x00" + b"".join(struct.pack("BBB", *px) for px in row)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def make_test_image() -> tuple[str, str]:
    """生成一张"红块 + 条纹"的小图，并说明预期答案

    不写字（没有字体），但红/蓝色块足够让模型回答"红色/蓝色"，
    足以判断"这个模型到底能不能吃图"。
    """
    w, h = 64, 64
    pixels = []
    for y in range(h):
        row = []
        for x in range(w):
            if x < w // 2:
                row.append((220, 60, 60))     # 左半红
            else:
                row.append((40, 80, 200))     # 右半蓝
        pixels.append(row)
    png = _png(w, h, pixels)
    return "data:image/png;base64," + base64.b64encode(png).decode(), "左红右蓝"


def probe(model: str, data_url: str) -> tuple[bool, str]:
    s = Settings()
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }],
        "max_tokens": 60,
    }
    req = urllib.request.Request(
        s.dashscope_base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {s.dashscope_api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            body = json.loads(r.read().decode())
        msg = body["choices"][0]["message"]
        text = msg.get("content") or msg.get("reasoning_content") or ""
        return True, str(text)[:80]
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            err = json.loads(detail)["error"]
            return False, f"HTTP {e.code} {err.get('code')}: {str(err.get('message'))[:90]}"
        except Exception:
            return False, f"HTTP {e.code} {detail[:90]}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def main() -> None:
    s = Settings()
    args = sys.argv[1:]

    # --list：只列候选，不花钱
    if args and args[0] == "--list":
        cands = discover_candidates(limit=40)
        print(f"从 /models 初筛出的候选（{len(cands)} 个）：")
        for c in cands:
            print("  ·", c)
        print("\n注意：初筛只看名字，是否真能看图必须实测 → python -m agent.vision_probe")
        return

    # 不带参数 = 自动发现 + 全测；带参数 = 只测指定的
    if args:
        candidates = args
        print(f"手动指定 {len(candidates)} 个候选")
    else:
        candidates = discover_candidates()
        print(f"自动发现 {len(candidates)} 个候选（名字含 vl/omni/vision）")

    data_url, expect = make_test_image()

    print("=" * 72)
    print(f"当前配置的识图模型：{s.vision_model_name}")
    print(f"测试图预期：{expect}")
    print("=" * 72)

    first_ok = None
    for model in candidates:
        ok, detail = probe(model, data_url)
        mark = "✅" if ok else "❌"
        print(f"{mark} {model:<24} {detail}")
        if ok and first_ok is None:
            first_ok = model
        time.sleep(0.4)

    print("-" * 72)
    if first_ok:
        print(f"建议：把 backend/.env 里设为 VISION_MODEL_NAME={first_ok}")
        if first_ok != s.vision_model_name:
            print(f"⚠️ 当前配置 {s.vision_model_name} 不可用，请改。")
    else:
        print("⚠️ 候选全部不可用：可能是账号没开通任何多模态模型，或额度已用尽。")


if __name__ == "__main__":
    main()
