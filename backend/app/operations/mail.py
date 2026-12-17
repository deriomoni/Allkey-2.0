"""Письма о новых уведомлениях из кабинета налогоплательщика (владелец, 18.12.2026).

knp-watch нашёл в кабинете новое уведомление (с 01.10.2026) → POST /agent/notify → письмо на OPS_NOTIFY_EMAIL
(info@artyoffice.kz). Отправка — через SMTP почтового ящика-отправителя; логин и пароль ящика — только в .env
сервера (OPS_SMTP_*), в репозиторий и в журналы не попадают. Пока SMTP не задан — письмо не уходит, а ответ
говорит об этом, чтобы исполнитель записал «письмо не отправлено» в журнал прогона.

Повторная отправка одного и того же уведомления отсекается по ключу (компания + номер/дата уведомления).
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import Optional

from sqlalchemy.orm import Session

from app.operations.config import get_ops_settings
from app.operations.models import OpsNotifySent

logger = logging.getLogger(__name__)


def configured() -> bool:
    s = get_ops_settings()
    return bool(s.ops_smtp_host and s.ops_smtp_user and s.ops_smtp_password and s.ops_notify_email)


def send(subject: str, body: str, to: Optional[str] = None) -> None:
    s = get_ops_settings()
    msg = EmailMessage()
    msg["From"] = s.ops_mail_from or s.ops_smtp_user
    msg["To"] = to or s.ops_notify_email
    msg["Subject"] = subject
    msg.set_content(body)
    pwd = s.ops_smtp_password.get_secret_value() if s.ops_smtp_password else ""
    if int(s.ops_smtp_port) == 465:
        with smtplib.SMTP_SSL(s.ops_smtp_host, 465, context=ssl.create_default_context(), timeout=30) as m:
            m.login(s.ops_smtp_user, pwd)
            m.send_message(msg)
    else:
        with smtplib.SMTP(s.ops_smtp_host, int(s.ops_smtp_port), timeout=30) as m:
            m.starttls(context=ssl.create_default_context())
            m.login(s.ops_smtp_user, pwd)
            m.send_message(msg)


def notify_notice(db: Session, company_name: str, key: str, subject: str, body: str, urgent: bool = False) -> dict:
    """Письмо об уведомлении КГД. key — устойчивый ключ уведомления (slug:номер или slug:дата:вид)."""
    if db.query(OpsNotifySent).filter(OpsNotifySent.key == key).first():
        return {"ok": True, "sent": False, "reason": "уже отправлено"}
    if not configured():
        return {"ok": False, "sent": False, "reason": "почта не настроена (OPS_SMTP_* в .env сервера)"}
    subj = ("СРОЧНО · " if urgent else "") + f"{company_name}: {subject}"[:200]
    try:
        send(subj, body[:20000])
    except Exception as e:  # noqa: BLE001 — причина в ответ, без пароля
        logger.warning("ops notify: send failed (%s)", type(e).__name__)
        return {"ok": False, "sent": False, "reason": f"не отправлено: {type(e).__name__}"}
    db.add(OpsNotifySent(key=key[:300], subject=subj))
    db.commit()
    return {"ok": True, "sent": True}
