"""Схемы проектов и шаблонов.

«Проект» в интерфейсе — строка таблицы `videos` (см. комментарий в моделях).
Сцены, аудио, подпись и хештеги живут в `videos.structure_json`, потому что
это правки поверх шаблона, а не самостоятельные сущности.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field

from app.db.models import ProcessMode, Template, Video, VideoStatus
from app.schemas.common import CamelModel
from app.services import templating

ProjectStatus = Literal["draft", "processing", "ready", "error", "scheduled", "archived"]
SceneType = Literal["text_over_video", "video_only", "text_only", "transition"]
TextPosition = Literal["top", "center", "bottom"]
TextAnimation = Literal["fade", "slide_left", "slide_up", "zoom", "typewriter", "none"]
MusicTag = Literal["energetic", "calm", "gaming", "none"]


class Scene(CamelModel):
    id: str
    title: str = ""
    start_sec: float = 0
    end_sec: float = 0
    type: SceneType = "text_over_video"
    text: str = ""
    position: TextPosition = "bottom"
    style: str = "Стиль 1"
    animation: TextAnimation = "fade"


class ProjectAudio(CamelModel):
    music_tag: MusicTag = "energetic"
    music_volume: float = 0.3
    voiceover_enabled: bool = False
    voiceover_text: str = ""
    voice_id: str = "ru_male_1"
    subtitles_enabled: bool = True
    subtitles_style: str = "Крупные белые"


OverlayKind = Literal["corner", "lower_third"]
OverlayZone = Literal[
    "top-left", "top-center", "top-right",
    "middle-left", "center", "middle-right",
    "bottom-left", "bottom-center", "bottom-right",
]


class TextOverlaySpec(CamelModel):
    """Текстовая надпись базового маршрута (`structure_json["overlays"]`).

    Отдельно от `Scene`: у сцены тайминг привязан к фрагменту монтажа, здесь
    окно показа своё. Каталог пресетов — `services/text_overlays.PRESETS`,
    `color` и `font_size` перебивают выбранный пресет поштучно.
    """

    text: str = Field(min_length=1)
    type: OverlayKind = "corner"
    zone: OverlayZone = "top-left"
    start_sec: float = 0
    end_sec: float = 0
    style_preset: str = "Минимал белый"
    # Вторая строка нижней трети: роль, титул.
    subtitle: str = ""
    fade_in: bool = False
    fade_out: bool = False
    color: str | None = None
    font_size: int | None = None


class ImageOverlaySpec(CamelModel):
    """Картинка поверх кадра: логотип, водяной знак, баннер.

    Живёт в том же `structure_json["overlays"]`, что и надписи, и отличается
    от них полем `type`. Общий список, а не свой ключ: слои у ролика одни, и
    их порядок — это порядок списка.

    Размер задаётся долей ширины кадра, а не пикселями: `size_pct=15` означает
    одно и то же на 1080×1920 и на любом другом разрешении, куда проект
    переедет. Высота считается по пропорциям исходника.
    """

    type: Literal["image"] = "image"
    # id записи в `overlay_assets`, ответ POST /overlay-assets.
    asset_id: str = Field(min_length=1)
    zone: OverlayZone = "top-right"
    # Ширина как процент ширины кадра. Больше 100 — картинка шире кадра,
    # обрежется краем; это законный приём для баннера «в обрез».
    size_pct: float = Field(default=20, gt=0, le=1000)
    opacity: float = Field(default=1.0, ge=0, le=1)
    start_sec: float = 0
    end_sec: float = 0
    # Баннер во всю ширину кадра: зона тогда задаёт только строку.
    full_width: bool = False
    fade_in: bool = False
    fade_out: bool = False


class TickerOverlaySpec(CamelModel):
    """Бегущая строка: промо-текст, едущий поперёк кадра.

    По умолчанию крутится по кругу всё окно показа — иначе зритель, включивший
    ролик с середины, промо-строку просто не увидит. `loop=false` оставляет
    один проход.

    Скорость задаётся в пикселях в секунду: это переносимо между разрешениями
    и предсказуемо на глаз. 120 px/s — примерно девять секунд на пересечение
    кадра. `min_repeats` — альтернатива: «пройти не меньше N раз за окно»,
    скорость тогда считается сама и `speed_px` не используется.
    """

    type: Literal["ticker"] = "ticker"
    text: str = Field(min_length=1)
    # Строка всегда во всю ширину, поэтому от зоны действует только строка
    # (верх/середина/низ) — как у баннера с `full_width`.
    zone: OverlayZone = "bottom-center"
    start_sec: float = 0
    end_sec: float = 0
    speed_px: float = Field(default=120, gt=0, le=2000)
    min_repeats: float | None = Field(default=None, gt=0, le=50)
    loop: bool = True
    style_preset: str = "Тёмная полоса"
    color: str | None = None
    font_size: int | None = None


class ProgressOverlaySpec(CamelModel):
    """Прогресс-бар: сколько осталось до конца ролика.

    Окно по умолчанию — весь ролик; в этом и смысл полосы. `start_sec`/
    `end_sec` оставлены как опция, но бар на сегмент нужен редко.
    """

    type: Literal["progress"] = "progress"
    start_sec: float = 0
    end_sec: float = 0
    # У самой кромки кадра, без безопасного поля: так эту полосу и ждут.
    # Верх по умолчанию — внизу Instagram рисует свою подпись.
    position: Literal["top", "bottom"] = "top"
    style_preset: str = "Минимал"
    height: int | None = Field(default=None, gt=0, le=200)
    color: str | None = None
    # Пустая строка — «без дорожки», null — «как в пресете».
    track_color: str | None = None


# Один список оверлеев на четыре типа. Дискриминатор по `type` нужен явно: без
# него pydantic перебирал бы варианты по очереди, и картинка с опечаткой в
# поле молча уезжала бы в разбор надписи с невнятной жалобой на `text`.
OverlaySpec = Annotated[
    TextOverlaySpec | ImageOverlaySpec | TickerOverlaySpec | ProgressOverlaySpec,
    Field(discriminator="type"),
]


class OverlayAssetOut(CamelModel):
    """Загруженная картинка-ассет."""

    id: str
    file_name: str
    width: int
    height: int
    size_mb: float
    project_id: str | None = None


class ProjectCreate(CamelModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    template_id: str | None = None
    account_id: str | None = None
    source_file_name: str = ""
    source_size_mb: float = 0
    duration_sec: float = 0
    # Заполняется, если фронтенд запомнил id из ответа /videos/upload.
    # Пусто — свяжем загрузку по имени файла (см. routes/projects.py).
    video_id: str | None = None
    # Настройки звука из мастера. Пусто — берём из шаблона.
    audio: "ProjectAudio | None" = None
    # Что делать с роликом. По умолчанию — только подготовка к публикации:
    # основной сценарий это «залил готовый файл и опубликовал», и полный
    # монтаж в нём лишний перекод, который вдобавок занимает единственный
    # слот обработки. Монтаж включается явно, галочкой в мастере.
    process_mode: ProcessMode = ProcessMode.base


class ProjectPatch(CamelModel):
    name: str | None = None
    description: str | None = None
    account_id: str | None = None
    duration_sec: float | None = None
    scenes: list[Scene] | None = None
    # Текстовые надписи базового маршрута. Пустой список — законное значение:
    # так надписи снимаются, и ролик снова проходит как чистая нормализация.
    overlays: list[OverlaySpec] | None = None
    audio: ProjectAudio | None = None
    caption: str | None = None
    hashtags: list[str] | None = None
    # Значения переменных шаблона: {{game_name}}, {{bonus}} и любые свои (ТЗ 6.3).
    variables: dict[str, str] | None = None


class BulkProjectPatch(CamelModel):
    """Массовое редактирование (ТЗ 6.2): одна правка на несколько проектов."""

    project_ids: list[str] = Field(min_length=1)
    caption: str | None = None
    hashtags: list[str] | None = None
    variables: dict[str, str] | None = None
    audio: ProjectAudio | None = None
    account_id: str | None = None
    # Сменить шаблон — значит пересобрать сцены заново, поэтому отдельный флаг.
    template_id: str | None = None


class ProjectOut(CamelModel):
    id: str
    name: str
    description: str
    account_id: str | None
    duration_sec: float
    status: ProjectStatus
    created_at: datetime
    progress: int | None = None
    error_message: str | None = None
    source_file_name: str | None = None
    source_size_mb: float | None = None
    source_available: bool = False
    # Ссылка на смонтированный ролик — её проигрывает предпросмотр в редакторе.
    video_url: str | None = None
    scenes: list[Scene] = []
    audio: ProjectAudio = ProjectAudio()
    caption: str = ""
    hashtags: list[str] = []
    variables: dict[str, str] = {}
    # Переменные, встреченные в подписи и сценах: интерфейс подсказывает по ним,
    # что осталось заполнить. Только для чтения.
    used_variables: list[str] = []
    # Каким маршрутом обрабатывается ролик: `base` — только подготовка к
    # публикации, `full` — монтаж по структуре.
    process_mode: ProcessMode = ProcessMode.base
    # Место в общей очереди на обработку, если проект её ещё ждёт. None —
    # обработка уже идёт либо проект не в работе вовсе. Нужно, чтобы
    # стоящий в очереди ролик не выглядел зависшим на нуле процентов.
    queue_position: int | None = None

    @classmethod
    def of(
        cls,
        video: Video,
        *,
        has_scheduled_posts: bool = False,
        queue_position: int | None = None,
    ) -> "ProjectOut":
        from app.services.storage import storage

        structure = video.structure_json or {}
        status: ProjectStatus
        if video.status is VideoStatus.uploaded:
            status = "draft"
        elif video.status is VideoStatus.ready and has_scheduled_posts:
            status = "scheduled"
        else:
            status = video.status.value  # type: ignore[assignment]

        return cls(
            id=str(video.id),
            name=video.name,
            description=video.description,
            account_id=str(video.account_id) if video.account_id else None,
            duration_sec=video.duration_sec,
            status=status,
            created_at=video.created_at,
            progress=video.progress if video.status is VideoStatus.processing else None,
            error_message=video.error_message,
            source_file_name=video.source_filename or None,
            source_size_mb=video.source_size_mb or None,
            source_available=bool(video.source_path and storage.exists(video.source_path)),
            video_url=f"/api/videos/{video.id}/file" if video.processed_path else None,
            scenes=[Scene.model_validate(s) for s in structure.get("scenes", [])],
            audio=ProjectAudio.model_validate(structure.get("audio", {})),
            caption=structure.get("caption", ""),
            hashtags=list(structure.get("hashtags", [])),
            variables={str(k): str(v) for k, v in (structure.get("variables") or {}).items()},
            used_variables=_used_variables(structure),
            process_mode=video.process_mode,
            queue_position=queue_position,
        )


def _used_variables(structure: dict) -> list[str]:
    """Имена переменных из подписи и текстов сцен, кроме встроенных."""
    texts = [structure.get("caption", "")]
    texts += [scene.get("text", "") for scene in structure.get("scenes", [])]

    names: set[str] = set()
    for text in texts:
        names |= templating.used_in(text)
    return sorted(names - set(templating.BUILTIN_NAMES))


class TemplateOut(CamelModel):
    id: str
    name: str
    scenes_count: int
    duration_sec: float
    description: str
    accent: str
    # Подпись и хештеги, которые шаблон даст публикации. Нужны интерфейсу:
    # при массовой загрузке шаблон выбирают ровно ради них, и человек должен
    # видеть, что именно уйдёт в описание, а не угадывать по названию.
    caption_template: str
    hashtags: list[str]

    @classmethod
    def of(cls, template: Template) -> "TemplateOut":
        fragments = (template.structure_json or {}).get("fragments", [])
        duration = sum(
            max(0.0, float(f.get("end_sec", 0)) - float(f.get("start_sec", 0)))
            for f in fragments
        )
        return cls(
            id=str(template.id),
            name=template.name,
            scenes_count=len(fragments),
            duration_sec=duration,
            description=template.description,
            accent=template.accent,
            caption_template=template.caption_template or "",
            hashtags=[str(t) for t in (template.hashtags or [])],
        )


class TemplateIn(CamelModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    accent: str = "accent"
    structure_json: dict = {}
    caption_template: str = ""
    hashtags: list[str] = []


class UploadResult(CamelModel):
    """Ответ /videos/upload — формат из frontend/src/lib/api.ts."""

    id: str
    file_name: str
    size_mb: float
    duration_sec: float
    format: str


class ProcessRequest(CamelModel):
    """Тело /videos/{id}/process. Пустое тело = только подготовка к публикации.

    `base` — только приведение к формату Reels, без нарезки и оверлеев;
    его шлёт раздел «Монтаж». Режим уезжает в `videos.process_mode`, оттуда
    его читает задача — подробности в `ProcessMode`.
    """

    mode: ProcessMode = ProcessMode.base


class VideoStatusOut(CamelModel):
    id: str
    status: VideoStatus
    progress: int
    error_message: str | None = None
    processed_path: str | None = None
    process_mode: ProcessMode = ProcessMode.full
