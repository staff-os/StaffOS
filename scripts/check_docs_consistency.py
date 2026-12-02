#!/usr/bin/env python3
"""文档一致性检查。

1. README 中的 GitHub Releases 链接指向正确仓库。
2. 规则文档、工具入口和技能说明里引用的仓库路径必须真实存在，
   防止规则引用已删除或从未存在的文件（规则漂移）。

只检查代码块之外的内容：围栏代码块里通常是示例，不代表仓库真实结构。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_RELEASE_URL = "https://github.com/staff-os/StaffOS/releases"

# 被检查的规则文档；路径相对仓库根目录
RULE_DOC_GLOBS = (
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    "CONTRIBUTING.md",
    "README.md",
    "README.zh-CN.md",
    "docs/README.md",
    "docs/engineering/*.md",
    ".agents/skills/*/SKILL.md",
    ".github/instructions/*.md",
    "services/*/AGENTS.md",
    "bridges/AGENTS.md",
    "plugins/AGENTS.md",
    "e2e/AGENTS.md",
    "services/*/CLAUDE.md",
    "services/*/GEMINI.md",
    "services/backend/app/data/builtin_skills/README.md",
)

FENCE_RE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
INSTRUCTION_IMPORT_RE = re.compile(r"^\s*@([^\s]+\.md)\s*$")
# 行内代码里的路径只认这些字符；含空格、通配符、占位符的视为示例或命令
PATH_TOKEN_RE = re.compile(r"^[\w.\-/一-鿿]+$")
PLACEHOLDER_MARKERS = ("xxx", "...", "<", ">", "{", "}", "*", "$")
LINE_SUFFIX_RE = re.compile(r":\d+(-\d+)?$")


def check_release_links() -> list[str]:
    errors: list[str] = []
    for rel_path in ("README.md", "README.zh-CN.md"):
        content = (ROOT / rel_path).read_text(encoding="utf-8")
        if EXPECTED_RELEASE_URL not in content:
            errors.append(f"{rel_path}: GitHub Releases 链接不是 {EXPECTED_RELEASE_URL}")
    return errors


def iter_rule_docs() -> list[Path]:
    docs: set[Path] = set()
    for pattern in RULE_DOC_GLOBS:
        docs.update(p for p in ROOT.glob(pattern) if p.is_file())
    return sorted(docs)


def iter_prose_lines(text: str):
    """逐行产出围栏代码块之外的内容，附带 1 起始的行号。"""
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            yield lineno, line


def top_level_names() -> set[str]:
    return {p.name for p in ROOT.iterdir()}


def normalize(token: str) -> str:
    token = token.split("#", 1)[0]
    token = LINE_SUFFIX_RE.sub("", token)
    return token.rstrip("/")


def looks_like_repo_path(token: str, roots: set[str]) -> bool:
    if "/" not in token or token.startswith(("/", "./", "../", "~")):
        return False
    if any(marker in token for marker in PLACEHOLDER_MARKERS):
        return False
    if not PATH_TOKEN_RE.match(token):
        return False
    return token.split("/", 1)[0] in roots


def check_rule_doc_paths() -> list[str]:
    errors: list[str] = []
    roots = top_level_names()
    for doc in iter_rule_docs():
        rel_doc = doc.relative_to(ROOT).as_posix()
        for lineno, line in iter_prose_lines(doc.read_text(encoding="utf-8")):
            if doc.name in {"CLAUDE.md", "GEMINI.md"}:
                imported = INSTRUCTION_IMPORT_RE.fullmatch(line)
                if imported and not (doc.parent / imported[1]).is_file():
                    errors.append(f"{rel_doc}:{lineno}: 导入的规则文件不存在: {imported[1]}")
            # 行内代码：按仓库根目录解析
            for raw in INLINE_CODE_RE.findall(line):
                token = normalize(raw.strip())
                if looks_like_repo_path(token, roots) and not (ROOT / token).exists():
                    errors.append(f"{rel_doc}:{lineno}: 引用的路径不存在: {token}")
            # Markdown 链接：按文档所在目录解析
            for raw in MD_LINK_RE.findall(line):
                if re.match(r"^[a-z][a-z0-9+.-]*:", raw, re.IGNORECASE) or raw.startswith("#"):
                    continue
                target = normalize(raw)
                if target and not (doc.parent / target).exists():
                    errors.append(f"{rel_doc}:{lineno}: 链接目标不存在: {raw}")
    return errors


def main() -> int:
    errors = check_release_links() + check_rule_doc_paths()
    if errors:
        for error in errors:
            print(error)
        return 1
    print("docs consistency check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
