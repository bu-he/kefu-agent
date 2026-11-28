# tests/test_ops.py —— 智能运营：关键词聚类 + 看板指标
#
# 聚类算法容易"看起来能跑、结果不对"，所以这里对行为做断言：
#   · 同一件事的不同说法要能进同一簇
#   · 不同话题不能被强行合并
#   · 停用词/同义词归一化要生效

import pytest

from modules.ops.cluster import cluster_texts, jaccard, similarity, suggest_doc, tokenize


class TestTokenize:
    def test_去掉停用词和单字(self):
        tokens = tokenize("扫地机器人连不上WiFi怎么办")
        assert "怎么办" not in tokens
        assert "机器人" not in tokens        # 领域通用词，已加入停用词
        assert any(t in tokens for t in ("wifi", "连不上wifi", "连接"))

    def test_同义词归一化(self):
        # "不出水 / 放不出水 / 没水" 都应归一到"出水"
        assert "出水" in tokenize("拖地不出水")
        assert "出水" in tokenize("放不出水了")
        assert "出水" in tokenize("水箱没水")

    def test_纯符号没有有效词(self):
        assert tokenize("！！？？") == set()


class TestSimilarity:
    def test_重叠系数对短句更宽容(self):
        a = {"拖地", "出水"}
        b = {"水箱", "出水"}
        # Jaccard 只有 1/3，重叠系数是 1/2
        assert jaccard(a, b) == pytest.approx(1 / 3)
        assert similarity(a, b) == pytest.approx(0.5)

    def test_空集合(self):
        assert similarity(set(), {"a"}) == 0.0


class TestClustering:
    def test_同话题聚到一起(self):
        texts = [
            "拖地的时候不出水",
            "水箱不出水了怎么弄",
            "拖地不出水是不是堵了",
        ]
        clusters = cluster_texts(texts, threshold=0.5)
        assert len(clusters) == 1
        assert len(clusters[0].items) == 3

    def test_不同话题不会被合并(self):
        texts = [
            "拖地不出水",
            "尘盒有异味",
            "滤网多久换一次",
        ]
        clusters = cluster_texts(texts, threshold=0.5)
        assert len(clusters) == 3

    def test_簇按大小排序(self):
        texts = [
            "充电充不上",
            "电池充不进电",
            "充电没反应",
            "滤网更换",
        ]
        clusters = cluster_texts(texts, threshold=0.5)
        assert len(clusters[0].items) >= len(clusters[-1].items)

    def test_簇有关键词标签(self):
        clusters = cluster_texts(["拖地不出水", "水箱不出水"], threshold=0.5)
        label = clusters[0].label()
        assert label
        assert "出水" in label

    def test_补漏建议包含话题和示例(self):
        clusters = cluster_texts(["拖地不出水怎么办"], threshold=0.5)
        suggestion = suggest_doc(clusters[0])
        assert "建议补充" in suggestion
        assert "出水" in suggestion

    def test_空输入返回空列表(self):
        assert cluster_texts([], threshold=0.5) == []


class TestAnalytics:
    """看板指标：用测试库塞数据，验证口径"""

    def _seed(self):
        from share.db.database import TestSessionLocal
        from share.db.models import ChatSession, NoAnswerQuestion, Ticket, User
        from share.db.models import Feedback, RequestTrace
        from datetime import datetime
        from modules.auth.security import get_hash_password

        db = TestSessionLocal()
        try:
            user = User(username="ops_u1", password_hash=get_hash_password("123456789"), role="user")
            db.add(user)
            db.commit()
            db.refresh(user)
            session = ChatSession(user_id=user.id, title="s")
            db.add(session)
            db.commit()
            db.refresh(session)

            for i in range(4):
                db.add(RequestTrace(
                    trace_id=f"t{i}", session_id=session.id, user_id=user.id,
                    question="q", intent="qa" if i % 2 == 0 else "complaint",
                    retrieval_count=2, top_score=0.9, retry_count=0,
                    escalated=(i % 2 == 1), interrupted=False, ticket_id=None,
                    answer_chars=100, llm_calls=3, tokens_in=100, tokens_out=50,
                    latency_ms=1000 * (i + 1), timeline="[]",
                    created_at=datetime.now(),
                ))

            for q in ("拖地不出水", "水箱不出水", "尘盒有异味"):
                db.add(NoAnswerQuestion(user_id=user.id, session_id=session.id,
                                        question=q, created_at=datetime.now()))

            db.add(Ticket(ticket_id="TKT-T-1", user_id=user.id, session_id=session.id,
                          description="用户问题：我要投诉\n转人工原因：用户投诉",
                          category="投诉", status="pending", created_at=datetime.now()))
            db.add(Feedback(session_id=session.id, user_id=user.id, rating=1,
                            question="q", answer="a", created_at=datetime.now()))
            db.add(Feedback(session_id=session.id, user_id=user.id, rating=-1,
                            question="q", answer="a", created_at=datetime.now()))
            db.commit()
        finally:
            db.close()

    def test_overview_口径(self):
        from share.db.database import TestSessionLocal
        from modules.ops.analytics import overview

        self._seed()
        db = TestSessionLocal()
        try:
            ov = overview(db, days=7)
            assert ov["total_requests"] == 4
            assert ov["escalated"] == 2
            assert ov["escalation_rate"] == pytest.approx(0.5)
            assert ov["self_service_rate"] == pytest.approx(0.5)
            assert ov["unresolved"] == 3
            assert ov["unresolved_rate"] == pytest.approx(0.75)
            # 延迟百分位：1s,2s,3s,4s → P95 取最大值附近
            assert ov["p95_latency_ms"] >= 3000
            assert ov["tokens_in"] == 400
            # 满意度 1 好 1 差 → 50%
            assert ov["satisfaction_rate"] == pytest.approx(0.5)
        finally:
            db.close()

    def test_top_unresolved_聚类(self):
        from share.db.database import TestSessionLocal
        from modules.ops.analytics import top_unresolved

        self._seed()
        db = TestSessionLocal()
        try:
            topics = top_unresolved(db, days=7, top_n=5)
            assert topics, "应该至少聚出一个话题"
            # 出水相关应该是最多的那簇
            first = topics[0]
            assert first["count"] >= 2
            assert "出水" in first["topic"] or "出水" in "".join(first["keywords"])
        finally:
            db.close()

    def test_kb_gaps_不含投诉工单(self):
        from share.db.database import TestSessionLocal
        from modules.ops.analytics import kb_gaps

        self._seed()
        db = TestSessionLocal()
        try:
            gaps = kb_gaps(db, days=7, top_n=10)
            joined = " ".join(g["topic"] + " " + g["action"] for g in gaps)
            # 工单里的"我要投诉"不该出现在补漏清单里（那是流程问题，不是缺文档）
            assert "投诉" not in joined
        finally:
            db.close()

    def test_trend_按天聚合(self):
        from share.db.database import TestSessionLocal
        from modules.ops.analytics import trend

        self._seed()
        db = TestSessionLocal()
        try:
            points = trend(db, days=7)
            assert len(points) >= 1
            assert points[0]["requests"] == 4
        finally:
            db.close()

    def test_满意度无反馈时为None(self):
        from share.db.database import TestSessionLocal
        from modules.ops.analytics import overview

        db = TestSessionLocal()
        try:
            ov = overview(db, days=7)
            assert ov["satisfaction_rate"] is None
        finally:
            db.close()
