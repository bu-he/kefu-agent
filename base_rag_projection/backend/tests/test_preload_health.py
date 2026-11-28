# tests/test_preload_health.py —— 预热失败必须能被看见
#
# 背景：预热跑在 daemon 线程里，线程里的异常不会让进程退出。
# 如果 /health 永远返回 ok，就会出现"服务看起来健康、实际每条请求都失败"
# —— 这是运维里最难查的一类状态（监控全绿，用户全崩）。
#
# 所以：预热结果写进 core.runtime_state，由 /health、/ready 如实反映。

import pytest

from core.runtime_state import PRELOAD


def test_正常情况下health返回ok(client, monkeypatch):
    monkeypatch.setitem(PRELOAD, "error", None)
    assert client.get("/health").json() == {"status": "ok"}


def test_预热失败时health返回503并带原因(client, monkeypatch):
    monkeypatch.setitem(PRELOAD, "error", "RuntimeError: 检查点不可用")
    resp = client.get("/health")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "error"
    assert "检查点" in body["detail"]


def test_图没编译好时ready不算就绪(client, monkeypatch):
    monkeypatch.setitem(PRELOAD, "error", None)
    monkeypatch.setitem(PRELOAD, "ready", False)
    resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.json()["status"] == "loading"


def test_预热失败时ready也返回503(client, monkeypatch):
    monkeypatch.setitem(PRELOAD, "error", "ValueError: 模型名不支持")
    resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.json()["status"] == "error"


def test_探针是async的_不占线程池():
    """一条"决策测试"：锁住"探针不能占线程池"这个设计

    为什么值得测：对话接口是同步的，每个流式会话会占住一个工作线程（默认 40 个）。
    如果探针写成普通的 `def`，线程池被打满时探针也会排队 → Docker/K8s 误判 → 重启容器。
    改成 `async def` 后它直接在事件循环里跑，不抢线程。

    这条测试不是测行为，是测**实现约束**：谁把它改回 `def`，这里就会红。
    """
    import inspect

    from api.router import health as health_mod

    assert inspect.iscoroutinefunction(health_mod.health)
    assert inspect.iscoroutinefunction(health_mod.ready)
