from __future__ import annotations

from datetime import datetime, time
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Konfiguracja czytana z .env i zmiennych srodowiskowych."""

    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="PRZEGLADY_", extra="ignore"
    )

    firma: str = "Moja firma"
    telefon: str = ""
    haslo: str = ""
    adres: str = "http://localhost:8000"

    tryb: Literal["podglad", "na_zywo"] = "podglad"
    auto: bool = False
    godziny: list[time] = [time(8), time(10), time(12), time(14)]

    sms_token: str = ""
    sms_nadawca: str = ""
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_login: str = ""
    smtp_haslo: str = ""
    smtp_od: str = ""

    data_dir: Path = Path("./data")

    @property
    def live(self) -> bool:
        return self.tryb == "na_zywo"


def now() -> datetime:
    """Czas polski bez strefy - terminy wizyt zapisujemy tak, jak widzi je klient."""
    return datetime.now(ZoneInfo("Europe/Warsaw")).replace(tzinfo=None)
