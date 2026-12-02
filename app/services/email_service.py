"""Reusable async SMTP email service with bilingual (bn/en) text + HTML templates.

Uses existing SMTP settings (Gmail SMTP + App Password). Standard Gmail accounts
have a sending limit of ~500 emails/day (Google Workspace ~2,000/day).

Security rules:
- SMTP credentials and raw auth tokens/links are NEVER written to structured logs.
- When SMTP_HOST is unset, sending is safely skipped. In ``local`` environment
  ONLY, a console preview link may be printed for end-to-end local testing.
- All future transactional emails (e.g. dropshipper plan reminders) register a
  renderer in ``EMAIL_TEMPLATES`` via ``register_template``.
"""

from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from html import escape as html_escape
from typing import Any

import aiosmtplib
from fastapi import BackgroundTasks

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("email")

Language = str  # "bn" | "en"


@dataclass(frozen=True)
class RenderedEmail:
    subject: str
    text: str
    html: str


TemplateRenderer = Callable[[str, dict[str, Any]], RenderedEmail]

EMAIL_TEMPLATES: dict[str, TemplateRenderer] = {}


def register_template(name: str, renderer: TemplateRenderer) -> None:
    """Register a reusable bilingual email template by name."""
    EMAIL_TEMPLATES[name] = renderer


def _normalize_lang(language: str | None) -> str:
    return "en" if (language or "").strip().lower() == "en" else "bn"


def _recipient_domain(email: str) -> str:
    parts = email.rsplit("@", 1)
    return parts[1].lower() if len(parts) == 2 else "unknown"


def _wrap_html(*, lang: str, title: str, body_html: str, footer: str) -> str:
    safe_title = html_escape(title)
    safe_footer = html_escape(footer)
    brand = html_escape(settings.email_from_name or "Implesia Mart")
    return (
        f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8" />'
        f"<title>{safe_title}</title></head>"
        '<body style="margin:0;padding:24px;background:#f8fafc;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;"
        'color:#0f172a;">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;'
        'border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;">'
        '<div style="background:#0f172a;color:#ffffff;padding:18px 24px;'
        'font-size:18px;font-weight:700;">'
        f"{brand}</div>"
        f'<div style="padding:24px;line-height:1.6;font-size:15px;">{body_html}</div>'
        '<div style="padding:14px 24px;background:#f1f5f9;color:#64748b;'
        f'font-size:12px;border-top:1px solid #e2e8f0;">{safe_footer}</div>'
        "</div></body></html>"
    )


def _render_password_reset(lang: str, ctx: dict[str, Any]) -> RenderedEmail:
    name = str(ctx.get("full_name") or "").strip()
    reset_url = str(ctx["reset_url"])
    ttl_minutes = int(ctx.get("ttl_minutes") or settings.password_reset_token_ttl_minutes)
    safe_name = html_escape(name)
    safe_url = html_escape(reset_url, quote=True)

    if lang == "en":
        greeting = f"Hi {name}," if name else "Hi,"
        subject = "Reset your Implesia Mart password"
        text = (
            f"{greeting}\n\n"
            "We received a request to reset your Implesia Mart password.\n"
            f"Use this one-time link within {ttl_minutes} minutes:\n"
            f"{reset_url}\n\n"
            "If you did not request this, you can safely ignore this email — "
            "your password will remain unchanged.\n"
        )
        body_html = (
            f"<p>{html_escape(greeting)}</p>"
            "<p>We received a request to reset your Implesia Mart password.</p>"
            f"<p>Click the button below within <strong>{ttl_minutes} minutes</strong> "
            "(one-time link):</p>"
            f'<p style="margin:24px 0;"><a href="{safe_url}" '
            'style="display:inline-block;background:#0f172a;color:#ffffff;'
            'text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600;">'
            "Reset Password</a></p>"
            '<p style="font-size:13px;color:#475569;word-break:break-all;">'
            f"Or copy this link: {safe_url}</p>"
            '<p style="font-size:13px;color:#64748b;">'
            "If you did not request this, you can safely ignore this email.</p>"
        )
        footer = "Implesia Mart · Automated security email. Do not reply."
    else:
        greeting = f"প্রিয় {name}," if name else "প্রিয় গ্রাহক,"
        subject = "আপনার Implesia Mart পাসওয়ার্ড রিসেট করুন"
        text = (
            f"{greeting}\n\n"
            "আপনার Implesia Mart অ্যাকাউন্টের পাসওয়ার্ড রিসেট করার অনুরোধ পেয়েছি।\n"
            f"আগামী {ttl_minutes} মিনিটের মধ্যে এই একবারের লিংকটি ব্যবহার করুন:\n"
            f"{reset_url}\n\n"
            "আপনি এই অনুরোধ না করে থাকলে এই ইমেইলটি উপেক্ষা করুন — "
            "আপনার বর্তমান পাসওয়ার্ড নিরাপদ আছে।\n"
        )
        body_html = (
            f"<p>{html_escape(greeting) if safe_name else 'প্রিয় গ্রাহক,'}</p>"
            "<p>আপনার Implesia Mart অ্যাকাউন্টের পাসওয়ার্ড রিসেট করার অনুরোধ পেয়েছি।</p>"
            f"<p>আগামী <strong>{ttl_minutes} মিনিটের</strong> মধ্যে নিচের বাটনে ক্লিক করে "
            "নতুন পাসওয়ার্ড সেট করুন (একবার ব্যবহারযোগ্য):</p>"
            f'<p style="margin:24px 0;"><a href="{safe_url}" '
            'style="display:inline-block;background:#0f172a;color:#ffffff;'
            'text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600;">'
            "পাসওয়ার্ড রিসেট করুন</a></p>"
            '<p style="font-size:13px;color:#475569;word-break:break-all;">'
            f"অথবা এই লিংকটি কপি করুন: {safe_url}</p>"
            '<p style="font-size:13px;color:#64748b;">'
            "আপনি এই অনুরোধ না করে থাকলে ইমেইলটি উপেক্ষা করুন।</p>"
        )
        footer = "Implesia Mart · স্বয়ংক্রিয় নিরাপত্তা ইমেইল। অনুগ্রহ করে উত্তর দেবেন না।"

    return RenderedEmail(
        subject=subject,
        text=text,
        html=_wrap_html(lang=lang, title=subject, body_html=body_html, footer=footer),
    )


def _render_password_changed(lang: str, ctx: dict[str, Any]) -> RenderedEmail:
    name = str(ctx.get("full_name") or "").strip()
    changed_at_dhaka = str(ctx.get("changed_at_dhaka") or "").strip()

    if lang == "en":
        greeting = f"Hi {name}," if name else "Hi,"
        subject = "Your Implesia Mart password was changed"
        when_line = f"Time (Asia/Dhaka): {changed_at_dhaka}\n" if changed_at_dhaka else ""
        text = (
            f"{greeting}\n\n"
            "Your Implesia Mart account password was just changed, and all previous "
            "sessions have been signed out.\n"
            f"{when_line}\n"
            "If you did not make this change, please contact Implesia Mart support immediately.\n"
        )
        body_html = (
            f"<p>{html_escape(greeting)}</p>"
            "<p>Your Implesia Mart account password was just changed, and all previous "
            "sessions have been signed out for your security.</p>"
            + (
                f'<p style="font-size:13px;color:#475569;">Time (Asia/Dhaka): '
                f"<strong>{html_escape(changed_at_dhaka)}</strong></p>"
                if changed_at_dhaka
                else ""
            )
            + '<p style="font-size:13px;color:#b91c1c;">'
            "If you did not make this change, contact Implesia Mart support immediately.</p>"
        )
        footer = "Implesia Mart · Automated security notice."
    else:
        greeting = f"প্রিয় {name}," if name else "প্রিয় গ্রাহক,"
        subject = "আপনার Implesia Mart পাসওয়ার্ড পরিবর্তন হয়েছে"
        when_line = f"সময় (ঢাকা): {changed_at_dhaka}\n" if changed_at_dhaka else ""
        text = (
            f"{greeting}\n\n"
            "আপনার Implesia Mart অ্যাকাউন্টের পাসওয়ার্ড সফলভাবে পরিবর্তন হয়েছে এবং "
            "আগের সব সেশন লগআউট করা হয়েছে।\n"
            f"{when_line}\n"
            "আপনি নিজে এই পরিবর্তন না করে থাকলে এখনই Implesia Mart সাপোর্টে যোগাযোগ করুন।\n"
        )
        body_html = (
            f"<p>{html_escape(greeting)}</p>"
            "<p>আপনার Implesia Mart অ্যাকাউন্টের পাসওয়ার্ড সফলভাবে পরিবর্তন হয়েছে এবং "
            "নিরাপত্তার জন্য আগের সব সেশন লগআউট করা হয়েছে।</p>"
            + (
                f'<p style="font-size:13px;color:#475569;">সময় (ঢাকা): '
                f"<strong>{html_escape(changed_at_dhaka)}</strong></p>"
                if changed_at_dhaka
                else ""
            )
            + '<p style="font-size:13px;color:#b91c1c;">'
            "আপনি নিজে এই পরিবর্তন না করে থাকলে এখনই Implesia Mart সাপোর্টে যোগাযোগ করুন।</p>"
        )
        footer = "Implesia Mart · স্বয়ংক্রিয় নিরাপত্তা বিজ্ঞপ্তি।"

    return RenderedEmail(
        subject=subject,
        text=text,
        html=_wrap_html(lang=lang, title=subject, body_html=body_html, footer=footer),
    )


def _render_email_verification(lang: str, ctx: dict[str, Any]) -> RenderedEmail:
    name = str(ctx.get("full_name") or "").strip()
    verify_url = str(ctx["verify_url"])
    ttl_hours = max(1, int(ctx.get("ttl_minutes") or 1440) // 60)
    safe_url = html_escape(verify_url, quote=True)

    if lang == "en":
        greeting = f"Hi {name}," if name else "Hi,"
        subject = "Verify your email for Implesia Mart"
        text = (
            f"{greeting}\n\n"
            "Please confirm your email address so you can recover your account "
            "and receive important notifications.\n"
            f"Use this one-time link within {ttl_hours} hours:\n"
            f"{verify_url}\n"
        )
        body_html = (
            f"<p>{html_escape(greeting)}</p>"
            "<p>Please verify your email address for Implesia Mart so you can reset "
            "your password and receive important account updates.</p>"
            f'<p style="margin:24px 0;"><a href="{safe_url}" '
            'style="display:inline-block;background:#0f172a;color:#ffffff;'
            'text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600;">'
            "Verify Email</a></p>"
            f'<p style="font-size:13px;color:#475569;">This one-time link expires in '
            f"{ttl_hours} hours.</p>"
            '<p style="font-size:13px;color:#475569;word-break:break-all;">'
            f"Or copy this link: {safe_url}</p>"
        )
        footer = "Implesia Mart · Automated verification email."
    else:
        greeting = f"প্রিয় {name}," if name else "প্রিয় গ্রাহক,"
        subject = "Implesia Mart-এ আপনার ইমেইল যাচাই করুন"
        text = (
            f"{greeting}\n\n"
            "আপনার অ্যাকাউন্ট নিরাপদ রাখতে ও পাসওয়ার্ড রিকভারির জন্য ইমেইলটি যাচাই করুন।\n"
            f"আগামী {ttl_hours} ঘণ্টার মধ্যে এই একবারের লিংকটি ব্যবহার করুন:\n"
            f"{verify_url}\n"
        )
        body_html = (
            f"<p>{html_escape(greeting)}</p>"
            "<p>আপনার অ্যাকাউন্ট নিরাপদ রাখতে এবং পাসওয়ার্ড রিকভারির জন্য "
            "নিচের বাটনে ক্লিক করে ইমেইল যাচাই করুন।</p>"
            f'<p style="margin:24px 0;"><a href="{safe_url}" '
            'style="display:inline-block;background:#0f172a;color:#ffffff;'
            'text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600;">'
            "ইমেইল যাচাই করুন</a></p>"
            f'<p style="font-size:13px;color:#475569;">এই একবারের লিংকটি {ttl_hours} ঘণ্টা '
            "মেয়াদী।</p>"
            '<p style="font-size:13px;color:#475569;word-break:break-all;">'
            f"অথবা এই লিংকটি কপি করুন: {safe_url}</p>"
        )
        footer = "Implesia Mart · স্বয়ংক্রিয় ইমেইল যাচাইকরণ।"

    return RenderedEmail(
        subject=subject,
        text=text,
        html=_wrap_html(lang=lang, title=subject, body_html=body_html, footer=footer),
    )


def _render_plan_lifecycle(lang: str, ctx: dict[str, Any]) -> RenderedEmail:
    import html

    name = str(ctx.get("name") or "").strip()
    title_en = str(ctx.get("title_en") or "Subscription Notice")
    title_bn = str(ctx.get("title_bn") or "সাবস্ক্রিপশন বিজ্ঞপ্তি")
    body_en = str(ctx.get("body_en") or "")
    body_bn = str(ctx.get("body_bn") or "")
    renew_url = str(ctx.get("renew_url") or "")
    safe_url = html.escape(renew_url, quote=True)

    if lang == "en":
        subject = f"{title_en} — Implesia Mart"
        greeting = f"Hi {name}," if name else "Hello,"
        text = f"{greeting}\n\n{body_en}\n\nManage billing: {renew_url}\n\nImplesia Mart"
        body_html = f"<p>{html.escape(greeting)}</p><p>{html.escape(body_en)}</p>" + (
            f'<p style="margin:24px 0;"><a href="{safe_url}" '
            'style="display:inline-block;background:#0b5e56;color:#ffffff;'
            'text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600;">'
            "Renew / Manage Plan</a></p>"
            if safe_url
            else ""
        )
        footer = "Implesia Mart · Dropshipping Billing Notification."
    else:
        subject = f"{title_bn} — Implesia Mart"
        greeting = f"প্রিয় {name}," if name else "আসসালামু আলাইকুম,"
        text = f"{greeting}\n\n{body_bn}\n\nবিলিং পেজ: {renew_url}\n\nImplesia Mart"
        body_html = f"<p>{html.escape(greeting)}</p><p>{html.escape(body_bn)}</p>" + (
            f'<p style="margin:24px 0;"><a href="{safe_url}" '
            'style="display:inline-block;background:#0b5e56;color:#ffffff;'
            'text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600;">'
            "প্ল্যান রিনিউ / বিলিং দেখুন</a></p>"
            if safe_url
            else ""
        )
        footer = "Implesia Mart · ড্রপশিপিং বিলিং বিজ্ঞপ্তি।"

    return RenderedEmail(
        subject=subject,
        text=text,
        html=_wrap_html(lang=lang, title=subject, body_html=body_html, footer=footer),
    )


register_template("password_reset", _render_password_reset)
register_template("password_changed", _render_password_changed)
register_template("email_verification", _render_email_verification)
register_template("plan_expiry_reminder", _render_plan_lifecycle)
register_template("plan_expired", _render_plan_lifecycle)
register_template("plan_grace_ending", _render_plan_lifecycle)
register_template("order_hold_started", _render_plan_lifecycle)


def is_configured() -> bool:
    """True when SMTP_HOST is set so outbound email can be sent."""
    return bool(settings.smtp_host.strip())


def render_template(
    template: str,
    *,
    language: str | None = None,
    context: dict[str, Any] | None = None,
) -> RenderedEmail:
    renderer = EMAIL_TEMPLATES.get(template)
    if renderer is None:
        raise KeyError(f"Unknown email template: {template}")
    return renderer(_normalize_lang(language), context or {})


def _build_message(to_email: str, rendered: RenderedEmail) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((settings.email_from_name, settings.email_from))
    msg["To"] = to_email
    msg["Subject"] = rendered.subject
    msg.set_content(rendered.text, subtype="plain", charset="utf-8")
    msg.add_alternative(rendered.html, subtype="html", charset="utf-8")
    return msg


async def send_email(
    *,
    to_email: str,
    template: str,
    language: str | None = None,
    context: dict[str, Any] | None = None,
    dev_console_link: str | None = None,
) -> bool:
    """Send a rendered bilingual email via async SMTP.

    Returns True if delivered via SMTP, False if skipped or failed. Never raises
    from background delivery and never logs SMTP credentials or raw tokens.
    """
    rendered = render_template(template, language=language, context=context)

    if not is_configured():
        logger.info(
            "email_skipped_not_configured",
            template=template,
            recipient_domain=_recipient_domain(to_email),
        )
        if settings.environment == "local" and dev_console_link:
            print(f"[DEV EMAIL] template={template} to={to_email} link={dev_console_link}")
        return False

    msg = _build_message(to_email, rendered)
    smtp_host = settings.smtp_host.strip()
    smtp_user = settings.smtp_user.strip()
    smtp_password = settings.smtp_password.get_secret_value()
    use_tls_direct = settings.smtp_port == 465 and settings.smtp_tls
    start_tls = settings.smtp_tls and not use_tls_direct

    try:
        await aiosmtplib.send(
            msg,
            hostname=smtp_host,
            port=settings.smtp_port,
            username=smtp_user or None,
            password=smtp_password or None,
            use_tls=use_tls_direct,
            start_tls=start_tls,
            timeout=settings.smtp_timeout_seconds,
        )
    except Exception as exc:
        logger.error(
            "email_send_failed",
            template=template,
            smtp_host=smtp_host,
            smtp_port=settings.smtp_port,
            recipient_domain=_recipient_domain(to_email),
            error_type=type(exc).__name__,
        )
        return False

    logger.info(
        "email_sent",
        template=template,
        language=_normalize_lang(language),
        recipient_domain=_recipient_domain(to_email),
    )
    return True


def schedule_email(
    background: BackgroundTasks | None,
    *,
    to_email: str,
    template: str,
    language: str | None = None,
    context: dict[str, Any] | None = None,
    dev_console_link: str | None = None,
) -> None:
    """Queue an email send on FastAPI BackgroundTasks."""
    if background is None:
        return
    background.add_task(
        send_email,
        to_email=to_email,
        template=template,
        language=language,
        context=context,
        dev_console_link=dev_console_link,
    )
