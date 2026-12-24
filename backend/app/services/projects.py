"""Сборка структуры проекта из шаблона.

Шаблон описывает монтаж в терминах ТЗ (`fragments` + `text_overlays`), а
редактор проекта работает со «сценами». Перевод между ними — здесь, чтобы обе
стороны остались при своём формате.
"""

import uuid

from app.db.models import Template

DEFAULT_AUDIO: dict = {
    "musicTag": "energetic",
    "musicVolume": 0.3,
    "voiceoverEnabled": False,
    "voiceoverText": "",
    "voiceId": "ru_male_1",
    "subtitlesEnabled": True,
    "subtitlesStyle": "Крупные белые",
}


def _scene_title(index: int, total: int) -> str:
    if index == 0:
        return "Интро"
    if index == total - 1:
        return "Заключение"
    return f"Сцена {index + 1}"


def build_scenes(template: Template | None, duration_sec: float, project_name: str) -> list[dict]:
    """Разложить длительность ролика по сценам шаблона.

    Если у шаблона свои тайминги, а пользователь загрузил ролик другой длины —
    растягиваем пропорционально, чтобы последняя сцена заканчивалась ровно на
    конце видео.
    """
    fragments = list((template.structure_json or {}).get("fragments", [])) if template else []
    if not fragments:
        fragments = [{"start_sec": 0, "end_sec": duration_sec}]

    template_span = max(
        (float(f.get("end_sec", 0)) for f in fragments),
        default=0.0,
    )
    scale = (duration_sec / template_span) if (duration_sec and template_span) else 1.0

    overlays = list((template.structure_json or {}).get("text_overlays", [])) if template else []
    total = len(fragments)
    scenes: list[dict] = []

    for i, fragment in enumerate(fragments):
        start = round(float(fragment.get("start_sec", 0)) * scale, 2)
        end = round(float(fragment.get("end_sec", 0)) * scale, 2)
        if duration_sec and i == total - 1:
            end = round(duration_sec, 2)

        overlay = next(
            (
                o
                for o in overlays
                if start <= float(o.get("start_sec", -1)) * scale < max(end, start + 0.01)
            ),
            None,
        )
        text = (overlay or {}).get("text", "")
        # Заголовок из шаблона разворачиваем сразу: сцены пользователь правит
        # руками, и видеть там {{project_name}} вместо текста незачем.
        # Остальные переменные останутся до монтажа (ТЗ 6.3).
        text = text.replace("{{project_name}}", project_name.upper())

        scenes.append(
            {
                "id": uuid.uuid4().hex[:12],
                "title": _scene_title(i, total),
                "startSec": start,
                "endSec": end,
                "type": "text_over_video" if text else "video_only",
                "text": text,
                "position": (overlay or {}).get("position", "bottom"),
                "style": "Стиль 1",
                "animation": (overlay or {}).get("animation", "fade"),
            }
        )

    return scenes


def build_structure(template: Template | None, duration_sec: float, project_name: str) -> dict:
    """Начальное содержимое `videos.structure_json` для нового проекта."""
    audio = dict(DEFAULT_AUDIO)
    music = (template.structure_json or {}).get("music") if template else None
    if music:
        audio["musicTag"] = music.get("tag", audio["musicTag"])
        audio["musicVolume"] = music.get("volume", audio["musicVolume"])
    voiceover = (template.structure_json or {}).get("voiceover") if template else None
    if voiceover:
        audio["voiceoverEnabled"] = bool(voiceover.get("text"))
        audio["voiceoverText"] = voiceover.get("text", "")
        audio["voiceId"] = voiceover.get("voice_id", audio["voiceId"])

    # Подпись переменные сохраняет как есть: {{account_name}} станет именем
    # аккаунта при планировании, когда будет известно, куда уходит ролик.
    caption = (template.caption_template if template else "") or ""

    return {
        "scenes": build_scenes(template, duration_sec, project_name),
        "audio": audio,
        "caption": caption,
        "hashtags": list(template.hashtags) if template else [],
        # Значения пользовательских переменных: {{game_name}}, {{bonus}}, свои.
        "variables": {},
        # Исходная структура шаблона — её читает монтаж из Фазы 2.
        "template": (template.structure_json if template else {}) or {},
    }
