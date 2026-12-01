"""锁住 skill_service 里 ORM 对象与 manifest 字典的命名边界。

技能 ORM 变量 `skill` 曾被函数内的 `skill = manifest.get("skill", {})` 遮蔽。赋值之后所有
`skill.slug` / `skill.id` 全部炸成 `'dict' object has no attribute 'slug'`，
技能安装、刷新、更新、遗忘几条路径一起挂掉。manifest 字典一律叫
`skill_manifest`，这里用 AST 守住，别再被下一次批量重命名撞回来。
"""

from __future__ import annotations

import ast
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1] / "app" / "services" / "skill_service.py"

# ORM 对象在这些函数里用的名字，不能被 manifest 字典盖掉。
ORM_NAMES = {"skill", "instance", "ig"}


def _manifest_dict_targets(tree: ast.AST) -> list[tuple[str, int]]:
    """找出所有 `X = <expr>.get("skill", ...)` 里的目标名。"""
    hits: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        value = node.value if isinstance(node, ast.Assign) else None
        if isinstance(value, ast.IfExp):
            value = value.body
        if not isinstance(value, ast.Call):
            continue
        func = value.func
        if not (isinstance(func, ast.Attribute) and func.attr == "get"):
            continue
        first = value.args[0] if value.args else None
        if not (isinstance(first, ast.Constant) and first.value == "skill"):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                hits.append((target.id, node.lineno))
    return hits


def test_manifest_skill_dict_never_shadows_orm_names():
    tree = ast.parse(SERVICE.read_text(encoding="utf-8"))
    offenders = [
        (name, lineno)
        for name, lineno in _manifest_dict_targets(tree)
        if name in ORM_NAMES
    ]
    assert not offenders, (
        "manifest 里的 skill 字典盖住了 ORM 变量名，"
        f"改叫 skill_manifest: {offenders}"
    )


def test_manifest_dict_assignments_exist():
    # 上面那条断言在「一条都没找到」时也会通过，这里确保检查真的有东西可查。
    assert _manifest_dict_targets(ast.parse(SERVICE.read_text(encoding="utf-8")))
