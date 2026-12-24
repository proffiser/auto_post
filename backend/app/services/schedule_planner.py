"""Раскладка пачки видео по времени: расчёт расписания перед постингом.

Что это. Пользователь даёт пачку готовых роликов, аккаунт и правило
распределения — модуль считает времена и, если пользователь подтвердил,
создаёт публикации со `scheduled_time`. Дальше их подхватывает обычный
`scan_due_posts`; исполнение здесь не трогается вовсе.

Почему отдельный слой, а не расширение `schedule_bulk`. Тот решает обратную
задачу: **один** ролик на **несколько** аккаунтов со сдвигом. Здесь много
роликов на один аккаунт, и вся сложность — в потолках и в том, чтобы времена
не выглядели машинными.

**Два потолка, и они разной природы.**

*Площадка* ограничена промежутком: не чаще раза в час. Счётчик «столько-то в
сутки» здесь хуже — он слепнет на стыке суток, разрешая два поста подряд в
23:59 и 00:01.

*Прогрев* ограничен числом за день: `WARMUP_RAMP` даёт 1, 2, 3 публикации по
дням жизни аккаунта. Важная тонкость: раскладка смотрит в будущее, поэтому
ступень считается **на дату каждого дня расписания**, а не на сегодня. Иначе
пачка на десять дней вперёд получила бы сегодняшнюю единицу на все дни.

**Потолок не режет молча.** Если правило просит больше, чем позволено, мы не
выбрасываем лишнее и не сжимаем расписание — пересчитываем под потолок и
возвращаем предупреждение с обеими величинами: сколько в день выходит и на
сколько дней растянется.

**Слоты по умолчанию — общие часы, а не персональные.** Метрик аудитории у
нас нет, подобрать время под конкретный аккаунт нечем. Предложение помечается
как общее; выдавать его за персональную оптимизацию было бы обманом.
"""

import math
import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import Account, AccountStatus, Post, PostStatus, Video
from app.services import warmup

MODULE = "schedule"

# Насколько вперёд сдвигается старт, если пользователь задал его в прошлом.
# Не в «сейчас»: пока идёт расчёт и подтверждение, «сейчас» успевает стать
# прошлым, и первая публикация уходила бы задним числом.
СДВИГ_ВПЕРЁД = timedelta(minutes=5)

# Внутри скольких часов раскидываются публикации одного дня в режиме
# «M раз в день». Не 24: сутки целиком означают публикации ночью и переезд
# последней за полночь, из-за которого счёт дней перестаёт сходиться с тем,
# что просил пользователь.
ОКНО_АКТИВНОСТИ_Ч = 12.0


# Статусы, на которые вообще имеет смысл ставить публикацию.
# `warming_up` сюда входит: прогрев ограничивает темп, а не запрещает постить.
ГОДНЫЕ_СТАТУСЫ = (AccountStatus.active, AccountStatus.warming_up)


class ScheduleError(ValueError):
    """Правило раскладки не годится. Текст показывается пользователю."""


@dataclass(slots=True)
class Правило:
    """Что просил пользователь.

    `per_day` и `span_days` связаны: задаётся любой один, второй считается.
    Заданы оба — второй пересчитывается, и это отмечается предупреждением:
    молча предпочесть одно другому значит соврать про то, что применилось.
    """

    mode: str = "interval"                    # interval | slots
    every_hours: float | None = None          # для interval
    per_day: int | None = None
    span_days: int | None = None
    slots: list[time] = field(default_factory=list)   # для slots
    weekdays: list[int] | None = None         # 0 — понедельник
    randomize_minutes: int | None = None
    # Разводить ли новые публикации с теми, что уже стоят у аккаунта.
    # По умолчанию да: пачка про то, чтобы аккаунт публиковал ровно, а не про
    # то, чтобы к вечеру у него случайно оказалось четыре поста подряд.
    avoid_existing: bool = True
    # Каким промежутком отходить от чужих публикаций. Пусто — тем же, что и
    # внутри пачки: правило площадки одно и то же, откуда бы пост ни взялся.
    existing_gap_minutes: int | None = None


@dataclass(slots=True)
class Пункт:
    video_id: int
    scheduled_time: datetime


@dataclass(slots=True)
class План:
    пункты: list[Пункт]
    per_day: int
    span_days: int
    предупреждения: list[str] = field(default_factory=list)
    слоты_свои: bool = True          # False — предложены нами
    слоты: list[time] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "items": [
                {"videoId": п.video_id, "scheduledTime": п.scheduled_time.isoformat()}
                for п in self.пункты
            ],
            "perDay": self.per_day,
            "spanDays": self.span_days,
            "warnings": list(self.предупреждения),
            "slots": [с.strftime("%H:%M") for с in self.слоты],
            "slotsAreDefault": not self.слоты_свои,
            "slotsNote": (
                ""
                if self.слоты_свои
                else "Общие активные часы, не подобранные под вашу аудиторию: "
                     "статистики для подбора пока нет."
            ),
        }


# ── Пачка на несколько аккаунтов ────────────────────────────────────────────
#
# Расчёт остаётся поаккаунтным, и это не перестраховка. Оба потолка привязаны
# к аккаунту: ступень прогрева считается от даты его создания, промежуток
# между публикациями — тоже его. Общая раскладка «на всех» подогнала бы под
# одно число аккаунт, заведённый вчера, и аккаунт, которому полгода: первому
# это перебор, второму — необоснованное занижение.

# Как разложить ролики по аккаунтам.
РАСПРЕДЕЛИТЬ = "spread"   # каждый ролик выходит один раз, аккаунты делят пачку
РАЗМНОЖИТЬ = "copy"       # каждый ролик выходит на каждом аккаунте
РЕЖИМЫ = (РАСПРЕДЕЛИТЬ, РАЗМНОЖИТЬ)


@dataclass(slots=True)
class ПланАккаунта:
    account: Account
    план: План


@dataclass(slots=True)
class ПланПачки:
    """Расчёт по каждому аккаунту плюс сведённый ответ.

    Форма ответа на один аккаунт не меняется: планировщик начинался с него,
    и ломать существующие вызовы ради множественного случая незачем.
    """

    части: list[ПланАккаунта]
    режим: str = РАСПРЕДЕЛИТЬ
    предупреждения: list[str] = field(default_factory=list)

    @property
    def всего(self) -> int:
        return sum(len(ч.план.пункты) for ч in self.части)

    def as_dict(self) -> dict:
        пункты: list[tuple[datetime, dict]] = []
        for часть in self.части:
            логин = часть.account.login
            for п in часть.план.пункты:
                пункты.append((
                    п.scheduled_time,
                    {
                        "videoId": п.video_id,
                        "scheduledTime": п.scheduled_time.isoformat(),
                        "accountId": str(часть.account.id),
                        "accountLogin": логин,
                    },
                ))
        пункты.sort(key=lambda пара: пара[0])

        # Предупреждения адресные: при нескольких аккаунтах «аккаунт на
        # прогреве» без имени не говорит ничего — непонятно, про кого речь.
        именовать = len(self.части) > 1
        замечания = list(self.предупреждения)
        for часть in self.части:
            for текст in часть.план.предупреждения:
                замечания.append(
                    f"@{часть.account.login}: {текст}" if именовать else текст
                )

        первый = self.части[0].план if self.части else None
        даты = [м for м, _ in пункты]
        общий_span = (
            max(1, (даты[-1].date() - даты[0].date()).days + 1) if даты else 1
        )

        итог = {
            "items": [тело for _, тело in пункты],
            # На один аккаунт — его собственный темп, как было раньше.
            # На несколько — самый плотный из аккаунтов: это то число, по
            # которому пользователь оценивает нагрузку.
            "perDay": max((ч.план.per_day for ч in self.части), default=1),
            "spanDays": общий_span,
            "warnings": замечания,
            "slots": [с.strftime("%H:%M") for с in (первый.слоты if первый else [])],
            "slotsAreDefault": not (первый.слоты_свои if первый else True),
            "slotsNote": (
                ""
                if (первый.слоты_свои if первый else True)
                else "Общие активные часы, не подобранные под вашу аудиторию: "
                     "статистики для подбора пока нет."
            ),
            "distribution": self.режим,
            "total": self.всего,
            "accounts": [
                {
                    "accountId": str(ч.account.id),
                    "login": ч.account.login,
                    "platform": ч.account.platform.value,
                    "count": len(ч.план.пункты),
                    "perDay": ч.план.per_day,
                    "spanDays": ч.план.span_days,
                    "warnings": list(ч.план.предупреждения),
                }
                for ч in self.части
            ],
        }
        return итог


async def _занятые_времена(
    session: AsyncSession, account: Account, не_раньше: datetime
) -> list[datetime]:
    """Когда у аккаунта уже стоят публикации.

    Берём только запланированные и только будущие относительно старта пачки:
    опубликованное сдвигать нечего, а прошлое не мешает.
    """
    строки = await session.scalars(
        select(Post.scheduled_time).where(
            Post.account_id == account.id,
            Post.status == PostStatus.scheduled,
            Post.scheduled_time >= не_раньше,
        )
    )
    return sorted(м if м.tzinfo else м.replace(tzinfo=UTC) for м in строки)


def _обойти_занятые(
    времена: list[datetime], занятые: list[datetime], промежуток: timedelta
) -> tuple[list[datetime], int]:
    """Отодвинуть наши публикации от уже стоящих у аккаунта.

    Раньше планировщик разводил только собственные времена и не смотрел, что
    уже лежит в календаре: пачка могла встать вплотную к посту, поставленному
    вчера вручную, и аккаунт получал два выхода подряд.

    Двигаем только вперёд. Назад нельзя — там начало пачки, а за ним прошлое.
    Возвращаем ещё и число сдвинутых: молча менять запрошенное время неправильно,
    пользователь должен увидеть, что расписание поехало.
    """
    if not занятые or промежуток <= timedelta():
        return времена, 0

    итог: list[datetime] = []
    предыдущее: datetime | None = None
    сдвинуто = 0

    for момент in времена:
        текущий = момент
        # Цикл, а не один проход: отодвинувшись от одной чужой публикации,
        # можно упереться в следующую, а та — сдвинуть нас к третьей.
        while True:
            двигали = False
            if предыдущее is not None and текущий - предыдущее < промежуток:
                текущий = предыдущее + промежуток
                двигали = True
            for чужой in занятые:
                if abs(текущий - чужой) < промежуток:
                    текущий = чужой + промежуток
                    двигали = True
            if not двигали:
                break
        if текущий != момент:
            сдвинуто += 1
        итог.append(текущий)
        предыдущее = текущий

    return итог, сдвинуто


def _раздать(video_ids: list[int], сколько: int) -> list[list[int]]:
    """Разложить ролики по аккаунтам по очереди.

    По кругу, а не блоками подряд: при делении блоками первому аккаунту
    достаётся начало пачки целиком, и если ролики отсортированы по важности
    (а их обычно грузят именно так), остальным уходят одни хвосты.
    """
    доли: list[list[int]] = [[] for _ in range(сколько)]
    for индекс, video_id in enumerate(video_ids):
        доли[индекс % сколько].append(video_id)
    return доли


def _сдвиг_аккаунта(индекс: int, всего: int) -> timedelta:
    """Насколько сдвинуть старт этого аккаунта относительно остальных.

    Без сдвига несколько аккаунтов выстрелят в одну и ту же минуту — почерк,
    по которому ферму видно без всякого анализа содержимого. Раскладываем их
    внутри одного минимального промежутка: он и так соблюдается у каждого
    аккаунта, поэтому расписание от этого не «поедет».
    """
    if всего < 2:
        return timedelta()
    шаг = max(1, settings.posts_min_gap_minutes) / всего
    return timedelta(minutes=шаг * индекс)


# ── Разбор входа ────────────────────────────────────────────────────────────


def разобрать_слоты(строка: str) -> list[time]:
    """«10:00,14:00» → список времён. Пустые куски пропускаем."""
    итог: list[time] = []
    for кусок in (строка or "").split(","):
        кусок = кусок.strip()
        if not кусок:
            continue
        try:
            часы, минуты = кусок.split(":")
            итог.append(time(int(часы), int(минуты)))
        except (ValueError, TypeError) as e:
            raise ScheduleError(f"Не разобрать время слота: {кусок!r}") from e
    return итог


def слоты_по_умолчанию() -> list[time]:
    return разобрать_слоты(settings.schedule_default_slots)


# ── Потолки ─────────────────────────────────────────────────────────────────


def потолок_по_промежутку() -> int:
    """Сколько публикаций влезает в сутки при заданном минимальном промежутке."""
    промежуток = max(1, settings.posts_min_gap_minutes)
    return max(1, (24 * 60) // промежуток)


def потолок_прогрева(account: Account, день: date) -> int | None:
    """Ступень прогрева на конкретную дату. None — ограничений нет.

    Считаем именно на дату, а не на сегодня: расписание смотрит вперёд, и
    аккаунт к пятому дню пачки будет уже не тем новичком, что сейчас.
    """
    # Конец дня, а не полдень: аккаунт может быть создан сегодня вечером, и
    # тогда полдень окажется РАНЬШЕ создания. Разница выходит отрицательной,
    # и `daily_limit` честно отвечает «ограничений нет» — ступень прогрева
    # молча не применяется.
    момент = datetime.combine(день, time(23, 59), tzinfo=UTC)
    return warmup.daily_limit(account, момент)


# ── Расчёт ──────────────────────────────────────────────────────────────────


def _связать(всего: int, правило: Правило, шагов_в_день: int) -> tuple[int, int, list[str]]:
    """Свести per_day и span_days к паре согласованных чисел."""
    заметки: list[str] = []
    per_day, span = правило.per_day, правило.span_days

    if per_day and span:
        посчитано = math.ceil(всего / per_day)
        if посчитано != span:
            заметки.append(
                f"Заданы и per_day={per_day}, и span_days={span}; они не сходятся "
                f"на {всего} роликах — беру per_day, растянется на {посчитано} дн."
            )
        span = посчитано
    elif per_day:
        span = math.ceil(всего / per_day)
    elif span:
        if span <= 0:
            raise ScheduleError("span_days должен быть больше нуля")
        per_day = math.ceil(всего / span)
    else:
        per_day = max(1, шагов_в_день)
        span = math.ceil(всего / per_day)

    return max(1, per_day), max(1, span), заметки


def _разброс(момент: datetime, минут: int) -> datetime:
    if минут <= 0:
        return момент
    # Секунды тоже случайные: ровные :00 секунд так же машинны, как ровные
    # минуты, просто заметны только в базе.
    return момент + timedelta(
        minutes=random.uniform(-минут, минут), seconds=random.uniform(0, 59)
    )


def _раздвинуть(времена: list[datetime]) -> list[datetime]:
    """Развести соседние публикации на минимальный промежуток.

    Разброс может свести две публикации ближе, чем позволено: если посты
    стоят ровно через час и каждый гуляет на ±10 минут, между ними может
    остаться сорок. Поэтому после разброса пара проверяется и при нужде
    отодвигается — вперёд, чтобы не залезть в уже прошедшее время.
    """
    промежуток = timedelta(minutes=settings.posts_min_gap_minutes)
    итог: list[datetime] = []
    for момент in sorted(времена):
        if итог and момент - итог[-1] < промежуток:
            момент = итог[-1] + промежуток
        итог.append(момент)
    return итог


def _времена_интервалом(
    начало: datetime, всего: int, правило: Правило, per_day: int
) -> list[datetime]:
    """Шаг задан явно или выводится из «столько-то раз в день»."""
    if правило.every_hours:
        шаг = timedelta(hours=правило.every_hours)
        return [начало + шаг * i for i in range(всего)]

    # «M раз в день»: раскидываем внутри ОКНА АКТИВНОСТИ, а не по всем суткам.
    #
    # Ровное деление 24 часов ломает счёт дней: пять публикаций с шагом 4.8 ч
    # занимают ровно сутки, и последняя уезжает в следующую календарную дату.
    # Пачка из 50 по 5 в день растягивалась на одиннадцать дней вместо десяти,
    # а пользователь просил именно «пять в день».
    #
    # Окно к тому же ближе к жизни: человек не публикует в четыре утра.
    шаг = timedelta(hours=ОКНО_АКТИВНОСТИ_Ч / per_day) if per_day > 1 else timedelta(0)
    времена: list[datetime] = []
    for i in range(всего):
        день, место = divmod(i, per_day)
        времена.append(начало + timedelta(days=день) + шаг * место)
    return времена


def _времена_слотами(
    начало: datetime, всего: int, слоты: list[time], weekdays: list[int] | None
) -> list[datetime]:
    """По слотам по кругу: заполнили день — переходим к следующему."""
    времена: list[datetime] = []
    текущий = начало.date()
    # Первый день заполняем только теми слотами, что ещё не прошли: иначе
    # первая публикация уехала бы в прошлое.
    первый = True
    защита = 0
    while len(времена) < всего and защита < 3650:
        защита += 1
        if weekdays and текущий.weekday() not in weekdays:
            текущий += timedelta(days=1)
            первый = False
            continue
        for слот in слоты:
            момент = datetime.combine(текущий, слот, tzinfo=UTC)
            if первый and момент < начало:
                continue
            времена.append(момент)
            if len(времена) >= всего:
                break
        текущий += timedelta(days=1)
        первый = False
    return времена


async def построить(
    session: AsyncSession,
    *,
    account: Account,
    video_ids: list[int],
    start_at: datetime,
    правило: Правило,
) -> План:
    """Рассчитать расписание. Публикаций не создаёт."""
    if not video_ids:
        raise ScheduleError("Пачка пуста: нечего раскладывать")

    предупреждения: list[str] = []

    начало = start_at if start_at.tzinfo else start_at.replace(tzinfo=UTC)
    сейчас = datetime.now(UTC)
    if начало < сейчас:
        начало = сейчас + СДВИГ_ВПЕРЁД
        предупреждения.append(
            "Начало было в прошлом — сдвинул на ближайшее будущее, "
            "публиковать задним числом нельзя."
        )

    слоты = list(правило.slots)
    слоты_свои = bool(слоты)
    if правило.mode == "slots" and not слоты:
        raise ScheduleError("Режим слотов выбран, а сами слоты не заданы")
    if not слоты:
        слоты = слоты_по_умолчанию()

    шагов_в_день = (
        len(слоты)
        if правило.mode == "slots"
        else (max(1, round(24 / правило.every_hours)) if правило.every_hours else len(слоты))
    )
    per_day, span, заметки = _связать(len(video_ids), правило, шагов_в_день)
    предупреждения.extend(заметки)

    # Потолок площадки.
    по_промежутку = потолок_по_промежутку()
    if per_day > по_промежутку:
        предупреждения.append(
            f"Площадка позволяет не чаще раза в "
            f"{settings.posts_min_gap_minutes} мин — это {по_промежутку} публикаций "
            f"в сутки; ставлю {по_промежутку} вместо {per_day}."
        )
        per_day = по_промежутку
        span = math.ceil(len(video_ids) / per_day)

    # Потолок прогрева: считаем по первому дню расписания, но предупреждаем
    # честно — ступень будет расти, и хвост пачки пойдёт быстрее.
    ступень = потолок_прогрева(account, начало.date())
    if ступень is not None and per_day > ступень:
        предупреждения.append(
            f"Аккаунт на прогреве: в этот день ему разрешено {ступень} "
            f"публикаций, а не {per_day}. Ставлю {ступень}, пачка растянется."
        )
        per_day = max(1, ступень)
        span = math.ceil(len(video_ids) / per_day)

    if правило.mode == "slots":
        # Слотов может быть больше, чем позволено в день: берём первые.
        рабочие = слоты[:per_day] if per_day < len(слоты) else слоты
        времена = _времена_слотами(начало, len(video_ids), рабочие, правило.weekdays)
    else:
        времена = _времена_интервалом(начало, len(video_ids), правило, per_day)

    разброс = (
        settings.schedule_randomize_minutes
        if правило.randomize_minutes is None
        else правило.randomize_minutes
    )
    времена = _раздвинуть([_разброс(м, разброс) for м in времена])
    # Раздвигание могло вынести первую публикацию назад относительно старта
    # только в одном случае — если разброс увёл её в минус.
    if времена and времена[0] < начало:
        сдвиг = начало - времена[0]
        времена = [м + сдвиг for м in времена]

    # Последним шагом расходимся с тем, что у аккаунта уже стоит. Именно
    # последним: разброс и раздвигание работают с нашими временами, и обходить
    # чужие до них значило бы обходить не те точки, что попадут в базу.
    if правило.avoid_existing and времена:
        чужой_промежуток = timedelta(
            minutes=(
                settings.posts_min_gap_minutes
                if правило.existing_gap_minutes is None
                else правило.existing_gap_minutes
            )
        )
        занятые = await _занятые_времена(session, account, начало - чужой_промежуток)
        времена, сдвинуто = _обойти_занятые(времена, занятые, чужой_промежуток)
        if сдвинуто:
            предупреждения.append(
                f"У аккаунта уже стоят публикации — {сдвинуто} из пачки сдвинул "
                f"вперёд, чтобы не вставать вплотную."
            )

    фактический_span = max(1, (времена[-1].date() - времена[0].date()).days + 1)
    return План(
        пункты=[Пункт(v, t) for v, t in zip(video_ids, времена, strict=False)],
        per_day=per_day,
        span_days=фактический_span,
        предупреждения=предупреждения,
        слоты_свои=слоты_свои,
        слоты=слоты,
    )


async def построить_много(
    session: AsyncSession,
    *,
    accounts: list[Account],
    video_ids: list[int],
    start_at: datetime,
    правило: Правило,
    режим: str = РАСПРЕДЕЛИТЬ,
    пропускать_неактивные: bool = True,
) -> ПланПачки:
    """Рассчитать пачку на несколько аккаунтов. Публикаций не создаёт.

    Каждому аккаунту — свой прогон `построить`: со своей ступенью прогрева,
    своим промежутком и своим стартовым сдвигом. Сшивается это уже в ответе.
    """
    if not accounts:
        raise ScheduleError("Не выбран ни один аккаунт")
    if режим not in РЕЖИМЫ:
        raise ScheduleError(f"Неизвестный режим раздачи: {режим!r}")
    if not video_ids:
        raise ScheduleError("Пачка пуста: нечего раскладывать")

    общие: list[str] = []

    # Отсев неактивных идёт ДО раздачи роликов: доли считаются от числа
    # аккаунтов, и посчитать их на тех, кому мы всё равно не поставим, значит
    # оставить часть пачки нераспределённой.
    #
    # Заблокированный отсеивается всегда, независимо от настройки: публикация
    # туда провалится гарантированно, и «уважить выбор пользователя» здесь
    # означало бы просто набить ему очередь заведомо мёртвыми задачами.
    забанены = [a for a in accounts if a.status is AccountStatus.banned]
    if забанены:
        общие.append(
            "Заблокированные аккаунты пропущены — публикация туда не пройдёт: "
            + ", ".join(f"@{a.login}" for a in забанены)
        )
    accounts = [a for a in accounts if a.status is not AccountStatus.banned]

    if пропускать_неактивные:
        неактивные = [a for a in accounts if a.status not in ГОДНЫЕ_СТАТУСЫ]
        if неактивные:
            общие.append(
                "Пропущены аккаунты не в работе: "
                + ", ".join(f"@{a.login} ({a.status.value})" for a in неактивные)
            )
        accounts = [a for a in accounts if a.status in ГОДНЫЕ_СТАТУСЫ]
    else:
        рискованные = [a for a in accounts if a.status not in ГОДНЫЕ_СТАТУСЫ]
        if рискованные:
            общие.append(
                "Ставлю на аккаунты не в работе, как просили: "
                + ", ".join(f"@{a.login} ({a.status.value})" for a in рискованные)
            )

    if not accounts:
        raise ScheduleError(
            "Не осталось аккаунтов, на которые можно ставить: все выбранные "
            "заблокированы или не в работе"
        )

    доли = (
        _раздать(video_ids, len(accounts))
        if режим == РАСПРЕДЕЛИТЬ
        else [list(video_ids) for _ in accounts]
    )

    пустые = [a.login for a, доля in zip(accounts, доли, strict=True) if not доля]
    if пустые:
        # Роликов меньше, чем аккаунтов. Не ошибка — но промолчать нельзя:
        # пользователь выбрал аккаунт и вправе знать, что ему ничего не досталось.
        общие.append(
            "Роликов меньше, чем аккаунтов — ничего не досталось: "
            + ", ".join(f"@{л}" for л in пустые)
        )

    части: list[ПланАккаунта] = []
    участвуют = [(a, д) for a, д in zip(accounts, доли, strict=True) if д]
    for индекс, (account, доля) in enumerate(участвуют):
        план = await построить(
            session,
            account=account,
            video_ids=доля,
            start_at=start_at + _сдвиг_аккаунта(индекс, len(участвуют)),
            правило=правило,
        )
        части.append(ПланАккаунта(account=account, план=план))

    return ПланПачки(части=части, режим=режим, предупреждения=общие)


async def применить_много(
    session: AsyncSession,
    *,
    пачка_план: ПланПачки,
    caption_for,
) -> tuple[uuid.UUID, list[Post]]:
    """Создать публикации всех частей под одним `batch_id`.

    Идентификатор общий намеренно: пользователь ставил одну пачку и снимать
    её будет тоже одну, а не по аккаунту.
    """
    пачка = uuid.uuid4()
    созданные: list[Post] = []
    for часть in пачка_план.части:
        for пункт in часть.план.пункты:
            video = await session.get(Video, пункт.video_id)
            if video is None:
                raise ScheduleError(f"Ролик {пункт.video_id} не найден")
            post = Post(
                account_id=часть.account.id,
                video_id=video.id,
                platform=часть.account.platform,
                caption=caption_for(video, часть.account),
                scheduled_time=пункт.scheduled_time,
                status=PostStatus.scheduled,
                batch_id=пачка,
            )
            session.add(post)
            созданные.append(post)
    await session.commit()
    return пачка, созданные


async def применить(
    session: AsyncSession,
    *,
    account: Account,
    план: План,
    caption_for,
) -> tuple[uuid.UUID, list[Post]]:
    """Создать публикации по рассчитанному плану.

    `caption_for` — функция `video -> подпись`: подпись собирается шаблоном и
    зависит от аккаунта, а знание об этом живёт в маршруте.
    """
    пачка = uuid.uuid4()
    созданные: list[Post] = []
    for пункт in план.пункты:
        video = await session.get(Video, пункт.video_id)
        if video is None:
            raise ScheduleError(f"Ролик {пункт.video_id} не найден")
        post = Post(
            account_id=account.id,
            video_id=video.id,
            platform=account.platform,
            caption=caption_for(video),
            scheduled_time=пункт.scheduled_time,
            status=PostStatus.scheduled,
            batch_id=пачка,
        )
        session.add(post)
        созданные.append(post)
    await session.commit()
    return пачка, созданные


async def отменить_пачку(session: AsyncSession, batch_id: uuid.UUID, user_id) -> int:
    """Снять с расписания всё, что ещё не ушло. Опубликованное не трогаем."""
    посты = list(
        await session.scalars(
            select(Post)
            .join(Account, Account.id == Post.account_id)
            .where(
                Post.batch_id == batch_id,
                Post.status == PostStatus.scheduled,
                Account.user_id == user_id,
            )
        )
    )
    for post in посты:
        post.status = PostStatus.cancelled
    await session.commit()
    return len(посты)
