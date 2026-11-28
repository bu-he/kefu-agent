# tests/test_reranker.py —— 重排器契约测试
#
# 为什么专门测这个：
#   项目的拒答机制依赖"重排器必须在 metadata 里写 relevance_score（0~1）"这条契约。
#   本地重排器最初用的是 langchain_classic 的 CrossEncoderReranker，
#   它**不写这个字段** → 阈值判定被静默跳过 → 不可答的问题被放行给模型去编。
#   这种"不报错但安全兜底没了"的问题，只能靠测试钉住。
#
# 注意：本地重排依赖 sentence-transformers + torch（约 2GB，默认不装）。
#   所以这里用**桩 cross-encoder** 测接线逻辑，不加载真模型 ——
#   测的是"我们这层的契约"，不是"模型准不准"。

import math

import pytest
from langchain_core.documents import Document

from config.settings import Settings
from factory.reranker_factory import (
    LocalCrossEncoderReranker,
    _sigmoid,
    _to_float,
    create_reranker,
)


class StubCrossEncoder:
    """假 cross-encoder：只实现 score()，返回预设的原始 logits"""

    def __init__(self, logits):
        self.logits = logits
        self.calls = []

    def score(self, pairs):
        self.calls.append(pairs)
        return list(self.logits)


class PredictOnlyCrossEncoder:
    """只实现 predict() 的版本，验证兼容分支"""

    def __init__(self, logits):
        self.logits = logits

    def predict(self, pairs):
        return list(self.logits)


class NumpyLikeScalar:
    """模拟 numpy.float32：有 .item()"""

    def __init__(self, value):
        self._value = value

    def item(self):
        return self._value


def make_docs(n):
    return [
        Document(page_content=f"文档内容{i}", metadata={"chunk_id": f"c{i}", "file_name": "a.txt"})
        for i in range(n)
    ]


class TestSigmoid:
    def test_零点映射到一半(self):
        assert abs(_sigmoid(0.0) - 0.5) < 1e-9

    def test_值域在0到1之间(self):
        # 极端输入会在浮点精度下饱和到 0 或 1，这是正常现象（sigmoid(50)≈1）
        for x in (-50, -5, -0.3, 0, 0.3, 5, 50):
            v = _sigmoid(x)
            assert 0.0 <= v <= 1.0, f"sigmoid({x})={v} 越界"
        # 温和区间（logits 常见范围）应严格落在内部，不饱和
        for x in (-5, -1, 0, 1, 5):
            assert 0.0 < _sigmoid(x) < 1.0, f"sigmoid({x}) 意外饱和"

    def test_单调递增(self):
        assert _sigmoid(-2) < _sigmoid(0) < _sigmoid(2)

    def test_和标准公式一致(self):
        for x in (-3.5, -1, 0, 1, 3.5):
            assert abs(_sigmoid(x) - 1 / (1 + math.exp(-x))) < 1e-9


class TestToFloat:
    def test_普通数字(self):
        assert _to_float(1.5) == 1.5

    def test_numpy标量(self):
        assert _to_float(NumpyLikeScalar(2.5)) == 2.5

    def test_单元素列表(self):
        assert _to_float([3.5]) == 3.5

    def test_空列表兜底(self):
        assert _to_float([]) == 0.0


class TestLocalRerankerContract:
    """核心契约：必须写 relevance_score，且值域 (0,1)"""

    def test_每个文档都带分数(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([0.1, 0.9, 0.5]), top_n=3
        )
        result = reranker.compress_documents(make_docs(3), "query")

        assert len(result) == 3
        for doc in result:
            score = doc.metadata.get("relevance_score")
            assert isinstance(score, float)
            assert 0.0 < score < 1.0

    def test_按分数降序排列(self):
        # 原始 logits 故意乱序：-1, 3, 0 → sigmoid 后 0.27, 0.95, 0.5
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([-1.0, 3.0, 0.0]), top_n=3
        )
        result = reranker.compress_documents(make_docs(3), "query")
        scores = [d.metadata["relevance_score"] for d in result]
        assert scores == sorted(scores, reverse=True)
        # 最高分那条应该来自 logits=3（即文档1）
        assert result[0].metadata["chunk_id"] == "c1"

    def test_尊重top_n(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([0.1, 0.2, 0.3, 0.4]), top_n=2
        )
        result = reranker.compress_documents(make_docs(4), "query")
        assert len(result) == 2

    def test_保留原有metadata(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([1.0]), top_n=1
        )
        result = reranker.compress_documents(make_docs(1), "query")
        assert result[0].metadata["chunk_id"] == "c0"
        assert result[0].metadata["file_name"] == "a.txt"
        assert "relevance_score" in result[0].metadata

    def test_空输入返回空列表(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([]), top_n=3
        )
        assert reranker.compress_documents([], "query") == []

    def test_关闭归一化时保留原始分数(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([2.5, -1.0]), top_n=2, normalize="off"
        )
        result = reranker.compress_documents(make_docs(2), "query")
        assert result[0].metadata["relevance_score"] == 2.5
        assert result[1].metadata["relevance_score"] == -1.0

    def test_分数个数不匹配要报错(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([0.5]), top_n=3
        )
        with pytest.raises(RuntimeError):
            reranker.compress_documents(make_docs(3), "query")

    def test_兼容只有predict的编码器(self):
        # 用 3.0（超出 0~1）让它走 sigmoid 分支，验证方法名兼容 + 归一化
        reranker = LocalCrossEncoderReranker(
            cross_encoder=PredictOnlyCrossEncoder([3.0]), top_n=1
        )
        result = reranker.compress_documents(make_docs(1), "query")
        assert result[0].metadata["relevance_score"] == pytest.approx(_sigmoid(3.0))

    def test_兼容numpy标量分数(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([NumpyLikeScalar(3.0)]), top_n=1
        )
        result = reranker.compress_documents(make_docs(1), "query")
        assert result[0].metadata["relevance_score"] == pytest.approx(_sigmoid(3.0))

    def test_传参是query文档对(self):
        stub = StubCrossEncoder([0.5])
        reranker = LocalCrossEncoderReranker(cross_encoder=stub, top_n=1)
        reranker.compress_documents(make_docs(1), "我的问题")
        assert stub.calls[0] == [["我的问题", "文档内容0"]]


class TestNormalizeMode:
    """normalize=auto/on/off 的行为

    背景（实测）：sentence-transformers 对单标签 cross-encoder **默认已经 sigmoid**，
    所以 HuggingFaceCrossEncoder 返回的本来就是 0~1（可答 0.996 / 不可答 0.009）。
    再套一层 sigmoid 会压成 0.730 / 0.502，把干净的分离毁掉。
    所以默认必须是 auto，而不是无脑 sigmoid。
    """

    def test_auto_分数已在0到1内则不再变换(self):
        # 模拟"模型已经输出概率"的情况
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([0.996, 0.009]), top_n=2, normalize="auto"
        )
        result = reranker.compress_documents(make_docs(2), "query")
        scores = [d.metadata["relevance_score"] for d in result]
        assert scores == pytest.approx([0.996, 0.009]), "auto 不应二次压缩概率值"

    def test_auto_出现原始logits才sigmoid(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([5.0, -5.0]), top_n=2, normalize="auto"
        )
        result = reranker.compress_documents(make_docs(2), "query")
        scores = [d.metadata["relevance_score"] for d in result]
        assert scores[0] == pytest.approx(_sigmoid(5.0))
        assert scores[1] == pytest.approx(_sigmoid(-5.0))

    def test_on_强制sigmoid(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([0.5]), top_n=1, normalize="on"
        )
        result = reranker.compress_documents(make_docs(1), "query")
        assert result[0].metadata["relevance_score"] == pytest.approx(_sigmoid(0.5))

    def test_off_强制不变换(self):
        reranker = LocalCrossEncoderReranker(
            cross_encoder=StubCrossEncoder([0.5]), top_n=1, normalize="off"
        )
        result = reranker.compress_documents(make_docs(1), "query")
        assert result[0].metadata["relevance_score"] == pytest.approx(0.5)


class TestThresholdSelection:
    """阈值必须跟着重排器走，不能混用两套尺度"""

    def test_api模式用api阈值(self):
        settings = Settings(reranker_type="api")
        assert settings.threshold() == settings.relevance_threshold
        assert settings.threshold(retry=True) == settings.relevance_threshold_retry

    def test_local模式用local阈值(self):
        settings = Settings(reranker_type="local")
        assert settings.threshold() == settings.relevance_threshold_local
        assert settings.threshold(retry=True) == settings.relevance_threshold_retry_local

    def test_两套阈值不相等_说明确实分开配置了(self):
        settings = Settings()
        assert settings.relevance_threshold != settings.relevance_threshold_local


class TestCreateReranker:
    def test_非法类型报错(self):
        import factory.reranker_factory as rf
        original = rf.setting.reranker_type
        try:
            rf.setting.reranker_type = "bogus"
            with pytest.raises(ValueError, match="不支持的重排类型"):
                create_reranker()
        finally:
            rf.setting.reranker_type = original

    def test_本地依赖缺失时给出可操作的报错(self):
        """没装 torch/sentence-transformers 时，报错要说清怎么装、或怎么切回 api"""
        import factory.reranker_factory as rf
        original = rf.setting.reranker_type
        try:
            rf.setting.reranker_type = "local"
            try:
                create_reranker()
            except ImportError as e:
                msg = str(e)
                assert "sentence-transformers" in msg
                assert "RERANKER_TYPE" in msg or "reranker_type" in msg
            except Exception:
                # 环境里恰好装了 torch，那这条测试就没意义，跳过
                pytest.skip("当前环境已安装本地重排依赖，跳过缺失分支测试")
        finally:
            rf.setting.reranker_type = original
