#!/usr/bin/env python3
"""增量棘轮守卫：只拦新增，存量不阻塞。

对比基线版本与目标版本中被改动的 Python 文件，用 AST 找出每条规则的匹配，
按「规则 + 规范化代码」计数：目标版本比基线多出来的匹配才算违规。因此：

- 存量代码不受影响，只要不新增同类写法
- 纯格式调整（换行、空格、引号）不算新增：比较的是 ast.unparse 后的文本
- 在改动文件之间搬移代码（拆文件、挪函数）不算新增：计数跨文件汇总后再比较
- 确需新增时，在该语句所在行或上一行写明理由即可放行：
      # guard-ignore: <rule>[,<rule>...] -- <理由>
  理由不能为空。

用法（仓库任意目录）：
    python scripts/guards/python_guard.py --staged              # 暂存区 vs HEAD（提交前自查）
    python scripts/guards/python_guard.py --base-rev origin/main  # 工作区 vs 指定提交
    python scripts/guards/python_guard.py --base-rev HEAD^1 --head-rev HEAD  # CI：两个提交之间
    python scripts/guards/python_guard.py --list                # 列出规则

退出码：0 通过；1 发现新增违规；2 用法或 git 错误。
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass

IGNORE_RE = re.compile(r"#\s*guard-ignore:\s*(?P<rules>[\w\-]+(?:\s*,\s*[\w\-]+)*)\s*--\s*(?P<reason>\S.*)")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")

BACKEND = "services/backend/"
# 下发到 AI 员工容器运行的技能脚本，不属于后端代码（与 Ruff / mypy 的排除保持一致）
EXCLUDED = (BACKEND + "app/data/",)
DB_RECEIVERS = {"db", "session", "_db", "db_session", "async_session"}
SQL_CONSTRUCTS = {"select", "insert", "update", "delete"}
SESSION_METHODS = {
    "execute", "add", "add_all", "commit", "flush", "delete", "scalar", "scalars",
    "merge", "refresh", "get", "rollback",
}
MOCK_FACTORIES = {"Mock", "MagicMock", "AsyncMock", "NonCallableMock", "SimpleNamespace", "create_autospec"}


# ── 匹配器：输入模块 AST，产出 (节点, 规范化键) ─────────────────────────


def _callee(node: ast.Call) -> tuple[str | None, str | None]:
    """返回 (接收者名, 被调名)：foo() -> (None, 'foo')，db.add() -> ('db', 'add')。"""
    func = node.func
    if isinstance(func, ast.Name):
        return None, func.id
    if isinstance(func, ast.Attribute):
        receiver = func.value.id if isinstance(func.value, ast.Name) else None
        return receiver, func.attr
    return None, None


def _calls(tree: ast.AST) -> Iterator[ast.Call]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield node


def match_api_sql(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    for call in _calls(tree):
        receiver, name = _callee(call)
        if (receiver is None and name in SQL_CONSTRUCTS) or (
            receiver in DB_RECEIVERS and name in SESSION_METHODS
        ):
            yield call, ast.unparse(call)


def match_test_mock(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    for call in _calls(tree):
        _, name = _callee(call)
        if name in MOCK_FACTORIES:
            yield call, ast.unparse(call)


def match_physical_delete(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    for call in _calls(tree):
        receiver, name = _callee(call)
        if (receiver in DB_RECEIVERS and name == "delete") or (
            name in {"delete", "sa_delete"} and receiver in {None, "sa", "sqlalchemy"}
        ):
            yield call, ast.unparse(call)


def match_getattr(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    for call in _calls(tree):
        receiver, name = _callee(call)
        if receiver is None and name == "getattr":
            yield call, ast.unparse(call)


def _mentions_any(annotation: ast.AST | None) -> bool:
    if annotation is None:
        return False
    for node in ast.walk(annotation):
        if isinstance(node, ast.Name) and node.id == "Any":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "Any":
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(r"\bAny\b", node.value):
            return True
    return False


def match_any(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                if arg is not None and _mentions_any(arg.annotation):
                    yield arg, f"{node.name}({arg.arg}: {ast.unparse(arg.annotation)})"
            if _mentions_any(node.returns):
                yield node.returns, f"{node.name} -> {ast.unparse(node.returns)}"
        elif isinstance(node, ast.AnnAssign) and _mentions_any(node.annotation):
            yield node, f"{ast.unparse(node.target)}: {ast.unparse(node.annotation)}"


@dataclass(frozen=True)
class Rule:
    name: str
    scope: tuple[str, ...]
    message: str
    matcher: Callable[[ast.AST], Iterator[tuple[ast.AST, str]]]

    def applies_to(self, path: str) -> bool:
        return path.endswith(".py") and path.startswith(self.scope) and not path.startswith(EXCLUDED)


RULES: tuple[Rule, ...] = (
    Rule(
        "no-new-api-sql",
        (BACKEND + "app/api/",),
        "路由层新增了 SQL / Session 调用；查询与写入请放进 app/services/ 的服务函数",
        match_api_sql,
    ),
    Rule(
        "no-new-test-mock",
        (BACKEND + "tests/",),
        "新增了 Mock / SimpleNamespace 测试替身；优先用真实数据库与真实对象，外部系统边界请注明理由",
        match_test_mock,
    ),
    Rule(
        "no-new-physical-delete",
        (BACKEND + "app/",),
        "新增了物理删除；业务数据必须软删除（设置 deleted_at）",
        match_physical_delete,
    ),
    Rule(
        "no-new-getattr",
        (BACKEND + "app/",),
        "新增了 getattr 反射访问；请直接访问属性或补充类型",
        match_getattr,
    ),
    Rule(
        "no-new-any",
        (BACKEND + "app/",),
        "新增了 Any 类型注解；请写出具体类型",
        match_any,
    ),
)


# ── git 读取 ────────────────────────────────────────────────────────


class GitError(RuntimeError):
    pass


def git(*args: str) -> str:
    proc = subprocess.run(["git", "-c", "core.quotepath=off", *args], capture_output=True)
    if proc.returncode != 0:
        raise GitError(proc.stderr.decode("utf-8", errors="replace").strip() or f"git {' '.join(args)} failed")
    return proc.stdout.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class Side:
    """一侧的版本：rev 为提交号，":" 表示暂存区，None 表示工作区。"""

    rev: str | None

    def diff_args(self) -> list[str]:
        if self.rev is None:
            return []
        if self.rev == ":":
            return ["--cached"]
        return [self.rev]

    def read(self, path: str) -> str | None:
        try:
            if self.rev is None:
                with open(path, encoding="utf-8") as fh:
                    return fh.read()
            spec = f":{path}" if self.rev == ":" else f"{self.rev}:{path}"
            return git("show", spec)
        except (OSError, GitError, UnicodeDecodeError):
            return None


def changed_paths(base: str, target: Side) -> tuple[set[str], set[str]]:
    """返回 (基线侧被改动的文件, 目标侧被改动的文件)，重命名两侧各记一份。"""
    out = git("diff", "--name-status", "-M", base, *target.diff_args())
    old_side: set[str] = set()
    new_side: set[str] = set()
    for line in out.splitlines():
        parts = line.split("\t")
        status = parts[0][:1]
        if status == "R" and len(parts) == 3:
            old_side.add(parts[1])
            new_side.add(parts[2])
        elif status == "D":
            old_side.add(parts[1])
        elif status == "A":
            new_side.add(parts[1])
        elif len(parts) >= 2:
            old_side.add(parts[1])
            new_side.add(parts[1])
    if target.rev is None:
        # 工作区模式下 git diff 看不到未跟踪的新文件
        new_side.update(untracked_paths())
    return old_side, new_side


def untracked_paths() -> set[str]:
    return set(git("ls-files", "--others", "--exclude-standard").splitlines())


def added_lines(base: str, target: Side, path: str) -> set[int]:
    if target.rev is None and path in untracked_paths():
        source = target.read(path) or ""
        return set(range(1, source.count("\n") + 2))
    out = git("diff", "-U0", "-M", base, *target.diff_args(), "--", path)
    lines: set[int] = set()
    for line in out.splitlines():
        match = HUNK_RE.match(line)
        if match:
            start = int(match["start"])
            count = int(match["count"]) if match["count"] is not None else 1
            lines.update(range(start, start + count))
    return lines


# ── 检查 ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Hit:
    rule: str
    path: str
    line: int
    key: str


def _ignored(source_lines: list[str], node: ast.AST, rule: str) -> bool:
    start = getattr(node, "lineno", 1)
    end = getattr(node, "end_lineno", start) or start
    for lineno in range(max(start - 1, 1), end + 1):
        if lineno > len(source_lines):
            break
        match = IGNORE_RE.search(source_lines[lineno - 1])
        if match and rule in {r.strip() for r in match["rules"].split(",")}:
            return True
    return False


def collect(path: str, source: str | None, rules: tuple[Rule, ...]) -> list[Hit]:
    applicable = [r for r in rules if r.applies_to(path)]
    if not applicable or source is None:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        print(f"warning: {path} 无法解析，已跳过（语法错误由 Ruff / 测试发现）", file=sys.stderr)
        return []
    lines = source.splitlines()
    hits: list[Hit] = []
    for rule in applicable:
        for node, key in rule.matcher(tree):
            if not _ignored(lines, node, rule.name):
                hits.append(Hit(rule.name, path, getattr(node, "lineno", 1), key))
    return hits


def find_violations(base: str, target: Side, rules: tuple[Rule, ...] = RULES) -> list[Hit]:
    base_side = Side(base)
    old_paths, new_paths = changed_paths(base, target)
    old_hits = [h for p in sorted(old_paths) for h in collect(p, base_side.read(p), rules)]
    new_hits = [h for p in sorted(new_paths) for h in collect(p, target.read(p), rules)]

    old_counts = Counter((h.rule, h.key) for h in old_hits)
    by_key: dict[tuple[str, str], list[Hit]] = defaultdict(list)
    for hit in new_hits:
        by_key[(hit.rule, hit.key)].append(hit)

    added_cache: dict[str, set[int]] = {}

    def is_added(hit: Hit) -> bool:
        if hit.path not in added_cache:
            added_cache[hit.path] = added_lines(base, target, hit.path)
        return hit.line in added_cache[hit.path]

    violations: list[Hit] = []
    for key, hits in by_key.items():
        excess = len(hits) - old_counts.get(key, 0)
        if excess <= 0:
            continue
        # 多出来的几处优先归到本次新增的行上，定位更准确
        ranked = sorted(hits, key=lambda h: (not is_added(h), h.path, h.line))
        violations.extend(ranked[:excess])
    return sorted(violations, key=lambda h: (h.path, h.line, h.rule))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="增量棘轮守卫：只拦新增")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="比较暂存区与 HEAD")
    mode.add_argument("--base-rev", help="基线提交（默认目标为工作区）")
    parser.add_argument("--head-rev", help="目标提交（配合 --base-rev，用于 CI）")
    parser.add_argument("--rule", action="append", help="只运行指定规则，可重复")
    parser.add_argument("--list", action="store_true", help="列出全部规则")
    args = parser.parse_args(argv)

    if args.list:
        for rule in RULES:
            print(f"{rule.name:24} {', '.join(rule.scope)}\n{'':24} {rule.message}")
        return 0
    if not args.staged and not args.base_rev:
        parser.print_usage(sys.stderr)
        print("error: 需要 --staged 或 --base-rev", file=sys.stderr)
        return 2
    if args.head_rev and not args.base_rev:
        print("error: --head-rev 需要配合 --base-rev", file=sys.stderr)
        return 2

    rules = RULES
    if args.rule:
        unknown = set(args.rule) - {r.name for r in RULES}
        if unknown:
            print(f"error: 未知规则 {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        rules = tuple(r for r in RULES if r.name in args.rule)

    try:
        os.chdir(git("rev-parse", "--show-toplevel").strip())
        if args.staged:
            base, target = "HEAD", Side(":")
        else:
            base, target = args.base_rev, Side(args.head_rev)
            git("rev-parse", "--verify", f"{base}^{{commit}}")
        violations = find_violations(base, target, rules)
    except GitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not violations:
        print(f"guards passed ({len(rules)} rules)")
        return 0
    messages = {r.name: r.message for r in RULES}
    for hit in violations:
        print(f"{hit.path}:{hit.line}: [{hit.rule}] {messages[hit.rule]}\n    {hit.key[:160]}")
    print(
        f"\n{len(violations)} 处新增违规。确需保留时在该行或上一行注明理由：\n"
        "    # guard-ignore: <rule> -- <理由>"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
