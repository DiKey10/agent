"""Kto powinien dostac przypomnienie i jak je wyslac."""

from __future__ import annotations

import logging
import smtplib
from datetime import date
from email.message import EmailMessage
from urllib.parse import urlparse

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, sessionmaker

from przeglady.config import Settings, now
from przeglady.importer import strip_accents
from przeglady.models import Client, Reminder

log = logging.getLogger(__name__)

# Miesiac przed terminem, tydzien przed i raz po terminie.
STAGES = (30, 7, -1)
MAX_ATTEMPTS = 3


class ConfigError(RuntimeError):
    pass


def current_stage(due: date, today: date) -> int | None:
    """Najpozniejszy osiagniety etap - swiezo wgrany klient nie dostaje zaleglych."""
    left = (due - today).days
    return min((s for s in STAGES if left <= s), default=None)


def pending(session: Session, live: bool, today: date) -> list[Client]:
    query = (
        select(Client)
        .where(Client.opted_out.is_(False))
        .options(selectinload(Client.bookings), selectinload(Client.reminders))
    )
    result = []
    for client in session.scalars(query):
        stage = current_stage(client.due, today)
        if stage is None or client.booking:
            continue
        previous = next(
            (r for r in client.reminders if (r.due, r.stage, r.live) == (client.due, stage, live)),
            None,
        )
        if previous and not (previous.status == "failed" and previous.attempts < MAX_ATTEMPTS):
            continue
        result.append(client)
    return sorted(result, key=lambda c: c.due)


def compose(client: Client, settings: Settings, today: date, channel: str) -> str:
    verb = "minął" if client.due < today else "mija"
    text = (
        f"{settings.firma}: {client.due:%d.%m.%Y} {verb} termin: {client.service}. "
        f"Wybierz datę wizyty: {settings.adres.rstrip('/')}/t/{client.token}"
    )
    # Jeden polski znak skraca SMS ze 160 do 70 znakow, czyli podnosi koszt.
    return strip_accents(text) if channel == "sms" else text


def check_config(settings: Settings) -> None:
    if not settings.live:
        return
    url = urlparse(settings.adres)
    if url.scheme != "https" or url.hostname in ("localhost", "127.0.0.1"):
        raise ConfigError("Ustaw PRZEGLADY_ADRES na publiczny adres https, bo trafia do wiadomości.")
    if not settings.sms_token and not settings.smtp_host:
        raise ConfigError("Skonfiguruj SMS albo e-mail, zanim włączysz wysyłkę na żywo.")


def pick_channel(client: Client, settings: Settings) -> tuple[str, str] | None:
    """SMS ma pierwszenstwo. W podgladzie nie wymagamy skonfigurowanej bramki."""
    if client.phone and (settings.sms_token or not settings.live):
        return "sms", client.phone
    if client.email and (settings.smtp_host or not settings.live):
        return "email", client.email
    return None


def send_sms(settings: Settings, to: str, body: str) -> None:
    data = {"to": to, "message": body, "format": "json"}
    if settings.sms_nadawca:
        data["from"] = settings.sms_nadawca
    response = httpx.post(
        "https://api.smsapi.pl/sms.do",
        headers={"Authorization": f"Bearer {settings.sms_token}"},
        data=data,
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if "error" in payload:  # SMSAPI zglasza bledy takze z kodem 200
        raise RuntimeError(f"SMSAPI: {payload.get('message', payload['error'])}")


def send_email(settings: Settings, to: str, body: str) -> None:
    message = EmailMessage()
    message["Subject"] = f"{settings.firma}: termin przeglądu"
    message["From"] = settings.smtp_od or settings.smtp_login
    message["To"] = to
    message.set_content(body)
    if settings.smtp_port == 465:
        server: smtplib.SMTP = smtplib.SMTP_SSL(settings.smtp_host, 465, timeout=20)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
    with server:
        if settings.smtp_port != 465:
            server.starttls()
        if settings.smtp_login:
            server.login(settings.smtp_login, settings.smtp_haslo)
        server.send_message(message)


def _claim(session: Session, reminder: Reminder) -> int | None:
    """Rezerwuje wiadomosc przed wysylka, zeby panel i automat nie wyslaly jej dwa razy."""
    session.add(reminder)
    try:
        session.commit()
        return reminder.id
    except IntegrityError:
        session.rollback()
    same = (
        Reminder.client_id == reminder.client_id,
        Reminder.due == reminder.due,
        Reminder.stage == reminder.stage,
        Reminder.live == reminder.live,
    )
    claimed = session.execute(
        update(Reminder)
        .where(*same, Reminder.status == "failed", Reminder.attempts < MAX_ATTEMPTS)
        .values(
            status="sending", attempts=Reminder.attempts + 1, channel=reminder.channel,
            recipient=reminder.recipient, body=reminder.body, created_at=now(),
        )
    )
    session.commit()
    return session.scalar(select(Reminder.id).where(*same)) if claimed.rowcount else None


def run(sessions: sessionmaker[Session], settings: Settings) -> dict[str, int]:
    check_config(settings)
    today = now().date()
    result = {"sent": 0, "failed": 0, "skipped": 0}
    with sessions() as session:
        for client in pending(session, settings.live, today):
            target = pick_channel(client, settings)
            if target is None:
                result["skipped"] += 1
                continue
            channel, recipient = target
            body = compose(client, settings, today, channel)
            reminder_id = _claim(session, Reminder(
                client_id=client.id, due=client.due, stage=current_stage(client.due, today),
                live=settings.live, channel=channel, recipient=recipient, body=body,
            ))
            if reminder_id is None:
                continue
            status, error = "preview", ""
            if settings.live:
                try:
                    (send_sms if channel == "sms" else send_email)(settings, recipient, body)
                    status = "sent"
                except Exception as exc:  # jeden zly numer nie zatrzymuje reszty
                    log.warning("Przypomnienie %s nie wyszlo: %s", reminder_id, type(exc).__name__)
                    status, error = "failed", str(exc)[:300]
            session.execute(
                update(Reminder).where(Reminder.id == reminder_id).values(status=status, error=error)
            )
            session.commit()
            result["failed" if status == "failed" else "sent"] += 1
    return result
