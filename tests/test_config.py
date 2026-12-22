import pytest

from app.config import Settings


def test_keys_are_read_from_env_file(tmp_path, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USERS"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "ANTHROPIC_API_KEY=sk-test\n"
        "TELEGRAM_BOT_TOKEN=123:abc\n"
        "TELEGRAM_ALLOWED_USERS=11, 22\n"
        "RECIPES_FRAME_COUNT=3\n"
    )
    settings = Settings(_env_file=env)

    assert settings.anthropic_api_key == "sk-test"
    assert settings.telegram_bot_token == "123:abc"
    assert settings.telegram_user_ids == {11, 22}
    assert settings.frame_count == 3


def test_usernames_in_allowlist_are_rejected():
    with pytest.raises(ValueError, match="numery ID"):
        Settings(telegram_allowed_users="@ktos").telegram_user_ids
