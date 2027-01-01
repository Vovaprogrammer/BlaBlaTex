from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.core.config import BACKEND_DIR, Settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Переменные из окружения разработчика не должны влиять на тесты настроек."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def write_env(tmp_path: Path, text: str) -> Path:
    env_file = tmp_path / ".env"
    env_file.write_text(text, encoding="utf-8")
    return env_file


def test_empty_values_fall_back_to_defaults(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, "APP_ENV=\nLOG_LEVEL=\n"))

    assert settings.app_env == "dev"
    assert settings.log_level == "INFO"
    assert settings.compiler_slots == 2


@pytest.mark.parametrize("value", ["", "1", "2", "3", "4"])
def test_compiler_slots(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("COMPILER_SLOTS", value)
    assert Settings(_env_file=None).compiler_slots == int(value or "2")


@pytest.mark.parametrize("value", ["0", "-1", "5", "2.0", "abc"])
def test_invalid_compiler_slots(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("COMPILER_SLOTS", value)
    with pytest.raises(ValidationError, match="compiler_slots"):
        Settings(_env_file=None)


def test_unknown_keys_are_ignored(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, "COMPOSE_PROJECT_NAME=x\nAPP_ENV=prod\n"))

    assert settings.app_env == "prod"


def test_log_level_is_case_insensitive(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, "LOG_LEVEL=debug\n"))

    assert settings.log_level == "DEBUG"


def test_invalid_log_level_is_validation_error() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level=10)


def test_env_example_is_valid() -> None:
    Settings(_env_file=BACKEND_DIR.parent / ".env.example")


def test_env_copied_from_example_starts_without_llm(tmp_path: Path) -> None:
    example = (BACKEND_DIR.parent / ".env.example").read_text(encoding="utf-8")
    # Переменные LLM стоят без #, как остальные: вписал значение — оно и применилось.
    for name in ("LLM_PROVIDERS", "LLM_DEFAULT_PROVIDER", "LLM_FALLBACK_PROVIDER"):
        assert f"{name}=" in example.splitlines()
    env = example.replace("\nPOSTGRES_PASSWORD=\n", "\nPOSTGRES_PASSWORD=change-me\n")

    settings = Settings(_env_file=write_env(tmp_path, env))

    assert settings.postgres_password.get_secret_value() == "change-me"
    assert settings.llm_providers == {}
    assert settings.llm_default_provider is None
    assert settings.llm_fallback_provider is None


def test_database_url_is_built_from_postgres_variables(tmp_path: Path) -> None:
    env = "\n".join(
        [
            "POSTGRES_HOST=db",
            "POSTGRES_PORT=5433",
            "POSTGRES_USER=u",
            "POSTGRES_PASSWORD=p",
            "POSTGRES_DB=d",
        ]
    )
    settings = Settings(_env_file=write_env(tmp_path, env))

    url = settings.database_url

    assert url.render_as_string(hide_password=False) == "postgresql+asyncpg://u:p@db:5433/d"


def test_database_url_escapes_special_characters_in_password() -> None:
    settings = Settings(_env_file=None, postgres_password="p@ss:w/rd%")

    url = settings.database_url

    assert url.password == "p@ss:w/rd%"
    assert "p%40ss%3Aw%2Frd%25" in url.render_as_string(hide_password=False)


def test_password_is_hidden_in_repr() -> None:
    settings = Settings(_env_file=None, postgres_password="top-secret")

    assert "top-secret" not in repr(settings)
    assert "top-secret" not in repr(settings.database_url)
    assert "top-secret" not in str(settings.database_url)


def test_empty_password_means_no_password() -> None:
    settings = Settings(_env_file=None)

    assert settings.database_url.password is None


def test_storage_dir_defaults_to_backend_data(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, "STORAGE_DIR=\n"))

    assert settings.storage_dir == BACKEND_DIR / "data" / "storage"


def test_storage_dir_from_env(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, f"STORAGE_DIR={tmp_path / 'blobs'}\n"))

    assert settings.storage_dir == tmp_path / "blobs"


def test_compiler_url_defaults_to_proxy_on_compiler_port(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, "COMPILER_URL=\nCOMPILER_PORT=8081\n"))

    assert settings.compiler_base_url == "http://localhost:8081"


def test_compiler_url_inside_compose(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, "COMPILER_URL=http://compiler:8080\n"))

    assert settings.compiler_base_url.rstrip("/") == "http://compiler:8080"


def test_invalid_compiler_url_is_validation_error(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=write_env(tmp_path, "COMPILER_URL=compiler:8080\n"))


def test_redis_url_defaults_to_localhost_on_redis_port(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, "REDIS_URL=\nREDIS_PORT=6380\n"))

    assert settings.redis_base_url == "redis://localhost:6380/0"


def test_redis_url_inside_compose(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, "REDIS_URL=redis://redis:6379/0\n"))

    assert settings.redis_base_url == "redis://redis:6379/0"


def test_redis_password_is_hidden_in_repr(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=write_env(tmp_path, "REDIS_URL=redis://:top-secret@redis:6379/0\n")
    )

    assert "top-secret" in settings.redis_base_url
    assert "top-secret" not in repr(settings)


def test_invalid_redis_url_is_validation_error(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=write_env(tmp_path, "REDIS_URL=http://redis:6379\n"))


def test_encryption_keys_are_comma_separated(tmp_path: Path) -> None:
    new, old = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings = Settings(_env_file=write_env(tmp_path, f"APP_ENCRYPTION_KEY= {new} , {old},\n"))

    assert settings.encryption_keys == [new, old]
    assert new not in repr(settings)


def test_no_encryption_key_means_no_keys(tmp_path: Path) -> None:
    settings = Settings(_env_file=write_env(tmp_path, "APP_ENCRYPTION_KEY=\n"))

    assert settings.encryption_keys == []


@pytest.mark.parametrize("value", ["not-a-fernet-key", "ключ-шифрования", ",", "  "])
def test_invalid_encryption_key_stops_start(value: str) -> None:
    with pytest.raises(ValidationError, match="APP_ENCRYPTION_KEY"):
        Settings(_env_file=None, app_encryption_key=value)


def test_invalid_encryption_key_is_not_shown_in_error() -> None:
    secret = "almost-a-key-but-not-quite-0123456789"

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, app_encryption_key=f"{Fernet.generate_key().decode()},{secret}")

    assert secret not in str(error.value)
