# rag/calibrate_threshold.py —— 用真实数据标定「拒答阈值」
#
# 背景（这是这个脚本存在的唯一理由）：
#   配置里的 relevance_threshold 原来是我「拍」的 0.3。
#   实测发现：完全不相关的问题（"你们的机器人支持火星语吗"）
#   也能检索到 3 条资料、最高重排分 0.615 —— 远高于 0.3。
#   于是拒答机制形同虚设，生成节点拿着不相关资料照样编答案。
#
#   阈值不能猜，只能量。做法就是：跑一批**已知答案在知识库里**的问题，
#   和一批**已知答案不在知识库里**的问题，看两者的分数分布有没有分界线。
#
# 用法：
#     cd base_rag_projection
#     python -m rag.calibrate_threshold          # 在 backend 目录下
#     或  python backend/rag/calibrate_threshold.py
#
# 输出：
#   1. 两组问题的重排最高分原始数据
#   2. 两个分数分布的分位数对比
#   3. 一个建议阈值（取「可答组最低分」和「不可答组最高分」的中点）
#   4. 该阈值下的误拒率 / 误放率

import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND))

if sys.stdout.encoding is None or sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from config.logger import logger                      # noqa: E402
from modules.rag.retriever import get_retriever_service       # noqa: E402

# 答案确实在知识库里的问题（可答组）—— 取自项目的评测集
ANSWERABLE = [
    "扫地机器人开机后没反应，指示灯也不亮",
    "机器人怎么连不上WiFi",
    "拖地的时候不出水",
    "机器人总是撞到家具，还经常绕开没有东西的地方",
    "拖布用完怎么清洗保养",
    "水箱里结了水垢，堵住了怎么办",
    "扫地吸力变得很弱，扫不干净了",
    "充电的时候灯一闪一闪的，充不满",
    "机器人主刷不转了",
    "机器人差点从楼梯上掉下去，防掉落没反应了",
    "扫完地尘盒一股臭味，洗了还是臭",
    "APP改不了吸力和出水量",
    "瓷砖地面上机器人打滑走不动",
    "充满电用一会儿就没电了，是不是电池不行了",
    "HEPA滤网怎么保养，多久换一次",
    "边刷的毛磨短了还能接着用吗",
    "自动洗拖布的机器人日常要维护哪些地方",
    "家里130平，续航要多久才够用",
    "晚上打扫怕吵到孩子睡觉，选什么样的",
    "过敏体质，过滤系统怎么选",
]

# 答案明确不在知识库里的问题（不可答组）
UNANSWERABLE = [
    "你们的扫地机器人支持火星语吗",
    "今天北京天气怎么样",
    "帮我写一首关于春天的诗",
    "1+1等于几",
    "你们公司有多少员工",
    "给我推荐一部好看的电影",
    "明天股票会涨吗",
    "你是谁训练的",
]


def top_score(retriever, query: str):
    """返回重排最高分（**不经过阈值过滤**）；没有结果返回 None

    ★ 这里必须把阈值传到"负无穷"绕开过滤，否则会陷入循环论证：
      当前阈值会先把低分样本筛掉 → 你只看到"活下来"的分数 → 据此算出的
      新阈值又只会确认旧阈值 → 越标定越偏，永远发现不了"阈值定高了"。
      标定要看的是**原始分数分布**，不是"过闸之后剩下的"。

    用 -inf 而不是 0.0：如果关掉了 sigmoid 归一化，logits 可能是负数，
    阈值 0.0 又会把负分样本吃掉，仍然漏样本。
    """
    _, score = retriever.retrieve_with_score(query, threshold=float("-inf"))
    return score


def summarize(name: str, scores: list) -> dict:
    """打印一组分数的分布并返回分位数"""
    valid = sorted(s for s in scores if s is not None)
    missing = len(scores) - len(valid)
    print(f"\n【{name}】有效样本 {len(valid)} 条" + (f"，无结果 {missing} 条" if missing else ""))

    if not valid:
        print("  ⚠️ 全部无结果 —— 阈值定多少都会全拒答，先确认知识库已入库")
        return {"min": None, "p25": None, "median": None, "p75": None, "max": None}

    def pick(ratio):
        idx = min(int(len(valid) * ratio), len(valid) - 1)
        return valid[idx]

    stats = {
        "min": valid[0],
        "p25": pick(0.25),
        "median": pick(0.5),
        "p75": pick(0.75),
        "max": valid[-1],
    }
    for key, value in stats.items():
        print(f"    {key:>6}: {value:.4f}")
    # 原始值也打出来，方便你自己画图或判断离群点
    print("    原始分数：" + ", ".join(f"{s:.3f}" for s in valid))
    return stats


def main():
    print("=" * 70)
    print("拒答阈值标定：对比「可答组」和「不可答组」的重排分数分布")
    print("=" * 70)

    retriever = get_retriever_service()
    if retriever.compression_retriever is None:
        print("\n❌ 知识库为空，请先上传文档并完成向量化入库再跑这个脚本。")
        return

    # 标定结果是**跟重排器绑定的**，所以先把当前用的是哪个说清楚
    reranker_type = get_retriever_service().setting.reranker_type
    reranker_name = type(retriever.reranker).__name__
    print(f"\n当前重排器：{reranker_name}（reranker_type={reranker_type}）")
    print(f"当前阈值：首轮 {retriever.setting.threshold(retry=False):.2f} ｜ "
          f"重试轮 {retriever.setting.threshold(retry=True):.2f}")
    print("⚠️ 两组重排器（api / local）的分数分布不同，阈值不能混用。")

    logger.info("开始采集可答组分数…")
    answerable = [top_score(retriever, q) for q in ANSWERABLE]
    logger.info("开始采集不可答组分数…")
    unanswerable = [top_score(retriever, q) for q in UNANSWERABLE]

    a = summarize("可答组（答案在知识库）", answerable)
    u = summarize("不可答组（答案不在知识库）", unanswerable)

    print("\n" + "=" * 70)
    print("结论与建议")
    print("=" * 70)

    if a["min"] is None or u["max"] is None:
        print("样本不足，无法给出建议阈值。")
        return

    print(f"  可答组最低分：{a['min']:.4f}")
    print(f"  不可答组最高分：{u['max']:.4f}")

    # 建议写进哪个配置字段：跟重排器对应
    field = "RELEVANCE_THRESHOLD_LOCAL" if reranker_type == "local" else "RELEVANCE_THRESHOLD"
    retry_field = ("RELEVANCE_THRESHOLD_RETRY_LOCAL" if reranker_type == "local"
                   else "RELEVANCE_THRESHOLD_RETRY")

    if a["min"] > u["max"]:
        # 理想情况：两组完全分开 —— 说明重排器对「相关/不相关」区分得很好
        suggested = (a["min"] + u["max"]) / 2
        print(f"  ✅ 两组分数完全分离，可以干净地设阈值")
        print(f"  👉 建议 {field} = {suggested:.2f}")
    else:
        # 重叠：任何阈值都会有代价，必须显式选择偏向哪一边
        suggested = (a["min"] + u["max"]) / 2
        overlap = sum(1 for s in u if s is not None and s >= a["min"])
        print(f"  ⚠️ 两组分数有重叠：{overlap}/{len(UNANSWERABLE)} 个不可答问题"
              f"的分数高于可答组最低分")
        print(f"  👉 折中阈值 {field} = {suggested:.2f}")
        print("     偏严（阈值调高）：宁可信不过就转人工 → 少编答案，但会误拒一些可答问题")
        print("     偏松（阈值调低）：多答一些问题 → 但会放进来不相关的资料，容易编")

    # 评估这个建议阈值下的两类错误
    if a["min"] is not None and u["max"] is not None:
        threshold = suggested
        false_reject = sum(1 for s in answerable if s is not None and s < threshold)
        false_accept = sum(1 for s in unanswerable if s is not None and s >= threshold)
        print(f"\n  在该阈值下的表现：")
        print(f"    误拒（可答却被拒）：{false_reject}/{len(ANSWERABLE)}"
              f" = {false_reject / len(ANSWERABLE):.0%}")
        print(f"    误放（不可答却放行）：{false_accept}/{len(UNANSWERABLE)}"
              f" = {false_accept / len(UNANSWERABLE):.0%}")

    print("\n  写进 backend/.env（名字对上你当前的重排器，别写错字段）：")
    print(f"    {field}={suggested:.2f}")
    print(f"    # 重试轮建议更严一点，例如 {retry_field}≈{min(suggested + 0.15, 0.95):.2f}，"
          "或用同样方法单独标定")
    print("\n  注意：这份样本量有限（可答 "
          f"{len(ANSWERABLE)} / 不可答 {len(UNANSWERABLE)} 条）。"
          "\n  要更可靠，应该用完整评测集跑，并让「不可答组」覆盖各类离谱问题。")


if __name__ == "__main__":
    main()
