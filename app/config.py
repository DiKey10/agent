from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Konfiguracja czytana z .env i zmiennych srodowiskowych."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="RECIPES_",
        extra="ignore",
        populate_by_name=True,
    )

    # Klucz Claude API czytamy pod jego wlasna nazwa, bez prefiksu RECIPES_.
    # Alias dziala i dla zmiennych srodowiskowych, i dla pliku .env.
    anthropic_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "RECIPES_ANTHROPIC_API_KEY"),
    )

    # Bot na Telegramie. Bez listy dozwolonych osob bot nikomu nie odpowie
    # przepisem - kazda rolka kosztuje, a bota moze znalezc kazdy.
    telegram_bot_token: str = Field(default="", validation_alias="TELEGRAM_BOT_TOKEN")
    telegram_allowed_users: str = Field(
        default="", validation_alias="TELEGRAM_ALLOWED_USERS"
    )

    model: str = "claude-opus-5"
    transcriber: Literal["local", "none"] = "local"
    whisper_model: str = "small"
    frame_count: int = 6

    data_dir: Path = Path("./data")

    # Maksymalna dlugosc rolki - dluzsze filmy odrzucamy zanim pobierzemy audio.
    max_duration_s: int = 900

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "recipes.db"

    @property
    def telegram_user_ids(self) -> set[int]:
        parts = self.telegram_allowed_users.replace(",", " ").split()
        try:
            return {int(part) for part in parts}
        except ValueError as exc:
            raise ValueError(
                "TELEGRAM_ALLOWED_USERS ma zawierac same numery ID po przecinku, "
                "np. 123456789,987654321 (nie nazwy @uzytkownikow)."
            ) from exc

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.cache_dir, self.media_dir):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
