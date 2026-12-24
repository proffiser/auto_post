"""Explicit video transforms used by Studio's existing render queue."""

from pathlib import Path
import hashlib
import json

from pydantic import BaseModel, Field, ValidationError

from app.core.errors import Invalid
from app.services import ffmpeg as ff


class UniqueSettings(BaseModel):
    speed: float = Field(1, ge=0.8, le=1.25)
    mirror: bool = False
    zoom: float = Field(1, ge=1, le=1.2)
    brightness: float = Field(0, ge=-0.1, le=0.1)
    saturation: float = Field(1, ge=0.8, le=1.2)


def read_settings(settings: dict) -> UniqueSettings:
    try:
        return UniqueSettings.model_validate(settings.get("uniquization") or {})
    except ValidationError:
        raise Invalid("Проверьте настройки уникализатора", "INVALID_UNIQUIZATION") from None


def signature(settings: dict) -> str:
    values = {key: value for key, value in settings.items() if key not in {"queue_paused", "publishing"}}
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


async def apply(source: Path, target: Path, settings: UniqueSettings) -> Path:
    if settings == UniqueSettings():
        return source
    info = await ff.probe(source)
    filters = []
    if settings.mirror:
        filters.append("hflip")
    if settings.zoom != 1:
        filters.append(f"crop=trunc(iw/{settings.zoom}/2)*2:trunc(ih/{settings.zoom}/2)*2,scale={ff.IG_WIDTH}:{ff.IG_HEIGHT}")
    if settings.brightness != 0 or settings.saturation != 1:
        filters.append(f"eq=brightness={settings.brightness}:saturation={settings.saturation}")
    if settings.speed != 1:
        filters.append(f"setpts=PTS/{settings.speed}")
    args = [ff.ffmpeg_bin(), "-nostdin", "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?"]
    if filters:
        args += ["-vf", ",".join(filters)]
    if info.has_audio and settings.speed != 1:
        args += ["-af", f"atempo={settings.speed}"]
    args += [*ff.ig_video_args(), *ff.ig_audio_args(), "-movflags", "+faststart", "-y", str(target)]
    await ff.run(args, timeout=600, what="уникализация видео")
    return target
