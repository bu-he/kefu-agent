# rag/calibrate_retry_threshold.py —— 标定「重试轮」阈值
#
# 为什么需要单独一趟标定：
#   首轮阈值管的是"原始问题检索得准不准"；重试轮管的是"改写之后还算不算数"。
#   改写会补充同义词/领域词，这些词跟知识库文档里的高频词天然对得上，
#   于是分数被抬高 —— 实测不可答问题从 0.062 抬到 0.21~0.29（本地重排器）。
#   如果重试轮阈值定低了，等于给"答不了的问题"留了一道后门。
#
# 和 calibrate_threshold.py 的分工：
#   calibrate_threshold.py        → 首轮阈值（原始 query 的分数分布）
#   calibrate_retry_threshold.py  → 重试轮阈值（**强制改写后**的分数分布）
#
# 用法：
#   cd backend
#   python -m rag.calibrate_retry_threshold                 # 全量（本地重排约 5~10 分钟）
#   python -m rag.calibrate_retry_threshold --limit 5       # 每组只取 5 条，快速看趋势
#
# 注意：这个脚本会真实调用 LLM 做查询改写（每条问题 1 次），产生 token 费用。

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND))

if sys.stdout.encoding is None or sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from modules.graph.nodes import broaden_query                    # noqa: E402
from modules.graph.state import new_state                        # noqa: E402
from langchain_core.messages import HumanMessage         # noqa: E402
from modules.rag.calibrate_threshold import ANSWERABLE, UNANSWERABLE  # noqa: E402
from modules.rag.retriever import get_retriever_service           # noqa: E402


def score_of(retriever, query: str):
    """取最高分，**绕过阈值过滤**（理由同 calibrate_threshold）"""
    _, score = retriever.retrieve_with_score(query, threshold=float("-inf"))
    return score


def rewrite(question: str) -> str:
    """复用图里真正的改写节点，保证标定对象 == 线上实际行为"""
    state = new_state(question=question, messages=[HumanMessage(content=question)])
    return broaden_query(state)["query_hint"]


def collect(retriever, questions):
    rows = []
    for q in questions:
        first = score_of(retriever, q)
        rewritten = rewrite(q)
        retry = score_of(retriever, rewritten)
        rows.append({"q": q, "first": first, "rewritten": rewritten, "retry": retry})

        def show(v):
            return f"{v:.3f}" if isinstance(v, (int, float)) else "-"

        print(f"  {q[:22]:<24} 首轮 {show(first)} → 改写「{rewritten[:24]}」→ 重试 {show(retry)}")
    return rows


def summarize(name, rows):
    values = sorted(r["retry"] for r in rows if isinstance(r["retry"], (int, float)))
    if not values:
        print(f"\n【{name}】无有效样本")
        return {"min": None, "max": None, "values": []}
    mid = values[len(values) // 2]
    print(f"\n【{name}】min={values[0]:.3f} median={mid:.3f} max={values[-1]:.3f}")
    print("    原始：" + ", ".join(f"{v:.3f}" for v in values))
    return {"min": values[0], "max": values[-1], "values": values}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="每组只取前 N 条")
    args = parser.parse_args()

    retriever = get_retriever_service()
    if retriever.compression_retriever is None:
        print("知识库为空，请先入库。")
        return

    answerable = ANSWERABLE[: args.limit] if args.limit else ANSWERABLE
    unanswerable = UNANSWERABLE[: args.limit] if args.limit else UNANSWERABLE

    print("=" * 78)
    print(f"重试轮阈值标定 ｜ 重排器：{type(retriever.reranker).__name__}"
          f"（reranker_type={retriever.setting.reranker_type}）")
    print(f"当前配置：首轮 {retriever.setting.threshold(False):.2f} ｜ "
          f"重试轮 {retriever.setting.threshold(True):.2f}")
    print(f"样本：可答 {len(answerable)} 条 / 不可答 {len(unanswerable)} 条")
    print("=" * 78)

    print("\n[可答组] 强制改写 → 重新检索")
    a_rows = collect(retriever, answerable)
    print("\n[不可答组] 强制改写 → 重新检索")
    u_rows = collect(retriever, unanswerable)

    a = summarize("可答组·重试轮", a_rows)
    u = summarize("不可答组·重试轮", u_rows)

    print("\n" + "=" * 78)
    print("结论")
    print("=" * 78)

    if a["min"] is None or u["max"] is None:
        print("样本不足，无法给出建议。")
        return

    field = ("RELEVANCE_THRESHOLD_RETRY_LOCAL" if retriever.setting.reranker_type == "local"
             else "RELEVANCE_THRESHOLD_RETRY")

    print(f"  可答组重试轮最低分：{a['min']:.3f}")
    print(f"  不可答组重试轮最高分：{u['max']:.3f}   ← 阈值必须高于它")

    if a["min"] > u["max"]:
        valley_lo, valley_hi = u["max"], a["min"]
        suggested = round((valley_lo + valley_hi) / 2, 2)
        print(f"  ✅ 两组可分，山谷区间 {valley_lo:.3f} ~ {valley_hi:.3f}")
        print(f"  👉 建议阈值取山谷中点：{field}={suggested}")
        print("     为什么取中点而不是贴着某一侧：改写是**非确定性**的，")
        print("     同一条问题两次改写可能拿到差很多的分数，两侧都要留余量。")
    else:
        suggested = None
        print("  ⚠️ 两组重叠：改写之后，不可答的问题也能拿到比可答更高的分数。")
        print("     这说明「靠改写重试救回来」这条路本身不安全。建议：")
        print("       · 把重试轮阈值压到不可答组上界之上（宁可少救几条）")
        print("       · 或直接关闭重试（MAX_RETRY=0），检索失败就转人工")

    print("\n  候选阈值对比（代价）：")
    candidates = {round(u["max"] + 0.05, 2)}
    if suggested:
        candidates.add(suggested)
    candidates.update({round(a["min"] - 0.02, 2), 0.5})
    for t in sorted(c for c in candidates if c > 0):
        false_reject = sum(1 for v in a["values"] if v < t)
        false_accept = sum(1 for v in u["values"] if v >= t)
        mark = "  ← 建议" if suggested and abs(t - suggested) < 1e-9 else ""
        print(f"    t={t:<5} 误拒 {false_reject}/{len(a['values'])}  "
              f"误放 {false_accept}/{len(u['values'])}{mark}")

    print("\n  提醒：客服场景里「误拒=转人工」比「误放=编答案」便宜，")
    print("        所以选值时宁可偏向严格一侧。")


if __name__ == "__main__":
    main()
