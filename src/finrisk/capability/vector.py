"""字符 n-gram 哈希向量通道（是"向量检索"，不是"训练出来的语义模型"）。

为什么是哈希向量而不是 embedding
-------------------------------
本项目零运行时依赖、只用标准库。真正的 embedding 需要模型权重 + 推理栈，
两者都会把"记忆召回"变成一个无法在审计里解释的分数黑箱：为什么召回这条、
为什么没召回那条，只能回答"模型觉得像"。

这里改用**特征哈希**：把文本的字符 1/2/3-gram 用 blake2b 映射到固定维度，
按带符号（±1）累加，再做 L2 归一化，用余弦相似度打分。每个 n-gram 落在
哪一维、贡献多少，可以逐条重算——它是"可复现的向量"，不是"学出来的向量"。

它能做什么
----------
- **长度归一化的整体相似度**：BM25 是"命中词项逐个加和"，长文档容易靠多个
  弱命中堆出高分；余弦按向量模长归一，长短文档之间可比。
- **对切分边界不敏感**：1-gram 与 3-gram 覆盖了字符二元组分词漏掉的一元字
  与三元片段，短查询（"营收""口径"）不至于因为分词边界而全落空。

它不能做什么（写对外材料必须原样带上）
--------------------------------------
- **不理解语义**：同义改写要靠查询侧别名表（`memory.expand_query`），不是
  靠向量。跨语言、否定句（"不含少数股东权益"）、上下位关系一律不懂。
  零共享字符的改写（"净利润" vs "net profit"）余弦恰好为 0，这是能力边界
  而不是 bug，已用测试钉住。
- **哈希碰撞客观存在**：不同 n-gram 可能落到同一维。带符号累加只降低系统性
  偏移（正碰撞与负碰撞相互抵消一部分），不能消除碰撞。
- **分数只是排序信号**：不是"相关度概率"，不能当结论依据，更不能当事实。
"""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata

CONTRACT = "hashed-ngram-vector-v1"

#: 向量维度。512 维在"几百条记忆"的量级上碰撞率可接受，且逐条重算成本极低。
DIM = 512

#: 参与的 n-gram 阶数。1-gram 兜住分词边界，3-gram 提供局部语序线索。
NGRAM = (1, 2, 3)

_SPACE = re.compile(r"\s+")


def _grams(text: str) -> list[str]:
    """归一化后按 NFKC 取字符 n-gram。**空白不参与**，否则格式差异会变成相似度。"""
    low = unicodedata.normalize("NFKC", text or "").lower()
    chars = _SPACE.sub("", low)
    if not chars:
        return []
    out: list[str] = []
    for n in NGRAM:
        if len(chars) < n:
            continue
        out.extend(chars[i:i + n] for i in range(len(chars) - n + 1))
    return out


def vectorize(text: str, *, dim: int = DIM) -> dict[int, float]:
    """返回**已 L2 归一化**的稀疏向量 `{维度: 权重}`；空文本返回 `{}`。

    词频用次线性缩放 `1 + ln(tf)`：一个词出现 50 次不该等于出现 1 次的 50 倍，
    否则长篇重复文本会把余弦拉满。
    """
    grams = _grams(text)
    if not grams:
        return {}
    counts: dict[str, int] = {}
    for g in grams:
        counts[g] = counts.get(g, 0) + 1
    vec: dict[int, float] = {}
    for g, tf in counts.items():
        digest = hashlib.blake2b(g.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if digest[4] & 1 else -1.0
        vec[idx] = vec.get(idx, 0.0) + sign * (1.0 + math.log(tf))
    norm = math.sqrt(sum(v * v for v in vec.values()))
    if norm == 0.0:
        return {}
    return {k: v / norm for k, v in vec.items()}


def cosine(a: dict[int, float], b: dict[int, float]) -> float:
    """两个**已归一化**向量的余弦；带符号哈希下取值落在 [-1, 1]。

    返回原始余弦（可为负），不裁剪成 0：负值表示"字符片段系统性相斥"，
    把它抹平会掩盖碰撞，反而不诚实。是否过滤由调用方按阈值显式决定。
    """
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = sum(w * b.get(k, 0.0) for k, w in a.items())
    return max(-1.0, min(1.0, dot))


def similarity(left: str, right: str, *, dim: int = DIM) -> float:
    """便捷函数：直接比较两段文本。仅供测试与诊断，不用于批量打分。"""
    return cosine(vectorize(left, dim=dim), vectorize(right, dim=dim))
