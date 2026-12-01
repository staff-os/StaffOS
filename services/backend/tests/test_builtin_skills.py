import json
from pathlib import Path

from app.startup.builtin_skills import (
    _dir_fingerprint,
    load_builtin_skill_specs,
)

_BUILTIN_DIR = Path("app/data/builtin_skills")


def _load() -> dict:
    return {spec.slug: spec for spec in load_builtin_skill_specs(_BUILTIN_DIR)}


def test_all_catalog_slugs_loaded():
    catalog = json.loads((_BUILTIN_DIR / "catalog.json").read_text(encoding="utf-8"))
    specs = _load()

    assert set(specs) == {row["slug"] for row in catalog}


def test_manifest_points_at_source_dir_instead_of_embedding_files():
    """文件在安装时从磁盘整目录拷贝，DB 里只留指针，不再塞内容。"""
    pdf = _load()["minimax-pdf"]
    skill = pdf.manifest["skill"]

    assert skill["source_dir"] == "minimax-pdf"
    assert "files" not in skill


def test_skill_content_kept_for_downstream_frontmatter_checks():
    """下游 _validate_skill_metadata 直接读 content 校验 frontmatter，不能省。"""
    content = _load()["minimax-pdf"].manifest["skill"]["content"]

    assert content.lstrip().startswith("---")


def test_manifest_stays_small():
    """manifest 只存元数据。塞进文件内容会让 minimax-docx 单行涨到 MB 级。"""
    for slug, spec in _load().items():
        size = len(json.dumps(spec.manifest, ensure_ascii=False))
        assert size < 200_000, f"{slug} 的 manifest 异常大（{size} 字节），可能又把文件内容塞进去了"


def test_recorded_file_count_matches_disk():
    for slug, spec in _load().items():
        actual = sum(1 for p in (_BUILTIN_DIR / slug).rglob("*") if p.is_file())
        assert spec.manifest["_builtin"]["file_count"] == actual


def test_fingerprint_is_reproducible():
    """checksum 参与升级判定，不稳定会导致每次启动都误判升级。"""
    first, second = _load()["minimax-pdf"], _load()["minimax-pdf"]

    assert first.checksum == second.checksum
    assert first.manifest["_builtin"]["checksum"] == first.checksum


def test_fingerprint_tracks_file_content(tmp_path):
    skill = tmp_path / "demo"
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
    (skill / "scripts" / "run.sh").write_text("echo hi\n", encoding="utf-8")

    before = _dir_fingerprint(skill)
    assert _dir_fingerprint(skill) == before

    (skill / "scripts" / "run.sh").write_text("echo changed\n", encoding="utf-8")
    assert _dir_fingerprint(skill) != before


def test_fingerprint_tracks_added_file(tmp_path):
    skill = tmp_path / "demo"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")

    before = _dir_fingerprint(skill)
    (skill / "README.md").write_text("docs\n", encoding="utf-8")

    assert _dir_fingerprint(skill) != before
