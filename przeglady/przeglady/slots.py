from __future__ import annotations

from datetime import date, datetime, time, timedelta

import holidays
from sqlalchemy import select
from sqlalchemy.orm import Session

from przeglady.models import BlockedDay, Booking

HORIZON_DAYS = 30


def free_slots(session: Session, hours: list[time], moment: datetime) -> dict[date, list[datetime]]:
    """Wolne godziny od jutra: dni robocze bez swiat, blokad i zajetych wizyt."""
    taken = set(session.scalars(select(Booking.starts_at).where(Booking.status == "booked")))
    blocked = set(session.scalars(select(BlockedDay.day)))
    polish_holidays = holidays.country_holidays("PL")
    result: dict[date, list[datetime]] = {}
    for offset in range(1, HORIZON_DAYS + 1):
        day = moment.date() + timedelta(days=offset)
        if day.weekday() >= 5 or day in blocked or day in polish_holidays:
            continue
        free = [s for h in sorted(hours) if (s := datetime.combine(day, h)) not in taken]
        if free:
            result[day] = free
    return result
