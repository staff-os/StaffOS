"""内置语义 embedding — bge-small-zh-v1.5 的 int8 ONNX，CPU 推理。

这是内置模型的首选档。跟 `hash_embedding` 那种词面匹配不是一个量级：实测
「域名备案查询」与「网站备案号怎么查」余弦 0.73（哈希袋给 0，词面几乎不重合），
与无关文本 0.41。512 维，int8 量化后单条约 1.5ms、批量约 1.0ms/条。

为什么是它：

- **中文**。平台的文档和人设几乎全是中文，多语言小模型在中文上普遍不如中文专精的。
- **CPU 能跑**。onnxruntime + tokenizers 合计约 25MB wheel，不引 torch。
  部署机不需要 GPU。
- **权重小**。int8 量化 23MB，构建时从 ModelScope 拉，不进版本库。

**权重不在就自动降级到哈希袋**，不抛异常、不阻断启动 —— 离线构建、镜像裁剪、
权重下载失败都会走到这里，而检索能力降级远好过服务起不来。判断入口是 `available()`。

## 权重从哪来

构建时由 `scripts/fetch_embedding_model.py` 从 ModelScope 拉到 `MODEL_DIR`，
按 `EXPECTED_SHA256` 逐个校验。那个仓库是第三方转换的（不是 BAAI 官方账号），所以
sha256 是硬要求而不是可选项 —— 它锁死的是「我们验证过的那一份文件」，上游改了内容
校验就会失败，而不是把一份没人看过的二进制悄悄装进镜像。

## 池化方式

bge 系列官方用 **CLS pooling**（取 `last_hidden_state[:, 0]`）再 L2 归一化，不是
mean pooling。用错池化不会报错，只会让相似度整体劣化 —— 这种错误很难在日志里发现，
所以 `tests/services/test_onnx_embedding.py` 用固定文本对锁住了几个相似度区间。

短查询检索时 bge-zh 官方还建议加指令前缀（「为这个句子生成表示以用于检索相关文章：」）。
这里**没有加**：加了之后 query 与 document 走的是两套编码，而平台里同一段文本既可能
作为画像入库、也可能作为目标来查（`ensure_profiles` 与 `recall_candidates` 就是这样），
两套编码会让它们对不上。统一不加，牺牲一点检索精度换取语义一致。
"""

from __future__ import annotations

import hashlib
import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

MODEL_NAME = "builtin-bge-small-zh-v1.5"
"""对外的模型名。知识库把它存进 `embedding_model`，发布后不可改 —— 改名等于让存量
向量失去归属。换权重要加新名字让两代共存。"""

DIM = 512

LABEL = "内置语义模型 bge-small-zh（中文，无需配置）"

# app/services/knowledge/onnx_embedding.py → app/data/embedding/bge-small-zh-v1.5
MODEL_DIR = Path(__file__).resolve().parents[2] / "data" / "embedding" / "bge-small-zh-v1.5"
_MODEL_FILE = MODEL_DIR / "model_qint8.onnx"
_TOKENIZER_FILE = MODEL_DIR / "tokenizer.json"

EXPECTED_SHA256 = {
    "model_qint8.onnx": "bcb1f7d6cf43a0ddf3775439da04d4eef5f0e60dcb05796ff1218e9ab9dc23c4",
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",  # gitleaks:allow 模型文件 SHA-256 校验值
}
"""下载脚本按这份清单校验。运行时**不**校验：23MB 文件每次启动都算一遍 sha256 是
白花的开销，而能改动镜像内文件的人早已经能改代码了。"""

# bge-small-zh 的上下文上限。超出部分直接截断 —— 入库前已按 chunk_size 切过，
# 真正会触顶的只有异常长的单段。
_MAX_TOKENS = 512

# 批大小。int8 CPU 推理下 32 条约 30ms，再大只会让单次调用的延迟变长而吞吐不变。
#
# 批内按最长的那条 padding，而 int8 量化下 padding **会**带来可见的数值差异：同一段
# 文本单独编码与混在批里编码，余弦约 0.99 而不是 1.0。这对检索无实质影响（相关与无关
# 的差距在 0.4 量级，0.01 的抖动改变不了排序），但它意味着「入库向量」与「查询向量」
# 不是逐位相同的 —— 别为此写 == 断言。逐条推理能消掉这个差异，代价是批量入库慢约三成，
# 不值得。
_BATCH_SIZE = 32

# 会话与分词器都是重对象（加载一次约 100ms），进程内复用。
# onnxruntime 的 InferenceSession.run 本身线程安全，锁只保护这一次性的初始化。
_lock = threading.Lock()
_session = None
_tokenizer = None
_load_failed = False


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_files() -> list[str]:
    """校验权重文件，返回问题清单（空列表表示都对）。供下载脚本与运维排查使用。"""
    problems: list[str] = []
    for name, expected in EXPECTED_SHA256.items():
        path = MODEL_DIR / name
        if not path.exists():
            problems.append(f"{name}: 文件不存在")
            continue
        actual = _file_sha256(path)
        if actual != expected:
            problems.append(f"{name}: sha256 不匹配（期望 {expected[:12]}…，实际 {actual[:12]}…）")
    return problems


def _load() -> bool:
    """加载会话与分词器。已加载或已失败过都直接返回，不重试。

    不重试是有意的：失败的原因（没装 onnxruntime、权重缺失）在进程生命周期内不会自己
    变好，每次调用都重试一遍导入只会把降级路径也拖慢。
    """
    global _session, _tokenizer, _load_failed

    if _session is not None:
        return True
    if _load_failed:
        return False

    with _lock:
        if _session is not None:
            return True
        if _load_failed:
            return False

        if not _MODEL_FILE.exists() or not _TOKENIZER_FILE.exists():
            logger.info(
                "onnx_embedding: 权重不在 %s，内置 embedding 降级到哈希袋 —— "
                "构建时应由 scripts/fetch_embedding_model.py 拉取",
                MODEL_DIR,
            )
            _load_failed = True
            return False

        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer

            # 固定单线程：后端是 asyncio 单进程多协程，推理本来就在事件循环里同步跑，
            # 让 onnxruntime 自己开线程池只会和 uvicorn 抢核，反而拖慢整体响应。
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1

            session = ort.InferenceSession(
                str(_MODEL_FILE),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            tokenizer = Tokenizer.from_file(str(_TOKENIZER_FILE))
            tokenizer.enable_truncation(max_length=_MAX_TOKENS)
            tokenizer.enable_padding()
        except Exception as exc:  # noqa: BLE001 — 内置模型不可用只降级，不阻断
            logger.warning(
                "onnx_embedding: 加载失败，内置 embedding 降级到哈希袋：%s", exc,
            )
            _load_failed = True
            return False

        _session, _tokenizer = session, tokenizer
        logger.info("onnx_embedding: %s 已加载（%s 维）", MODEL_NAME, DIM)
        return True


def available() -> bool:
    """这一档能不能用。第一次调用会真去加载，之后是内存判断。"""
    return _load()


def reset() -> None:
    """丢弃已加载的会话并允许重新尝试。给测试用。"""
    global _session, _tokenizer, _load_failed
    with _lock:
        _session = _tokenizer = None
        _load_failed = False


def _encode(texts: list[str]) -> list[list[float]]:
    """一个批次的前向 + CLS pooling + L2 归一化。"""
    import numpy as np

    encs = _tokenizer.encode_batch(texts)  # type: ignore[union-attr]
    feed = {
        "input_ids": np.array([e.ids for e in encs], dtype=np.int64),
        "attention_mask": np.array([e.attention_mask for e in encs], dtype=np.int64),
        "token_type_ids": np.array([e.type_ids for e in encs], dtype=np.int64),
    }
    hidden = _session.run(None, feed)[0]  # type: ignore[union-attr]

    cls = hidden[:, 0]  # bge 用 CLS pooling，不是 mean
    norms = np.linalg.norm(cls, axis=1, keepdims=True)
    # 全零行（理论上不会出现，除非模型退化）除以 0 会得到 nan，写进 pgvector 会让
    # 距离计算整个失效 —— 换成 1 让它保持全零，调用方按「没有向量」处理。
    norms[norms == 0] = 1.0
    return (cls / norms).astype(float).tolist()


def embed_many(texts: list[str]) -> list[list[float]]:
    """批量编码。调用前必须确认 `available()`，否则抛 RuntimeError。"""
    if not _load():
        raise RuntimeError("onnx_embedding 不可用：权重缺失或依赖未安装")
    if not texts:
        return []

    out: list[list[float]] = []
    for start in range(0, len(texts), _BATCH_SIZE):
        out.extend(_encode(texts[start:start + _BATCH_SIZE]))
    return out


def embed(text: str) -> list[float]:
    return embed_many([text])[0]
