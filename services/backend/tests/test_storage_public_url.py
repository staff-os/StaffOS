"""storage_service.to_public_url 的单元测试。"""

from unittest.mock import patch

from app.services import storage_service


def test_relative_url_prefixed_with_portal_base_url() -> None:
    with patch.object(storage_service.settings, "PORTAL_BASE_URL", "https://portal.example.com/"):
        assert (
            storage_service.to_public_url("/api/v1/files/local/k?expires=1&sig=x")
            == "https://portal.example.com/api/v1/files/local/k?expires=1&sig=x"
        )


def test_relative_url_kept_when_base_url_unset() -> None:
    with patch.object(storage_service.settings, "PORTAL_BASE_URL", ""):
        assert storage_service.to_public_url("/api/v1/files/local/k") == "/api/v1/files/local/k"


def test_absolute_url_passthrough() -> None:
    # S3 预签名 URL 本就是绝对地址，不应被改写
    with patch.object(storage_service.settings, "PORTAL_BASE_URL", "https://portal.example.com"):
        assert (
            storage_service.to_public_url("https://s3.example.com/bucket/k?X-Amz-Signature=x")
            == "https://s3.example.com/bucket/k?X-Amz-Signature=x"
        )
