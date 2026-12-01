"""LDAP 目录认证服务（EE sso_ldap）。

ldap3 在函数内惰性 import，避免影响 CE 运行。
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.exceptions import BadRequestError
from app.core.security import decrypt_sensitive

logger = logging.getLogger(__name__)


def _bind_password(config: Any) -> str:
    enc = getattr(config, "bind_password_encrypted", None)
    if not enc:
        return ""
    try:
        return decrypt_sensitive(enc)
    except Exception:
        logger.exception("LDAP bind 密码解密失败")
        return ""


def test_connection(config: Any) -> None:
    """用 bind_dn 连接校验 LDAP 配置，失败抛 BadRequestError。"""
    from ldap3 import ALL, Connection, Server
    from ldap3.core.exceptions import LDAPException

    try:
        server = Server(
            config.host, port=config.port, use_ssl=config.use_ssl, get_info=ALL,
        )
        conn = Connection(
            server, user=config.bind_dn, password=_bind_password(config),
            auto_bind=True,
        )
        conn.unbind()
    except LDAPException as e:
        raise BadRequestError(
            f"LDAP 连接失败：{e}", "errors.sso.ldap_connection_failed",
        ) from e


def authenticate(config: Any, username: str, password: str) -> dict[str, str]:
    """以 LDAP 凭据认证用户，成功返回 {email, name, username}。"""
    from ldap3 import ALL, SUBTREE, Connection, Server
    from ldap3.core.exceptions import LDAPException

    if not password:
        raise BadRequestError("密码不能为空", "errors.auth.invalid_credentials")

    server = Server(
        config.host, port=config.port, use_ssl=config.use_ssl, get_info=ALL,
    )
    try:
        svc_conn = Connection(
            server, user=config.bind_dn, password=_bind_password(config),
            auto_bind=True,
        )
    except LDAPException as e:
        raise BadRequestError(
            f"LDAP 服务连接失败：{e}", "errors.sso.ldap_connection_failed",
        ) from e

    search_filter = config.user_filter.replace("{username}", username)
    attrs = [config.attr_email, config.attr_name, config.attr_username]
    try:
        svc_conn.search(
            config.base_dn, search_filter,
            search_scope=SUBTREE, attributes=attrs,
        )
    except LDAPException as e:
        svc_conn.unbind()
        raise BadRequestError(
            f"LDAP 搜索失败：{e}", "errors.sso.ldap_search_failed",
        ) from e

    if not svc_conn.entries:
        svc_conn.unbind()
        raise BadRequestError("用户不存在", "errors.auth.invalid_credentials")

    entry = svc_conn.entries[0]
    user_dn = entry.entry_dn
    svc_conn.unbind()

    # 以用户 DN + 密码重新 bind 验证密码
    try:
        user_conn = Connection(server, user=user_dn, password=password, auto_bind=True)
        user_conn.unbind()
    except LDAPException as e:
        raise BadRequestError(
            "用户名或密码错误", "errors.auth.invalid_credentials",
        ) from e

    def _attr(name: str) -> str:
        val = entry[name].value if name in entry else None
        if isinstance(val, list):
            val = val[0] if val else None
        return str(val) if val else ""

    email = _attr(config.attr_email)
    if not email:
        raise BadRequestError(
            "LDAP 用户缺少邮箱属性", "errors.sso.ldap_missing_email",
        )
    return {
        "email": email,
        "name": _attr(config.attr_name) or username,
        "username": _attr(config.attr_username) or username,
    }
