"""Озвучка (ТЗ 2.2): ElevenLabs → Yandex SpeechKit → edge-tts.

Перенос `tg_bot/services/tts_client.py` из insta_auto_men с правками из ТЗ 0.1:
добавлен ElevenLabs как основной провайдер, откат идёт по цепочке до
edge-tts — он бесплатный и без ключа, поэтому озвучка не срывается из-за
непрокинутого ключа. Pitch-shift из исходника не переносим: он был нужен
конкретному тону dark-history, а здесь голос выбирает пользователь.

Наружу — одна функция `synthesize_speech()`, всегда отдаёт путь к mp3 или None.
"""

from dataclasses import dataclass
from pathlib import Path

import httpx
from loguru import logger

from app.core.config import settings

MODULE = "video_processing"

ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
ELEVENLABS_MODEL = "eleven_multilingual_v2"
YANDEX_URL = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"

# Ограничение Yandex SpeechKit v1 на один запрос.
YANDEX_MAX_CHARS = 5000
REQUEST_TIMEOUT = 60


@dataclass(frozen=True, slots=True)
class Voice:
    """Один голос интерфейса в терминах трёх провайдеров."""

    title: str
    elevenlabs: str
    yandex: str
    edge: str


# voiceId из редактора → голоса провайдеров. Идентификаторы ElevenLabs —
# из их публичной библиотеки, переопределяются переменными ELEVENLABS_VOICE_*.
VOICES: dict[str, Voice] = {
    "ru_male_1": Voice("Мужской · глубокий", "pNInz6obpgDQGcFmaJgB", "zahar", "ru-RU-DmitryNeural"),
    "ru_male_2": Voice("Мужской · энергичный", "TxGEqnHWrfWFTfGW9XjX", "ermil", "ru-RU-DmitryNeural"),
    "ru_female_1": Voice("Женский · мягкий", "EXAVITQu4vr4xnSDxMaL", "alena", "ru-RU-SvetlanaNeural"),
    "ru_female_2": Voice("Женский · дикторский", "21m00Tcm4TlvDq8ikWAM", "jane", "ru-RU-SvetlanaNeural"),
}
DEFAULT_VOICE = VOICES["ru_male_1"]
EDGE_MULTILINGUAL_FALLBACKS = {
    "ru-RU-DmitryNeural": "en-US-AndrewMultilingualNeural",
    "ru-RU-SvetlanaNeural": "en-US-AvaMultilingualNeural",
}


def resolve_voice(voice_id: str | None) -> Voice:
    return VOICES.get((voice_id or "").strip(), DEFAULT_VOICE)


async def synthesize_speech(text: str, voice_id: str | None, output_path: Path, *, language: str | None = None) -> Path | None:
    from app.services.ai_policy import require_paid_ai_allowed
    require_paid_ai_allowed()
    """Озвучить текст. Провайдеры перебираются по порядку из ТЗ 2.2.

    Возвращает путь к mp3 или None, если не сработал ни один провайдер.
    """
    text = (text or "").strip()
    if not text:
        logger.bind(module=MODULE).warning("Озвучка: пустой текст")
        return None

    voice = resolve_voice(voice_id)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    log = logger.bind(module=MODULE)

    multilingual = language is not None and language.split("-")[0] not in {"ru", "auto"}
    edge_voice = EDGE_MULTILINGUAL_FALLBACKS.get(voice.edge, voice.edge) if multilingual else voice.edge
    providers = (
        ("ElevenLabs", _elevenlabs, settings.elevenlabs_api_key, voice.elevenlabs),
        ("Yandex", _yandex, "" if multilingual else settings.yandex_speechkit_key, voice.yandex),
        ("edge-tts", _edge, "no-key-needed", edge_voice),
    )

    for name, func, key, provider_voice in providers:
        if not key:
            log.debug(f"Озвучка: {name} пропущен — нет ключа")
            continue
        try:
            result = await func(text, provider_voice, output_path)
        except Exception as e:  # noqa: BLE001 — падение одного провайдера не должно ронять монтаж
            log.warning(f"Озвучка: {name} не сработал ({e}), пробуем следующий")
            continue
        if result:
            log.info(f"Озвучка: {name}, голос {provider_voice}, {len(text)} символов")
            return result

    log.error("Озвучка: ни один провайдер не сработал")
    return None


async def _elevenlabs(text: str, voice: str, output_path: Path) -> Path | None:
    from app.services.ai_policy import require_metered_provider
    require_metered_provider('elevenlabs')
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        response = await client.post(
            ELEVENLABS_URL.format(voice_id=voice),
            headers={"xi-api-key": settings.elevenlabs_api_key, "accept": "audio/mpeg"},
            json={"text": text, "model_id": ELEVENLABS_MODEL},
        )
    if response.status_code != 200 or not response.content:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
    output_path.write_bytes(response.content)
    return output_path


async def _yandex(text: str, voice: str, output_path: Path) -> Path | None:
    from app.services.ai_policy import require_metered_provider
    require_metered_provider('yandex')
    if len(text) > YANDEX_MAX_CHARS:
        logger.bind(module=MODULE).warning(
            f"Озвучка: текст {len(text)} символов длиннее лимита Yandex "
            f"({YANDEX_MAX_CHARS}) — API обрежет"
        )
    payload = {
        "text": text,
        "lang": "ru-RU",
        "voice": voice,
        # Эмоцию держим neutral: она валидна для всех голосов, а несовместимая
        # пара voice+emotion даёт 400.
        "emotion": "neutral",
        "speed": "1.00",
        "format": "mp3",
    }
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        response = await client.post(
            YANDEX_URL,
            data=payload,
            headers={"Authorization": f"Api-Key {settings.yandex_speechkit_key}"},
        )
    if response.status_code != 200 or not response.content:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
    output_path.write_bytes(response.content)
    return output_path


async def _edge(text: str, voice: str, output_path: Path) -> Path | None:
    """Try the selected Russian voice, then a Russian-capable multilingual voice."""
    import edge_tts

    last_error: Exception | None = None
    voices = (voice, EDGE_MULTILINGUAL_FALLBACKS[voice]) if voice in EDGE_MULTILINGUAL_FALLBACKS else (voice,)
    for candidate in voices:
        for attempt in (1, 2):
            output_path.unlink(missing_ok=True)
            try:
                await edge_tts.Communicate(text, candidate).save(str(output_path))
                if output_path.exists() and output_path.stat().st_size:
                    if candidate != voice:
                        logger.bind(module=MODULE).info(f"Озвучка: резервный голос {candidate}")
                    return output_path
                last_error = RuntimeError("edge-tts вернул пустой файл")
            except Exception as e:  # noqa: BLE001 — решение принимает вызывающая цепочка
                last_error = e
                logger.bind(module=MODULE).debug(f"edge-tts, голос {candidate}, попытка {attempt}: {e}")

    raise last_error or RuntimeError("edge-tts не отдал аудио")
