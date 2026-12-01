#!/usr/bin/env python3
"""仓库规则检查：把 AGENTS.md「必须遵守」里能机器判定的条款变成 CI 检查。

1. 除文档外禁止中文文件名（docs/ 目录与 .md 文件除外）
2. 禁止 emoji（工作台前端源码）
3. 禁止真人个人信息：邮箱只允许 RFC 2606 保留域名等占位地址

只扫描 git 跟踪的文件。
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CJK_RE = re.compile(r"[　-〿一-鿿＀-￯]")

EMOJI_SCOPES = ("services/workbench/src/",)
# 图形符号、杂项符号与装饰符号、变体选择符；HTML 实体图标（如 ⚙ ☐）也落在这些区段
EMOJI_RE = re.compile("[\U0001f000-\U0001faff☀-➿⬀-⯿️]")

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.([A-Za-z]{2,}))")
ALLOWED_EMAIL_DOMAINS = re.compile(
    r"(^|\.)(example\.(com|org|net|edu)|localhost|users\.noreply\.github\.com)$", re.IGNORECASE
)
# 非个人信息的固定地址：Git SSH 地址、需要在规则中点名的机器人账号
ALLOWED_EMAILS = {"git@github.com", "cursoragent@cursor.com"}
# 资源文件名里的 @2x.png 之类不是邮箱
NON_EMAIL_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "ico", "js", "ts", "css", "json"}
SKIP_CONTENT_SUFFIXES = (".lock", "package-lock.json")


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "-c", "core.quotepath=off", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def read_text(rel_path: str) -> str | None:
    path = ROOT / rel_path
    if not path.is_file():
        return None
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def check_cjk_filenames(files: list[str]) -> list[str]:
    return [
        f"{p}: 代码相关文件禁止使用中文文件名"
        for p in files
        if CJK_RE.search(p) and not p.startswith("docs/") and not p.endswith(".md")
    ]


def check_emoji(files: list[str]) -> list[str]:
    errors: list[str] = []
    for p in files:
        if not p.startswith(EMOJI_SCOPES):
            continue
        text = read_text(p)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            found = EMOJI_RE.findall(line)
            if found:
                errors.append(f"{p}:{lineno}: 禁止使用 emoji / 符号图标（{''.join(found)}），请改用 lucide-react")
    return errors


def check_emails(files: list[str]) -> list[str]:
    errors: list[str] = []
    for p in files:
        if p.endswith(SKIP_CONTENT_SUFFIXES):
            continue
        text = read_text(p)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            for match in EMAIL_RE.finditer(line):
                address, domain, tld = match.group(0), match.group(1), match.group(2)
                if tld.lower() in NON_EMAIL_TLDS:
                    continue
                if address.lower() in ALLOWED_EMAILS or ALLOWED_EMAIL_DOMAINS.search(domain):
                    continue
                errors.append(f"{p}:{lineno}: 疑似真实邮箱 {address}，占位请使用 @example.com")
    return errors


def main() -> int:
    files = tracked_files()
    errors = check_cjk_filenames(files) + check_emoji(files) + check_emails(files)
    if errors:
        for error in errors:
            print(error)
        print(f"\nrepo rules check failed: {len(errors)} 处问题")
        return 1
    print("repo rules check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
