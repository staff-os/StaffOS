"""内置 embedding 模型的注册表 — 平台自带、不联网、不用配的那几档。

两档，按能力从高到低：

| 模型名 | 维度 | 实现 | 什么时候用得上 |
|---|---|---|---|
| `builtin-bge-small-zh-v1.5` | 512 | `onnx_embedding` | 首选。真语义，中文专精，CPU 上 ~1ms/条 |
| `builtin-hash-v1` | 256 | `hash_embedding` | 兜底。零依赖零权重，只做词面匹配 |

为什么内置模型必须存在：

- **平台内部检索（能力画像）本来就该零配置**。`agent_capability_profile` 的设计注释
  一直写着「用平台内置本地模型生成（维度稳定、零配置）」，但实现曾落到
  `_fallback_provider` —— 拿一条 SystemLlmKey 的 base_url 去拼 `/v1/embeddings`。
  那是个对话端点，没有这条路由，于是每次都 404。装完平台、一个 embedding 模型都还
  没配的时候，分诊就是这个样子：每个 AI 员工的画像都要为这个 404 等一遍超时。
- **知识库要有个不花钱的档**。小知识库、内网离线部署、或者只是想先把东西传进去看看
  效果，不该被「先去申请一个 embedding API」挡住。

## 对用户只有一条

前端**不展示分档**。「用了 bge 还是退到了哈希袋」是部署状态，不是用户要做的选择 ——
让人在下拉里面对两个都叫「内置」的东西挑一个，除了制造困惑没有任何用处。所以
`/embedding-models/available` 只返回 `default_model()` 那一条，统一叫
`PUBLIC_LABEL`；哪一档在背后干活由权重在不在决定。

`hash_embedding` 那档因此没有独立的入口：它只在 bge 权重缺失时自动顶上。已经存了
`builtin-hash-v1` 的老知识库仍然解析得到（注册表按名字认），但新建的库拿不到这个名字。

## 降级是自动的，但模型名不是

`default_model()` 按「权重在不在」选出当前这一档，`model=None` 的调用（平台内部检索）
走它。而知识库存的是**具体模型名**，不会因为权重临时缺失就改用另一档 —— 那会让同一个
库里出现两种维度的向量。权重回来之前，那个库的向量召回会被维度过滤挡掉、退回 ILIKE，
这是对的：宁可少一路召回，也不能把两代向量混在一起比。
"""

from __future__ import annotations

from app.services.knowledge import hash_embedding, onnx_embedding


class BuiltinModel:
    """一档内置模型的元信息 + 实现入口。"""

    __slots__ = ("name", "dim", "label", "_impl")

    def __init__(self, name: str, dim: int, label: str, impl):
        self.name = name
        self.dim = dim
        self.label = label
        self._impl = impl

    def available(self) -> bool:
        checker = getattr(self._impl, "available", None)
        return checker() if checker else True

    def embed(self, text: str) -> list[float]:
        return self._impl.embed(text)

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        return self._impl.embed_many(texts)


_ONNX = BuiltinModel(
    onnx_embedding.MODEL_NAME, onnx_embedding.DIM, onnx_embedding.LABEL, onnx_embedding,
)
_HASH = BuiltinModel(
    hash_embedding.MODEL_NAME, hash_embedding.DIM, hash_embedding.LABEL, hash_embedding,
)

# 顺序即优先级：`default_model` 取第一个可用的。
_ORDERED = (_ONNX, _HASH)
_BY_NAME = {m.name: m for m in _ORDERED}

# 哈希袋无依赖无权重，永远可用，所以「至少有一档」是有保证的 —— 调用方不必处理
# 「一档都没有」。
FALLBACK_MODEL = hash_embedding.MODEL_NAME

PUBLIC_LABEL = "系统自带（无需配置）"
"""前端下拉里内置那一条的显示名。

刻意不提具体是哪一档：用户要选的是「用平台自带的还是自己配一个」，而不是
「bge 还是哈希袋」。后者是部署状态，写进 UI 只会让人以为自己有得选。
"""


def is_builtin(model: str | None) -> bool:
    return model in _BY_NAME


def get(name: str) -> BuiltinModel | None:
    return _BY_NAME.get(name)


def default_model() -> BuiltinModel:
    """当前该用哪一档。ONNX 权重在就是它，否则哈希袋。"""
    for model in _ORDERED:
        if model.available():
            return model
    return _HASH  # 哈希袋通常在循环内返回


def available_models() -> list[BuiltinModel]:
    """所有当前可用的内置档，按优先级排序。

    这是**内部**视图（运维排查、测试）。给用户看的只有 `default_model()` 那一条，
    见模块开头「对用户只有一条」。
    """
    return [m for m in _ORDERED if m.available()]


def embed(text: str, model: str | None = None) -> list[float]:
    """按模型名编码；`model` 为空则用 `default_model()`。"""
    target = _BY_NAME.get(model) if model else None
    return (target or default_model()).embed(text)


def embed_many(texts: list[str], model: str | None = None) -> list[list[float]]:
    target = _BY_NAME.get(model) if model else None
    return (target or default_model()).embed_many(texts)
