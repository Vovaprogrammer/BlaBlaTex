"""Шифрование данных ключами приложения."""

from cryptography.fernet import Fernet, MultiFernet

from app.core.config import Settings


def application_cipher(settings: Settings) -> MultiFernet | None:
    """Первый ключ шифрует, все ключи из списка могут расшифровывать."""
    keys = settings.encryption_keys
    return MultiFernet([Fernet(key) for key in keys]) if keys else None
