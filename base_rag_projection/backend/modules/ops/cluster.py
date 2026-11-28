# ops/cluster.py —— 问题关键词聚类
#
# 要解决的事：
#   "本周 Top 5 未解决问题"不能靠人翻几十条记录去归类。
#   需要把意思相近的问题自动聚到一起，并给每个簇起个能看懂的名字。
#
# 为什么不用 embedding 聚类：
#   1. 要额外调 embedding API（花钱 + 慢），而这里的数据量很小（几十~几百条）；
#   2. **不可解释**。运营需要知道"为什么这两条被归成一类"，
#      关键词重合度能直接指给人看（"它们都在说'出水'和'堵塞'"），
#      embedding 只能给个相似度数字，运营不信。
#   3. 关键词聚类是确定性的，同样的数据每次跑出同样的结果，方便对比周报。
#
# 局限（要诚实写在文档里）：
#   · 同义词不合并："不出水"和"放不出水"可能被拆成两簇。
#     缓解办法是维护一个同义词表（_SYNONYMS），把常见说法归一化。
#   · 簇会"链式生长"：A 和 B 像、B 和 C 像，A 和 C 不像，仍可能进同一簇。
#     所以相似度阈值要偏高（默认 0.34），并且簇大小要人工复核。

import re
from collections import Counter
from dataclasses import dataclass, field

import jieba

# 停用词：这些词在任何客服问题里都会出现，对区分话题没有帮助
_STOPWORDS = {
    "怎么办", "怎么", "如何", "什么", "为什么", "多少", "多久", "可以", "能不能",
    "是不是", "有没有", "要不要", "一下", "请问", "你好", "我的", "我家", "我",
    "你", "你们", "他", "她", "它", "这个", "那个", "这些", "那些", "现在",
    "然后", "就是", "还是", "但是", "而且", "因为", "所以", "如果", "的话",
    "一个", "一直", "总是", "老是", "经常", "有点", "比较", "非常", "特别",
    "机器", "机器人", "扫地机器人", "扫拖一体机器人", "扫地机",  # 领域通用词
    "问题", "情况", "办法", "方法", "处理", "解决", "需要", "应该", "正常",
    "吗", "呢", "吧", "啊", "呀", "哦", "嗯", "了", "的", "地", "得", "着",
    "和", "与", "或", "就", "也", "都", "很", "太", "还", "再", "又", "被",
    "把", "给", "让", "对", "从", "到", "在", "是", "有", "会", "能", "要",
    # 以下是在真实问句里高频但无区分度的词（实测补的）：
    # 不补的话"水箱不出水了怎么弄"和"拖地的时候不出水"会被判成两个话题
    "怎么弄", "弄", "搞", "时候", "一次", "感觉", "好像", "出现", "使用",
    "今天", "昨天", "最近", "刚才", "灯", "东西", "一点", "有些", "什么样",
    "哪个", "哪种", "哪款", "怎么搞", "什么原因", "怎么回事",
    # 表达意愿但无区分度（"我要/想要"几乎每条投诉都有）
    "我要", "想要", "希望", "觉得", "麻烦", "帮忙", "帮", "看看", "问下", "咨询",
}

# 同义词归一化：把常见口语说法映射到统一词，缓解"同义词不合并"的问题
_SYNONYMS = {
    "不出水": "出水",
    "放不出水": "出水",
    "喷水": "出水",
    "没水": "出水",
    "漏水": "出水",
    "吸不动": "吸力",
    "吸不干净": "吸力",
    "吸力弱": "吸力",
    "没吸力": "吸力",
    "充不了电": "充电",
    "充不上电": "充电",
    "充不进电": "充电",
    "不充电": "充电",
    "连不上网": "wifi",
    "连不上wifi": "wifi",
    "断网": "wifi",
    "网络": "wifi",
    "有臭味": "异味",
    "一股味": "异味",
    "臭": "异味",
    "掉头发": "毛发",
    "缠毛": "毛发",
    "卡住": "卡顿",
    "不转": "卡顿",
}

# 纯符号 / 纯数字 / 单个英文字母没有信息量
_NOISE = re.compile(r"^[\W_\d]+$")


def normalize(text: str) -> str:
    """统一大小写、去掉标点噪音，让后面的分词更稳"""
    if not text:
        return ""
    text = text.lower()
    # 把同义说法替换成统一词（长词优先，避免"不出水"被"出水"提前吃掉）
    for src in sorted(_SYNONYMS, key=len, reverse=True):
        if src in text:
            text = text.replace(src, _SYNONYMS[src])
    return text


def tokenize(text: str) -> set[str]:
    """分词 → 去停用词 → 返回词集合"""
    text = normalize(text)
    tokens = set()
    for word in jieba.cut(text):
        word = word.strip()
        if not word or len(word) < 2:
            continue
        if word in _STOPWORDS:
            continue
        if _NOISE.match(word):
            continue
        tokens.add(word)
    return tokens


def jaccard(a: set, b: set) -> float:
    """Jaccard 相似度：交集 / 并集

    它对**长文本**合适，但对客服短问句偏严：
    "拖地不出水"（2 个词）和"水箱不出水怎么弄"（3 个词）只有一个词重合，
    Jaccard 只有 1/4=0.25，会被判成两个话题 —— 而人一眼就看出是同一件事。
    """
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def similarity(a: set, b: set) -> float:
    """重叠系数：交集 / 较小集合的大小

    为什么用它做聚类：
      短问句里词本来就少，用 Jaccard 会被"多出来的那个词"重罚。
      重叠系数只问"较小那一边有多少被覆盖了"，更贴近人的直觉：
        {拖地,出水} vs {水箱,出水} → 1/2 = 0.5（同一个话题）
        {主刷,毛发} vs {出水,水箱} → 0/2 = 0  （不同话题）

    代价：**容易链式合并**（A~B、B~C 就可能把 A 和 C 也并进来）。
      所以阈值取偏高（默认 0.5），并且簇结果需要人工复核 —— 看板只给"候选清单"，
      不自动改知识库，这是有意的。
    """
    if not a or not b:
        return 0.0
    inter = len(a & b)
    smaller = min(len(a), len(b))
    return inter / smaller if smaller else 0.0


@dataclass
class Cluster:
    """一个话题簇"""
    items: list[str] = field(default_factory=list)   # 原始问题文本
    tokens: set[str] = field(default_factory=set)    # 该簇累计的词（用于判定新成员）

    def keywords(self, top: int = 3) -> list[str]:
        """簇内高频词：最能代表这个话题的几个词"""
        counter = Counter()
        for text in self.items:
            for word in tokenize(text):
                counter[word] += 1
        # 出现次数优先，次数相同则按词长（越长越具体）
        ranked = sorted(counter.items(), key=lambda kv: (-kv[1], -len(kv[0])))
        return [w for w, _ in ranked[:top]]

    def label(self) -> str:
        kws = self.keywords(3)
        return " / ".join(kws) if kws else "其他"


def cluster_texts(texts: list[str], threshold: float = 0.5, min_size: int = 1) -> list[Cluster]:
    """贪心聚类：每条问题找一个最像的已有簇，像就加入，不像就新开一簇

    参数 threshold：重叠系数阈值。越高越严（簇更碎、更纯），越低越松（容易混在一起）。
    """
    clusters: list[Cluster] = []

    for text in texts:
        tokens = tokenize(text)
        if not tokens:
            # 分词后什么都没剩下（比如纯符号），单独成簇，避免被并进别的话题
            clusters.append(Cluster(items=[text], tokens=set()))
            continue

        best: Cluster | None = None
        best_sim = 0.0
        for cluster in clusters:
            sim = similarity(tokens, cluster.tokens)
            if sim > best_sim:
                best, best_sim = cluster, sim

        if best is not None and best_sim >= threshold:
            best.items.append(text)
            best.tokens |= tokens
        else:
            clusters.append(Cluster(items=[text], tokens=set(tokens)))

    clusters = [c for c in clusters if len(c.items) >= min_size]
    # 簇越大越靠前；同样大时，看关键词是否更具体
    clusters.sort(key=lambda c: (-len(c.items), c.label()))
    return clusters


def suggest_doc(cluster: Cluster) -> str:
    """给一个簇生成"知识库补漏建议"

    为什么用规则模板而不是让 LLM 写：
      这份清单是**给人看的待办**，需要稳定、可复现、能直接贴进需求文档。
      LLM 每次措辞都不一样，运营没法对比两周的差异。
      等清单确定下来、要写正式文档时，再让 LLM 润色更合适。
    """
    kws = cluster.keywords(3)
    topic = "、".join(kws) if kws else "该问题"
    example = cluster.items[0] if cluster.items else ""
    example = example.replace("\n", " ")[:40]
    return (
        f"建议补充「{topic}」相关文档：覆盖「{example}」这类问法，"
        f"并在 FAQ 中补充同义表达（{'、'.join(kws)}），"
        f"让用户换一种说法也能检索到。"
    )
