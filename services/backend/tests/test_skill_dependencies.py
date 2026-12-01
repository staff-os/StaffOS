"""内置技能声明的依赖必须已在 qwenpaw 镜像清单中预装。

内网环境下技能脚本里的 pip install / npm install 一定失败，所以依赖只能在
镜像构建期装好。本测试扫描技能目录里的安装声明，与镜像清单比对，防止新增
技能时漏加依赖 —— 漏了这里会红，比写文档提醒可靠。
"""

import re
from pathlib import Path

_BUILTIN_DIR = Path("app/data/builtin_skills")
_IMAGE_DIR = Path("../../artifacts/qwenpaw-image")
_PY_REQUIREMENTS = _IMAGE_DIR / "skill-python-requirements.txt"
_NPM_GLOBALS = _IMAGE_DIR / "skill-npm-globals.txt"

# 本次预装范围之外的技能，见 qwenpaw-image/README.md「不在预装范围」
_OUT_OF_SCOPE_SKILLS = {
    # npx skills 本身是联网技能包管理器，内网预装无意义
    "find-skills",
}

# 非运行必需的包：出现在提示文本或开发流程里，不影响技能正常使用
_NOT_RUNTIME_REQUIRED = {
    "clawhub",   # capability-evolver: 发布技能到 clawhub 用，非运行路径
    "skills",    # npx skills，见上
}

# 安装命令常被写进散文（"pip install failed — try: pip install X"），这些词
# 会被当成包名，需剔除。
_PROSE_NOISE = {"install", "failed", "try", "run", "manually", "or", "and", "the", "to"}

# 引号不作为终止符：包名常被写成 pip install "markitdown[pptx]"，引号在
# token 层由 _normalize 剥掉。
_PIP_RE = re.compile(r"pip3?\s+install\s+((?:--?[\w-]+\s+)*)([^\n`|&;>]+)")
_NPM_RE = re.compile(r"npm\s+(?:install|i)\s+(-g|--global)\s+([^\n`|&;>]+)")
# PEP 508 / npm 包名的保守形式，排除数字、路径、标点残渣
_PKG_NAME_RE = re.compile(r"^(?:@[a-z0-9._-]+/)?[a-z][a-z0-9._-]*$")


def _parse_manifest(path: Path) -> set[str]:
    names = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.add(_normalize(line))
    return names


def _normalize(spec: str) -> str:
    """剥掉引号、extras 与版本约束: "markitdown[pptx]" -> markitdown, foo>=1.2 -> foo

    npm scoped 包首字符的 @ 要保留（@scope/pkg），只切版本分隔的 @。
    """
    spec = spec.strip().strip("\"'").strip()
    head, sep, tail = spec.partition("/") if spec.startswith("@") else ("", "", spec)
    tail = re.split(r"[<>=!~\[]", tail, maxsplit=1)[0]
    tail = tail.split("@", 1)[0]
    return (head + sep + tail).strip().lower()


def _iter_skill_docs():
    for skill_dir in sorted(p for p in _BUILTIN_DIR.iterdir() if p.is_dir()):
        if skill_dir.name in _OUT_OF_SCOPE_SKILLS:
            continue
        for pattern in ("*.md", "scripts/*.sh", "scripts/*.py"):
            for f in skill_dir.glob(pattern):
                yield skill_dir.name, f


def _package_tokens(raw: str) -> list[str]:
    """把 `install` 后面的参数串解析成包名列表。

    包名在命令里是连续的一段，遇到第一个不像包名的 token（重定向残渣、数字、
    散文词）就停止 —— 后面跟的不再是依赖。
    """
    names = []
    for token in raw.split():
        if token.startswith("-"):
            continue
        name = _normalize(token)
        if not _PKG_NAME_RE.match(name):
            break
        if name in _PROSE_NOISE:
            break
        if name not in _NOT_RUNTIME_REQUIRED:
            names.append(name)
    return names


def _collect_declared() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """返回 (pip 声明, npm 全局声明)，均为 {包名: {声明它的技能}}。"""
    pip_decls: dict[str, set[str]] = {}
    npm_decls: dict[str, set[str]] = {}

    for skill, path in _iter_skill_docs():
        text = path.read_text(encoding="utf-8", errors="ignore")

        for flags, packages in _PIP_RE.findall(text):
            if "-r" in flags or "-e" in flags:
                continue
            for name in _package_tokens(packages):
                pip_decls.setdefault(name, set()).add(skill)

        for _, packages in _NPM_RE.findall(text):
            for name in _package_tokens(packages):
                npm_decls.setdefault(name, set()).add(skill)

    return pip_decls, npm_decls


def test_manifest_files_exist():
    assert _PY_REQUIREMENTS.is_file(), f"缺少 Python 依赖清单: {_PY_REQUIREMENTS}"
    assert _NPM_GLOBALS.is_file(), f"缺少 npm 依赖清单: {_NPM_GLOBALS}"


def test_declared_pip_packages_are_preinstalled():
    declared, _ = _collect_declared()
    manifest = _parse_manifest(_PY_REQUIREMENTS)

    missing = {pkg: skills for pkg, skills in declared.items() if pkg not in manifest}
    assert not missing, (
        "技能声明了未预装的 Python 包，内网会失败。"
        f"请加入 {_PY_REQUIREMENTS.name}，或把技能列入 _OUT_OF_SCOPE_SKILLS: "
        + ", ".join(f"{pkg}（{', '.join(sorted(s))}）" for pkg, s in sorted(missing.items()))
    )


def test_declared_npm_globals_are_preinstalled():
    _, declared = _collect_declared()
    manifest = _parse_manifest(_NPM_GLOBALS)

    missing = {pkg: skills for pkg, skills in declared.items() if pkg not in manifest}
    assert not missing, (
        "技能声明了未预装的 npm 包，内网会失败。"
        f"请加入 {_NPM_GLOBALS.name}，或把技能列入 _OUT_OF_SCOPE_SKILLS: "
        + ", ".join(f"{pkg}（{', '.join(sorted(s))}）" for pkg, s in sorted(missing.items()))
    )


def test_scan_actually_finds_declarations():
    """扫描逻辑失效时上面两个测试会假绿，这里兜底。"""
    pip_decls, npm_decls = _collect_declared()

    assert "reportlab" in pip_decls, "未扫到 minimax-pdf 的 reportlab，正则可能失效"
    assert "playwright" in npm_decls, "未扫到 minimax-pdf 的 playwright，正则可能失效"


def test_out_of_scope_skills_still_exist():
    """豁免名单指向已删除的技能时应及时清理，避免掩盖真实漏项。"""
    for slug in _OUT_OF_SCOPE_SKILLS:
        assert (_BUILTIN_DIR / slug).is_dir(), f"豁免名单里的技能已不存在，请清理: {slug}"
