from __future__ import annotations

import calendar
import secrets
from datetime import date, datetime

from sqlalchemy import ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from przeglady.config import now


def add_months(day: date, months: int) -> date:
    years, month0 = divmod(day.month - 1 + months, 12)
    year, month = day.year + years, month0 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


class Base(DeclarativeBase):
    pass


class Client(Base):
    """Jeden wiersz = jeden cykliczny przeglad u klienta."""

    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(
        unique=True, default=lambda: secrets.token_urlsafe(12)
    )
    name: Mapped[str]
    phone: Mapped[str] = mapped_column(default="")  # 48XXXXXXXXX
    email: Mapped[str] = mapped_column(default="")
    address: Mapped[str] = mapped_column(default="")
    service: Mapped[str]
    last_done: Mapped[date]
    interval_months: Mapped[int]
    opted_out: Mapped[bool] = mapped_column(default=False)

    bookings: Mapped[list[Booking]] = relationship(
        back_populates="client", cascade="all, delete-orphan"
    )
    reminders: Mapped[list[Reminder]] = relationship(
        back_populates="client", cascade="all, delete-orphan"
    )

    @property
    def due(self) -> date:
        return add_months(self.last_done, self.interval_months)

    @property
    def booking(self) -> Booking | None:
        return next((b for b in self.bookings if b.status == "booked"), None)


class Booking(Base):
    __tablename__ = "bookings"
    # Baza pilnuje, zeby dwie osoby nie zajely tej samej godziny
    # i zeby klient mial najwyzej jedna otwarta wizyte.
    __table_args__ = (
        Index("uq_slot", "starts_at", unique=True, sqlite_where=text("status = 'booked'")),
        Index("uq_open", "client_id", unique=True, sqlite_where=text("status = 'booked'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"))
    starts_at: Mapped[datetime]
    status: Mapped[str] = mapped_column(default="booked")  # booked | done | cancelled

    client: Mapped[Client] = relationship(back_populates="bookings")


class Reminder(Base):
    __tablename__ = "reminders"
    # Ten sam etap dla tego samego terminu wychodzi tylko raz.
    __table_args__ = (UniqueConstraint("client_id", "due", "stage", "live"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"))
    due: Mapped[date]
    stage: Mapped[int]
    live: Mapped[bool]
    channel: Mapped[str]  # sms | email
    recipient: Mapped[str]
    body: Mapped[str]
    status: Mapped[str] = mapped_column(default="sending")  # sending | preview | sent | failed
    attempts: Mapped[int] = mapped_column(default=1)
    error: Mapped[str] = mapped_column(default="")
    created_at: Mapped[datetime] = mapped_column(default=now)

    client: Mapped[Client] = relationship(back_populates="reminders")


class BlockedDay(Base):
    __tablename__ = "blocked_days"

    day: Mapped[date] = mapped_column(primary_key=True)
