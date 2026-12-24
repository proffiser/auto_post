"""Хранилище файлов за интерфейсом `Storage` (ТЗ 2.3, стек: MVP — локальные
тома, v2 — MinIO/S3 подменой реализации).

Наружу отдаются относительные пути (`videos/<user_id>/<uuid>.mp4`) — в БД
попадают именно они, чтобы переезд на другой бэкенд не требовал миграции.
"""

import re
import shutil
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import BinaryIO

from app.core.config import settings

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")

# Логические бакеты из ТЗ 2.3. На MVP это папки внутри STORAGE_PATH,
# в v2 те же имена станут бакетами MinIO.
RAW_BUCKET = "raw-videos"
PROCESSED_BUCKET = "processed-videos"
MUSIC_BUCKET = "music-library"
VOICE_BUCKET = "voiceovers"
# Картинки пользователя для наложения на кадр: логотипы, водяные знаки,
# баннеры. Отдельный бакет, а не подпапка raw-videos: у них своё время жизни —
# один логотип переживает десятки проектов.
OVERLAY_BUCKET = "overlay-assets"


def safe_filename(name: str) -> str:
    """Оставить от пользовательского имени файла только безопасную часть."""
    original = Path(name).name
    suffix = Path(original).suffix
    stem = original[:-len(suffix)] if suffix else original
    safe_stem = _SAFE_NAME.sub("_", stem).strip("._") or "video"
    safe_suffix = _SAFE_NAME.sub("", suffix).strip("._")
    extension = f".{safe_suffix}" if safe_suffix else ""
    return safe_stem[:120 - len(extension)] + extension


class Storage(ABC):
    @abstractmethod
    def save_stream(self, source: BinaryIO, key: str) -> str: ...

    @abstractmethod
    def path(self, key: str) -> Path: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...


class LocalStorage(Storage):
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, key: str) -> Path:
        target = (self.root / key).resolve()
        if not target.is_relative_to(self.root.resolve()):
            raise ValueError(f"Путь вне хранилища: {key}")
        return target

    def save_stream(self, source: BinaryIO, key: str) -> str:
        target = self.path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as fh:
            shutil.copyfileobj(source, fh, length=1024 * 1024)
        return key

    def delete(self, key: str) -> None:
        target = self.path(key)
        target.unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self.path(key).exists()


class TooLarge(ValueError):
    """Загрузка не влезла в лимит. Недописанный файл уже удалён."""


def save_limited(source: BinaryIO, key: str, limit_bytes: int) -> int:
    """Записать поток в хранилище, не давая ему перевалить за лимит.

    Считаем по мере записи, а не по заголовку `Content-Length`: заголовок
    приходит от клиента, и опираться на него нельзя. Обрываемся на первом же
    куске за лимитом и сносим огрызок — иначе отброшенные загрузки копились бы
    на диске в полный размер.
    """
    target = storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    try:
        with target.open("wb") as fh:
            while chunk := source.read(1024 * 1024):
                written += len(chunk)
                if written > limit_bytes:
                    raise TooLarge(f"Файл больше {limit_bytes / (1024 * 1024):.0f} МБ")
                fh.write(chunk)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return written


def new_key(user_id, filename: str, prefix: str = RAW_BUCKET) -> str:
    """Уникальный ключ: имя файла пользователя сохраняем для читаемости,
    но добавляем uuid — два одинаковых имени не должны затирать друг друга."""
    return f"{prefix}/{user_id}/{uuid.uuid4().hex}_{safe_filename(filename)}"


def processed_key(source_key: str, video_id: int) -> str:
    """Ключ смонтированного ролика рядом с исходником, но в своём бакете.

    Первый сегмент ключа — бакет; подменяем именно его, а не подстроку, иначе
    имя файла с «raw-videos» внутри увело бы результат не туда.

    **Номер проекта в пути обязателен.** Раньше ключ выводился из одного лишь
    исходника, и два проекта на общем файле получали общий путь результата.
    Общий путь — это не только перетёртый монтаж (так 206-секундный ролик
    заменило 85-секундным), но и чужое удаление: `DELETE /projects/{id}`
    сносит файлы по ключам своей строки и унесло бы результат соседа.
    Исходник разделить можно — он только читается; результат у каждой строки
    обязан быть свой.

    Разделяющим сегментом взят `video_id`, а не ещё один uuid: при повторном
    монтаже того же проекта ключ обязан получиться прежним, иначе в бакете
    копился бы мусор от каждой пересборки.
    """
    head, _, tail = source_key.partition("/")
    if not tail:
        return f"{PROCESSED_BUCKET}/{video_id}/{source_key}"
    if head == RAW_BUCKET:
        return f"{PROCESSED_BUCKET}/{video_id}/{tail}"
    return f"{PROCESSED_BUCKET}/{head}/{video_id}/{tail}"


storage: Storage = LocalStorage(settings.storage_path)
