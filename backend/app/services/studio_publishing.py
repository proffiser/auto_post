"""Publication rules shared by Studio outputs and the existing scheduler."""

import re

from app.core.errors import Invalid


_TAG = re.compile(r"\w+", re.UNICODE)


def publication_rules(settings: dict | None) -> dict:
    raw = (settings or {}).get("publishing") or {}
    if not isinstance(raw, dict):
        raise Invalid("Проверьте настройки публикации", "INVALID_PUBLISHING")

    caption = raw.get("captionTemplate", "")
    if not isinstance(caption, str) or len(caption) > 4000:
        raise Invalid("Подпись должна быть текстом до 4000 символов", "INVALID_CAPTION")

    raw_tags = raw.get("requiredHashtags", "")
    if not isinstance(raw_tags, str):
        raise Invalid("Проверьте обязательные хештеги", "INVALID_HASHTAGS")
    tags: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[\s,]+", raw_tags.strip()):
        if not part:
            continue
        tag = part.removeprefix("#")
        if not _TAG.fullmatch(tag) or len(tag) > 50:
            raise Invalid(f"Некорректный хештег: {part}", "INVALID_HASHTAGS")
        if tag.casefold() not in seen:
            tags.append(tag)
            seen.add(tag.casefold())
    if len(tags) > 30:
        raise Invalid("Можно указать не больше 30 хештегов", "INVALID_HASHTAGS")

    minimum = raw.get("minDurationSec", 0)
    if isinstance(minimum, bool) or not isinstance(minimum, (int, float)) or not 0 <= minimum <= 90:
        raise Invalid("Минимальная длительность должна быть от 0 до 90 секунд", "INVALID_DURATION")
    return {"caption": caption.strip(), "hashtags": tags, "minDurationSec": float(minimum)}


def episode_caption(text: str) -> str:
    """A source-faithful draft when no text-generation service is configured."""
    transcript = re.sub(r"\s+", " ", text).strip()
    if not transcript:
        return ""
    sentences = [part.strip() for part in re.split(r"(?<=[.!?…])\s+", transcript) if part.strip()]
    candidates = [part for part in sentences if 25 <= len(part) <= 180]
    if candidates:
        return max(candidates, key=lambda part: (part.endswith("?"), part.endswith("!"), min(len(part), 110)))
    draft = sentences[0] if sentences else transcript
    return draft if len(draft) <= 180 else draft[:177].rsplit(" ", 1)[0] + "…"


def output_structure(settings: dict | None, output_id: int, *, caption_override: str | None = None) -> dict:
    rules = publication_rules(settings)
    return {
        "studioOutputId": output_id,
        **({"creativeFlowId": settings["creativeFlowId"]} if (settings or {}).get("creativeFlowId") else {}),
        **({"miningReferenceId": settings["miningReferenceId"]} if (settings or {}).get("miningReferenceId") else {}),
        "caption": rules["caption"] if caption_override is None else caption_override,
        "requiredHashtags": rules["hashtags"],
        "minDurationSec": rules["minDurationSec"],
    }


def require_duration(video) -> None:
    minimum = (video.structure_json or {}).get("minDurationSec") or 0
    if minimum and (video.duration_sec or 0) < minimum:
        raise Invalid(
            f"Ролик {video.id} короче обязательных {minimum:g} секунд",
            "VIDEO_TOO_SHORT_FOR_CAMPAIGN",
        )
