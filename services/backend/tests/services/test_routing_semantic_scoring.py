"""消息路由的语义排序：优先读能力画像，画像缺失时回落 NodeCard。"""

from app.services.runtime.messaging.delivery_plan import DeliveryTarget
from app.services.runtime.messaging.middlewares import routing


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeDb:
    """按调用顺序回放结果集：先画像查询，再 NodeCard 查询。"""

    def __init__(self, *result_sets):
        self._queue = list(result_sets)

    async def execute(self, *args, **kwargs):
        return _FakeResult(self._queue.pop(0) if self._queue else [])


def _targets(*node_ids: str) -> list[DeliveryTarget]:
    return [DeliveryTarget(node_id=n, node_type="agent") for n in node_ids]


async def test_single_target_is_returned_untouched():
    targets = _targets("a")
    assert await routing._apply_semantic_scoring(targets, "任何内容", "ws", None) is targets


async def test_empty_content_is_returned_untouched():
    targets = _targets("a", "b")
    assert await routing._apply_semantic_scoring(targets, "", "ws", None) is targets


async def test_profile_match_ranks_first():
    db = _FakeDb(
        [
            ("a", "擅长文案写作", ["写作"]),
            ("b", "擅长域名备案信息核查", ["whois", "备案"]),
        ],
        [],
    )

    got = await routing._apply_semantic_scoring(
        _targets("a", "b"), "帮我查一下这个域名的备案信息", "ws", db,
    )

    assert [t.node_id for t in got] == ["b", "a"]


async def test_falls_back_to_node_card_when_profile_missing():
    db = _FakeDb(
        [],
        [
            ("a", "文案写作助手", ["写作"]),
            ("b", "域名备案查询", ["whois"]),
        ],
    )

    got = await routing._apply_semantic_scoring(
        _targets("a", "b"), "域名备案", "ws", db,
    )

    assert [t.node_id for t in got] == ["b", "a"]


async def test_profile_wins_over_node_card_for_the_same_node():
    db = _FakeDb(
        [("a", "擅长域名备案核查", ["whois"])],
        # NodeCard 上的描述与目标无关；画像存在时不应被采用
        [("a", "闲置节点", []), ("b", "域名备案查询", [])],
    )

    got = await routing._apply_semantic_scoring(
        _targets("a", "b"), "域名备案", "ws", db,
    )

    assert [t.node_id for t in got] == ["a", "b"]


async def test_no_match_preserves_original_order():
    db = _FakeDb([], [])
    got = await routing._apply_semantic_scoring(
        _targets("a", "b", "c"), "完全无关的内容", "ws", db,
    )
    assert [t.node_id for t in got] == ["a", "b", "c"]


async def test_chinese_content_actually_reorders():
    """回归：早先按空格切词，中文消息的语义分恒为 0，排序等于没生效。"""
    db = _FakeDb(
        [
            ("a", "无关能力", []),
            ("b", "把季度数据做成报表", ["报表"]),
        ],
        [],
    )

    got = await routing._apply_semantic_scoring(
        _targets("a", "b"), "把上季度数据做成报表", "ws", db,
    )

    assert [t.node_id for t in got] == ["b", "a"]
