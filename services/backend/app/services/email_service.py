"""Email sending service — 统一通过全局 SMTP 配置发送邮件。"""

import logging
from email.message import EmailMessage

import aiosmtplib
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.email.transport import SmtpConfig

logger = logging.getLogger(__name__)

VERIFICATION_EMAIL_SUBJECT = "StaffOS - 登录验证码"

VERIFICATION_EMAIL_HTML = """\
<!DOCTYPE html>
<html>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; max-width: 480px; margin: 0 auto; padding: 20px;">
  <div style="text-align: center; padding: 20px 0; border-bottom: 1px solid #e5e7eb;">
    <h2 style="margin: 0; color: #111827;">StaffOS</h2>
  </div>
  <div style="padding: 32px 0;">
    <p style="color: #374151; font-size: 15px; line-height: 1.6;">
      你正在登录 StaffOS，验证码为：
    </p>
    <div style="text-align: center; margin: 24px 0;">
      <span style="display: inline-block; font-size: 32px; font-weight: 700; letter-spacing: 8px; color: #111827; background: #f3f4f6; padding: 12px 24px; border-radius: 8px;">
        {code}
      </span>
    </div>
    <p style="color: #6b7280; font-size: 13px; line-height: 1.6;">
      验证码 5 分钟内有效。如果你没有进行此操作，请忽略这封邮件。
    </p>
  </div>
  <div style="border-top: 1px solid #e5e7eb; padding-top: 16px; text-align: center;">
    <p style="color: #9ca3af; font-size: 12px;">StaffOS - AI Cloud Deployment Platform</p>
  </div>
</body>
</html>
"""

TEST_EMAIL_SUBJECT = "StaffOS - SMTP 测试邮件"
TEST_EMAIL_HTML = """\
<!DOCTYPE html>
<html>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; max-width: 480px; margin: 0 auto; padding: 20px;">
  <div style="text-align: center; padding: 32px 0;">
    <h2 style="color: #111827; margin-bottom: 16px;">SMTP 配置测试成功</h2>
    <p style="color: #6b7280; font-size: 14px;">
      如果你收到了这封邮件，说明 SMTP 配置正确。
    </p>
  </div>
</body>
</html>
"""


async def _send_email(
    to_email: str,
    subject: str,
    html_body: str,
    smtp_config: SmtpConfig,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = (
        f"{smtp_config.from_name} <{smtp_config.from_email}>"
        if smtp_config.from_name
        else smtp_config.from_email
    )
    msg["To"] = to_email
    msg.set_content(subject)
    msg.add_alternative(html_body, subtype="html")

    is_implicit_tls = smtp_config.use_tls and smtp_config.smtp_port == 465
    await aiosmtplib.send(
        msg,
        hostname=smtp_config.smtp_host,
        port=smtp_config.smtp_port,
        username=smtp_config.smtp_username,
        password=smtp_config.smtp_password,
        use_tls=is_implicit_tls,
        start_tls=smtp_config.use_tls and not is_implicit_tls,
        timeout=15,
    )
    logger.info("Email sent to %s via %s:%s", to_email, smtp_config.smtp_host, smtp_config.smtp_port)


async def send_verification_email(
    to_email: str, code: str, smtp_config: SmtpConfig,
    db: AsyncSession | None = None,
) -> None:
    subject = VERIFICATION_EMAIL_SUBJECT
    template = VERIFICATION_EMAIL_HTML

    if db is not None:
        from app.services.config_service import get_config
        custom_subject = await get_config("verification_email_subject", db)
        custom_template = await get_config("verification_email_template", db)
        if custom_subject:
            subject = custom_subject
        if custom_template:
            template = custom_template

    html = template.replace("{code}", code)
    await _send_email(to_email, subject, html, smtp_config)


async def send_test_email(
    to_email: str, smtp_config: SmtpConfig,
) -> None:
    await _send_email(to_email, TEST_EMAIL_SUBJECT, TEST_EMAIL_HTML, smtp_config)


async def get_smtp_config_for_email(
    db: AsyncSession, email: str,
) -> SmtpConfig | None:
    """读取全局 SMTP 配置。email 参数保留用于接口兼容。"""
    from app.services.email.global_smtp import GlobalSmtpTransport
    transport = GlobalSmtpTransport()
    return await transport.resolve_smtp_config(db, email)


_INVITATION_SUBJECTS = {
    "zh-CN": "StaffOS 团队版 - {org_name}",
    "en-US": "StaffOS Team - {org_name}",
}

_INVITATION_TEMPLATES = {
    "zh-CN": """\
<!DOCTYPE html>
<html>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; max-width: 480px; margin: 0 auto; padding: 20px;">
  <div style="text-align: center; padding: 20px 0; border-bottom: 1px solid #e5e7eb;">
    <h2 style="margin: 0; color: #111827;">StaffOS 团队版</h2>
  </div>
  <div style="padding: 32px 0;">
    <p style="color: #374151; font-size: 15px; line-height: 1.6;">
      <strong>{inviter_name}</strong> 邀请你以 <strong>{role}</strong> 身份加入 <strong>{org_name}</strong>。
    </p>
    <div style="text-align: center; margin: 24px 0;">
      <a href="{invite_url}"
         style="display: inline-block; padding: 12px 32px; background: #111827; color: #ffffff; font-size: 15px; font-weight: 600; text-decoration: none; border-radius: 8px;">
        接受邀请
      </a>
    </div>
    <p style="color: #6b7280; font-size: 13px; line-height: 1.6;">
      此邀请 7 天内有效。如果你没有预期收到此邮件，可以安全忽略。
    </p>
  </div>
  <div style="border-top: 1px solid #e5e7eb; padding-top: 16px; text-align: center;">
    <p style="color: #9ca3af; font-size: 12px;">StaffOS 团队版 - AI 云部署平台</p>
  </div>
</body>
</html>
""",
    "en-US": """\
<!DOCTYPE html>
<html>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; max-width: 480px; margin: 0 auto; padding: 20px;">
  <div style="text-align: center; padding: 20px 0; border-bottom: 1px solid #e5e7eb;">
    <h2 style="margin: 0; color: #111827;">StaffOS Team</h2>
  </div>
  <div style="padding: 32px 0;">
    <p style="color: #374151; font-size: 15px; line-height: 1.6;">
      <strong>{inviter_name}</strong> has invited you to join <strong>{org_name}</strong> as <strong>{role}</strong>.
    </p>
    <div style="text-align: center; margin: 24px 0;">
      <a href="{invite_url}"
         style="display: inline-block; padding: 12px 32px; background: #111827; color: #ffffff; font-size: 15px; font-weight: 600; text-decoration: none; border-radius: 8px;">
        Accept Invitation
      </a>
    </div>
    <p style="color: #6b7280; font-size: 13px; line-height: 1.6;">
      This invitation expires in 7 days. If you did not expect this email, you can safely ignore it.
    </p>
  </div>
  <div style="border-top: 1px solid #e5e7eb; padding-top: 16px; text-align: center;">
    <p style="color: #9ca3af; font-size: 12px;">StaffOS Team - AI Cloud Deployment Platform</p>
  </div>
</body>
</html>
""",
}

_ROLE_DISPLAY: dict[str, dict[str, str]] = {
    "zh-CN": {"admin": "管理员", "member": "成员"},
    "en-US": {"admin": "Admin", "member": "Member"},
}

_DEFAULT_LANG = "zh-CN"


async def send_invitation_email(
    to_email: str,
    org_name: str,
    inviter_name: str,
    invite_url: str,
    role: str,
    db: AsyncSession,
    inviter_id: str | None = None,
    lang: str = "zh-CN",
) -> None:
    """Send an invitation email. If SMTP is not configured, raises an exception."""
    from app.services.email.factory import get_email_transport

    if not inviter_name and inviter_id and db:
        from sqlalchemy import select as sel

        from app.models.user import User
        user = (await db.execute(sel(User).where(User.id == inviter_id, User.deleted_at.is_(None)))).scalar_one_or_none()
        if user:
            inviter_name = user.name or user.email

    transport = get_email_transport()
    smtp_config = await transport.resolve_smtp_config(db, to_email)
    if smtp_config is None:
        raise RuntimeError("SMTP not configured")

    lang_key = lang if lang in _INVITATION_SUBJECTS else _DEFAULT_LANG
    role_display = _ROLE_DISPLAY.get(lang_key, {}).get(role, role)
    brand = "StaffOS 团队版" if lang_key == "zh-CN" else "StaffOS Team"

    subject = _INVITATION_SUBJECTS[lang_key].replace("{org_name}", org_name or brand)
    html = (
        _INVITATION_TEMPLATES[lang_key]
        .replace("{inviter_name}", inviter_name or "Admin")
        .replace("{org_name}", org_name or brand)
        .replace("{role}", role_display)
        .replace("{invite_url}", invite_url)
    )
    await _send_email(to_email, subject, html, smtp_config)
