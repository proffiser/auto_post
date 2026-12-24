"""Шифрование чувствительных данных аккаунтов (пароль IG, 2FA-секрет).

Перенос `tg_bot/crypto_helper.py` из insta_auto_men (ТЗ 0.1, 7.1) с двумя
правками: ключ читается из `FERNET_KEY` вместо `CREDENTIALS_KEY` и берётся
через настройки, а не напрямую из окружения.

Плейнтекст никогда не попадает в БД и в логи. Если ключ потерян — зашифрованные
поля не восстановить, аккаунты придётся перепривязывать.
"""

import sys

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings

# Кэшируем Fernet, чтобы не пересоздавать на каждый encrypt/decrypt.
# Сбрасывается при смене ключа (тесты/ротация).
_cached_key: str | None = None
_cached_fernet: Fernet | None = None


def _get_fernet() -> Fernet:
    global _cached_key, _cached_fernet

    key = settings.fernet_key.strip()
    if not key:
        raise RuntimeError(
            "FERNET_KEY не задан в .env. Сгенерируй ключ: python -m app.core.crypto"
        )

    if key != _cached_key:
        try:
            _cached_fernet = Fernet(key.encode("utf-8"))
            _cached_key = key
        except (ValueError, TypeError) as e:
            raise RuntimeError(
                f"FERNET_KEY имеет неверный формат (нужен urlsafe-base64 32 байта): {e}"
            ) from e

    return _cached_fernet  # type: ignore[return-value]


def encrypt(plaintext: str) -> str:
    """Зашифровать строку. Пустая строка возвращается как пустая (не шифруем)."""
    if not plaintext:
        return ""
    return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt(token: str) -> str:
    """Расшифровать строку. Пустой вход → пустой выход.

    На InvalidToken выбрасываем явную ошибку: тихо вернуть "" опасно — уедем
    логиниться с пустым паролем и получим login failure без причины.
    """
    if not token:
        return ""
    try:
        return _get_fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken as e:
        raise RuntimeError(
            "Не удалось расшифровать данные — FERNET_KEY не подходит "
            "или запись повреждена. Перепривяжи аккаунт."
        ) from e


def generate_key() -> str:
    """Сгенерировать новый Fernet-ключ (urlsafe-base64, 44 символа)."""
    return Fernet.generate_key().decode("utf-8")


if __name__ == "__main__":
    # Утилита: python -m app.core.crypto [--check]
    if "--check" in sys.argv:
        try:
            f = _get_fernet()
            f.decrypt(f.encrypt(b"test"))
            print("FERNET_KEY валидный, шифрование работает")
        except Exception as e:  # noqa: BLE001 — это CLI, печатаем причину как есть
            print(f"Ошибка: {e}")
            sys.exit(1)
    else:
        print("Сгенерирован новый ключ. Добавь в backend/.env:")
        print()
        print(f"FERNET_KEY={generate_key()}")
        print()
        print("Сохрани его в надёжном месте — без ключа зашифрованные")
        print("пароли аккаунтов в БД восстановить нельзя.")
