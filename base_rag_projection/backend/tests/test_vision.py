# tests/test_vision.py —— 多模态识图：校验 + 解析 + 失败降级
#
# 这里刻意**不调用真实视觉模型**（要钱、要额度、还不稳定）。
# 测的是三件工程上容易错的事：
#   1. 用户可控输入（data URL）的校验
#   2. 不同模型返回结构的解析（字符串 / 内容块 / reasoning_content）
#   3. 模型挂掉时不能把整轮对话带崩

import base64

import pytest

from modules.agent import vision as vision_module
from modules.agent.vision import _extract_text, describe_image, validate_image

# 1x1 透明 PNG
TINY_PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class TestValidateImage:
    def test_合法png通过(self):
        assert validate_image(TINY_PNG) == ""

    def test_非data_url被拒(self):
        assert "data URL" in validate_image("http://evil.example/x.png")

    def test_非图片类型被拒(self):
        assert "PNG" in validate_image("data:text/plain;base64,SGVsbG8=")

    def test_超大图片被拒(self):
        huge = "data:image/png;base64," + "A" * (7 * 1024 * 1024)
        assert "太大" in validate_image(huge)


class TestExtractText:
    class _Resp:
        def __init__(self, content, extra=None):
            self.content = content
            self.additional_kwargs = extra or {}

    def test_字符串正文(self):
        assert _extract_text(self._Resp("ERROR E3")) == "ERROR E3"

    def test_内容块列表(self):
        resp = self._Resp([{"type": "text", "text": "红灯"}, {"type": "text", "text": "E3"}])
        assert _extract_text(resp) == "红灯E3"

    def test_只有reasoning_content时兜底(self):
        # 实测 qwen3.8-omni-flash 没关思考时就是这样：content 为空
        resp = self._Resp("", {"reasoning_content": "屏幕显示 WHEEL STUCK"})
        assert "WHEEL STUCK" in _extract_text(resp)

    def test_全空返回空串(self):
        assert _extract_text(self._Resp("")) == ""


class TestDescribeImage:
    def test_成功时返回描述与用量(self, monkeypatch):
        class FakeResp:
            content = "屏幕显示 ERROR E3，轮子卡住"
            usage_metadata = {"input_tokens": 100, "output_tokens": 20}
            additional_kwargs = {}

        class FakeModel:
            def invoke(self, messages):
                return FakeResp()

        import factory.model_factory as mf
        monkeypatch.setattr(mf, "get_vision_model", lambda: FakeModel())

        result = describe_image(TINY_PNG)
        assert result.ok is True
        assert "E3" in result.description
        assert result.tokens_in == 100 and result.tokens_out == 20

    def test_模型报错时降级而不是抛异常(self, monkeypatch):
        class BoomModel:
            def invoke(self, messages):
                raise RuntimeError("Free quota exhausted")

        import factory.model_factory as mf
        monkeypatch.setattr(mf, "get_vision_model", lambda: BoomModel())

        result = describe_image(TINY_PNG)
        assert result.ok is False
        assert result.error            # 有可读原因
        assert result.description == ""

    def test_非法图片不调用模型(self, monkeypatch):
        called = {"n": 0}

        import factory.model_factory as mf

        def should_not_call():
            called["n"] += 1
            raise AssertionError("非法图片不应调用模型")

        monkeypatch.setattr(mf, "get_vision_model", should_not_call)
        result = describe_image("data:text/plain;base64,SGVsbG8=")
        assert result.ok is False
        assert called["n"] == 0

    def test_开关关闭时直接返回失败(self, monkeypatch):
        monkeypatch.setattr(vision_module.settings, "vision_enabled", False)
        result = describe_image(TINY_PNG)
        assert result.ok is False
        assert "未开启" in result.error


class TestImageHonestyInGraph:
    """识图失败时，图里不能"假装看过图"

    真实事故：用户换了一张新图问"什么情况"，识图因模型名配错而失败，
    生成节点却从会话历史里把上一轮的 "ERROR E3" 抄了出来 —— 看起来像看懂了新图。
    这类"看起来对"的错误比直接报错危险得多，所以用测试钉住。
    """

    def test_识图失败且无资料时请用户重传(self):
        from modules.graph.nodes import generate_answer

        out = generate_answer({
            "question": "什么情况",
            "intent": "qa",
            "documents": [],
            "image_note": "",
            "image_failed": True,
            "messages": [],
            "suggestion": "",
            "retry_count": 0,
            "answer": "",
        })
        # 必须明确请用户重传/描述，而不是"没查到"或者编造图片内容
        assert "重新上传" in out["answer"] or "文字描述" in out["answer"]
        assert "E3" not in out["answer"]

    def test_新状态默认没有图片(self):
        from modules.graph.state import new_state

        state = new_state("你好", [])
        assert state["image_note"] == ""
        assert state["image_failed"] is False

    def test_新状态可以标记识图失败(self):
        from modules.graph.state import new_state

        state = new_state("什么情况", [], image_note="", image_failed=True)
        assert state["image_failed"] is True
