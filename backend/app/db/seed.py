"""Системные шаблоны монтажа.

Это те же четыре пресета, что фронтенд показывал в мастере создания проекта,
но теперь они лежат в БД (`templates.user_id IS NULL` — общие для всех).
Формат `structure_json` — из ТЗ 1.1.
"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Template


def _fragments(bounds: list[tuple[float, float]]) -> list[dict]:
    return [
        {"source_index": 0, "start_sec": start, "end_sec": end}
        for start, end in bounds
    ]


SYSTEM_TEMPLATES: list[dict] = [
    {
        "name": "Классический факт-ролик",
        "description": "Интро → 3 факта → призыв к действию",
        "accent": "#8b5cf6",
        "structure_json": {
            "fragments": _fragments([(0, 8), (8, 20), (20, 33), (33, 45)]),
            "text_overlays": [
                {
                    # Заголовок интро — имя проекта: аккаунт на момент монтажа
                    # может быть ещё не выбран (ТЗ 6.3).
                    "text": "{{project_name}}",
                    "position": "center",
                    "animation": "fade",
                    "start_sec": 0,
                    "duration_sec": 3,
                }
            ],
            "music": {"tag": "energetic", "volume": 0.3},
        },
        "caption_template": "{{account_name}} — интересный факт дня",
        "hashtags": ["факты", "интересное", "reels"],
    },
    {
        "name": "Топ-5",
        "description": "Отсчёт с крупными цифрами и динамичной музыкой",
        "accent": "#10b981",
        "structure_json": {
            "fragments": _fragments([(0, 6), (6, 13), (13, 20), (20, 26), (26, 32), (32, 38)]),
            "text_overlays": [
                {
                    "text": "ТОП-5",
                    "position": "center",
                    "animation": "zoom",
                    "start_sec": 0,
                    "duration_sec": 2,
                }
            ],
            "music": {"tag": "gaming", "volume": 0.35},
        },
        "caption_template": "Топ-5 от {{account_name}}",
        "hashtags": ["топ5", "подборка"],
    },
    {
        "name": "История за 60 секунд",
        "description": "Плавные переходы, спокойная озвучка, субтитры",
        "accent": "#6366f1",
        "structure_json": {
            "fragments": _fragments([(0, 12), (12, 24), (24, 36), (36, 48), (48, 60)]),
            "text_overlays": [],
            "music": {"tag": "calm", "volume": 0.2},
            "voiceover": {"text": "", "voice_id": "ru_male_1"},
        },
        "caption_template": "{{account_name}}: история за минуту",
        "hashtags": ["история", "shorts"],
    },
    {
        # Под нарезки сериалов и мультфильмов: ролик уже готов, монтировать
        # нечего, нужна только подпись. Заведён 25.09.2026, когда выяснилось,
        # что все 42 публикации ушли на площадку с пустым описанием: массовая
        # загрузка создавала проекты вовсе без шаблона, и подписи браться было
        # неоткуда. У соседних роликов того же аккаунта, выложенных вручную с
        # подписью и хештегами, просмотров было от 26 до 3424 — у наших ноль.
        #
        # Подпись — имя проекта: при пачечной загрузке оно берётся из имени
        # файла, а там уже есть «УМГ 3 сезон 1 серия 3 часть».
        #
        # Хештеги пустые намеренно. Они у каждого сериала свои
        # (`#удивительныймиргамбола`, `#УМГ`), и угадать их нельзя — общий
        # набор был бы неверен для всех. Проставляются на шаблоне под конкретный
        # сериал.
        "name": "Нарезка: только подпись",
        "description": "Готовый ролик без монтажа. Подпись — имя проекта, хештеги свои",
        "accent": "#22c55e",
        "structure_json": {"fragments": _fragments([(0, 0)]), "text_overlays": []},
        "caption_template": "{{project_name}}",
        "hashtags": [],
    },
    {
        "name": "Без шаблона",
        "description": "Одна сцена на всё видео, настройки вручную",
        "accent": "#7c8598",
        "structure_json": {"fragments": _fragments([(0, 0)]), "text_overlays": []},
        "caption_template": "",
        "hashtags": [],
    },
]


async def seed_system_templates(session: AsyncSession) -> int:
    """Досоздать недостающие системные шаблоны. Идемпотентно — сверяем по имени."""
    existing = set(
        (
            await session.scalars(select(Template.name).where(Template.user_id.is_(None)))
        ).all()
    )
    created = 0
    for item in SYSTEM_TEMPLATES:
        if item["name"] in existing:
            continue
        session.add(Template(user_id=None, **item))
        created += 1
    if created:
        await session.commit()
    return created


async def templates_count(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(Template)) or 0
