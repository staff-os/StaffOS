"""哈希袋 embedding — 内置模型的最后一档，零依赖、零权重。

**它不是一个语义模型**，别拿它跟 bge-m3 之类比。它做的是带符号哈希袋
（hashing trick）：把文本切成字/词粒度的 n-gram，各自散列到固定维度的桶里累加，
L2 归一化后用余弦相似度比较。能力约等于「加权过的词面重合度」—— 同义词、跨语言、
语序它一概不懂，但错别字、词形变化、局部改写扛得住，比 ILIKE 那种全有或全无的
子串匹配强不少。

它是**兜底的兜底**：内置的首选是 ``onnx_embedding``（bge-small-zh-v1.5，真语义），
这一档只在那边的权重文件缺失、或 onnxruntime 装不上时顶上，保证「无论如何都有向量可用」，
不至于因为一个装配问题让检索全盘退回 ILIKE。

局限要说在前面：维度只有 256，靠词面吃饭。同义改写它给不出相似度 —— 「域名备案查询」
和「网站备案号怎么查」在它眼里几乎不相关，而 bge 那一档实测能到 0.73。

确定性：散列用 ``blake2b`` 而不是内置 ``hash()``。后者带进程随机种子，重启一次全部
历史向量就对不上了。
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import Counter

# 对外暴露的模型名。知识库把它存进 ``KnowledgeBase.embedding_model``，因此它一旦发布
# 就不能改 —— 改名等于让所有存量向量失去归属。要换算法就加 ``-v2``，让两代共存。
MODEL_NAME = "builtin-hash-v1"

DIM = 256
"""向量维度。

256 是权衡：桶太少则冲突把不相关的文本拉近，太多则 pgvector 存储与距离计算的开销
白花在一堆零上 —— 哈希袋本来就极其稀疏，一段几百字的文本也只点亮几百个桶。
"""

LABEL = "内置词面模型（无需配置，不识别同义词）"
"""给前端下拉用的说明。名字里必须点破「词面」，否则用户会拿它当语义模型用。"""

# CJK 统一表意文字。中文没有空格分词，逐字 + 相邻二字才切得出有意义的粒度。
_CJK_RE = re.compile(r"[一-鿿㐀-䶿]")
# 拉丁字母、数字构成的词。标点与空白都是分隔符。
_WORD_RE = re.compile(r"[a-z0-9]+")

# 词内字符 n-gram 的长度。3 能吃住英文的复数、时态、常见拼写差异。
_CHAR_NGRAM = 3
# 短于这个长度的词不再切 n-gram：整词本身就够短，切完全是噪声。
_MIN_LEN_FOR_NGRAM = 5

# 单条文本的处理上限。哈希袋对超长文本的收益递减（桶早就饱和了），而入库时
# 是逐 chunk 调的，这个上限只在异常长的输入上生效，防它拖慢批量入库。
_MAX_CHARS = 20000


def _normalize(text: str) -> str:
    """NFKC + 小写。全角英文数字、兼容汉字在这里统一，免得同一个词散到两个桶。"""
    return unicodedata.normalize("NFKC", text or "").lower()[:_MAX_CHARS]


def _tokenize(text: str) -> list[str]:
    """切出用于散列的特征。

    中文走「字 + 相邻二字」：单字保召回，二字保区分度（「安全」和「全安」这才分得开）。
    拉丁词走「整词 + 词内 3-gram」：整词精确，n-gram 兜住词形变化。
    """
    norm = _normalize(text)
    tokens: list[str] = []

    cjk_chars = _CJK_RE.findall(norm)
    tokens.extend(cjk_chars)
    tokens.extend(
        cjk_chars[i] + cjk_chars[i + 1] for i in range(len(cjk_chars) - 1)
    )

    for word in _WORD_RE.findall(norm):
        tokens.append(word)
        if len(word) >= _MIN_LEN_FOR_NGRAM:
            tokens.extend(
                word[i:i + _CHAR_NGRAM]
                for i in range(len(word) - _CHAR_NGRAM + 1)
            )

    return tokens


def _bucket_and_sign(token: str) -> tuple[int, float]:
    """带符号哈希：桶号 + ±1。

    符号位是 hashing trick 的标准做法 —— 撞进同一个桶的两个无关特征有一半概率反号、
    互相抵消，而不是一律叠加把相似度虚高上去。
    """
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    h = int.from_bytes(digest, "big")
    return h % DIM, 1.0 if (h >> 63) & 1 else -1.0


def embed(text: str) -> list[float]:
    """把一段文本转成 ``DIM`` 维的单位向量。

    空文本、或者一个特征都切不出来的文本（纯标点）返回全零向量。全零的余弦距离没有
    意义，调用方（``_vector_scores``、KB 检索）本来就按「拿不到向量」处理。
    """
    tokens = _tokenize(text)
    if not tokens:
        return [0.0] * DIM

    vec = [0.0] * DIM
    for token, count in Counter(tokens).items():
        # sublinear tf：一个词重复 100 次不该比重复 10 次重要 10 倍。没有语料就没有
        # idf，能压住高频词的只有这一项。
        weight = 1.0 + math.log(count)
        bucket, sign = _bucket_and_sign(token)
        vec[bucket] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        # 特征全被符号位抵消掉了。罕见，但真会发生（两个特征撞同一桶且反号）。
        return [0.0] * DIM
    return [v / norm for v in vec]


def embed_many(texts: list[str]) -> list[list[float]]:
    """批量版。没有任何批处理优势，纯粹为了跟远端调用的形状对齐。"""
    return [embed(t) for t in texts]
