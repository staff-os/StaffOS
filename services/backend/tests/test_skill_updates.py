"""Tests for skill update version helpers (SkillHub update check)."""

from __future__ import annotations

from app.services.skill_service import _has_newer_version, _parse_version


class TestParseVersion:
    def test_basic(self):
        assert _parse_version("1.2.3") == (1, 2, 3)

    def test_v_prefix(self):
        assert _parse_version("v1.2.10") == (1, 2, 10)

    def test_non_numeric_segments(self):
        assert _parse_version("1.0.0-beta") == (1, 0, 0)

    def test_empty(self):
        assert _parse_version("") == ()
        assert _parse_version(None) == ()


class TestHasNewerVersion:
    def test_patch_bump(self):
        assert _has_newer_version("1.2.10", "1.2.9") is True

    def test_equal(self):
        assert _has_newer_version("1.0.0", "1.0.0") is False

    def test_older_latest(self):
        assert _has_newer_version("1.0.0", "1.2.0") is False

    def test_missing_installed_is_update(self):
        assert _has_newer_version("1.0.0", None) is True

    def test_missing_latest_no_update(self):
        assert _has_newer_version(None, "1.0.0") is False

    def test_uneven_length(self):
        assert _has_newer_version("2.0", "1.9.9") is True
        assert _has_newer_version("1.0", "1.0.0") is False

    def test_non_semver_fallback(self):
        # 解析后元组相等（都为 (0,)），回退字符串不等判断
        assert _has_newer_version("beta", "alpha") is True
        assert _has_newer_version("alpha", "alpha") is False
