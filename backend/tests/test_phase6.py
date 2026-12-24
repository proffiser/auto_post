"""Дополнительные функции (ТЗ 6): переменные шаблона, массовое редактирование,
A/B-тесты."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Post, PostStatus, Video
from app.services import ab_tests, warmup
from app.services.templating import collect, render, used_in
from tests.test_posts import make_account, make_ready_project


# ── 6.3. Переменные шаблона ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "variables", "expected"),
    [
        ("Бонус {{bonus}}!", {"bonus": "100 фриспинов"}, "Бонус 100 фриспинов!"),
        ("Играй в {{ game_name }}", {"game_name": "Sweet Bonanza"}, "Играй в Sweet Bonanza"),
        # ТЗ 6.3: не задано — пустая строка, а не «{{bonus}}» на глазах у людей.
        # Висящий пробел после этого убирается — см. test_empty_substitution_is_tidied.
        ("Бонус {{bonus}}!", {}, "Бонус!"),
        ("{{a}}{{b}}", {"a": "1", "b": "2"}, "12"),
        ("Без переменных", {"bonus": "x"}, "Без переменных"),
        ("", {"a": "1"}, ""),
        # Пробелы и переносы внутри скобок ломать разбор не должны.
        ("{{ bonus}} и {{bonus }}", {"bonus": "5"}, "5 и 5"),
    ],
)
def test_render(text, variables, expected):
    assert render(text, variables) == expected


def test_used_in_lists_variables():
    assert used_in("{{account_name}} играет в {{game_name}}") == {"account_name", "game_name"}


def test_builtin_variables_win_over_user_ones():
    """Пользователь мог завести своё поле account_name — подпись всё равно
    должна назвать аккаунт, куда уходит публикация."""
    structure = {"variables": {"account_name": "подделка", "bonus": "50"}}

    variables = collect(structure, project_name="Проект", account_login="history_world")

    assert variables["account_name"] == "history_world"
    assert variables["project_name"] == "Проект"
    assert variables["bonus"] == "50"


async def test_caption_variables_resolve_on_schedule(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client, "history_world")
    await auth_client.patch(
        f"/projects/{project_id}",
        json={
            "caption": "{{account_name}} дарит {{bonus}} в {{game_name}}",
            "hashtags": ["казино"],
            "variables": {"bonus": "100 фриспинов", "game_name": "Sweet Bonanza"},
        },
    )

    response = await auth_client.post(
        "/posts/schedule",
        json={
            "projectId": project_id,
            "accountId": account_id,
            "scheduledTime": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        },
    )

    caption = response.json()["caption"]
    assert caption.startswith("history_world дарит 100 фриспинов в Sweet Bonanza")
    assert caption.endswith("#казино")


async def test_each_account_gets_its_own_name(auth_client):
    """При массовом планировании {{account_name}} у каждой публикации свой."""
    project_id = await make_ready_project(auth_client)
    first = await make_account(auth_client, "history_world")
    second = await make_account(auth_client, "facts_bot")
    await auth_client.patch(
        f"/projects/{project_id}", json={"caption": "Канал {{account_name}}", "hashtags": []}
    )

    created = (
        await auth_client.post(
            "/posts/schedule/bulk",
            json={
                "projectId": project_id,
                "accountIds": [first, second],
                "startAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        )
    ).json()

    assert {item["caption"] for item in created} == {
        "Канал history_world",
        "Канал facts_bot",
    }


async def test_variables_survive_a_round_trip(auth_client):
    project_id = await make_ready_project(auth_client)

    await auth_client.patch(
        f"/projects/{project_id}", json={"variables": {"bonus": "200", "game_name": "Gates"}}
    )
    project = (await auth_client.get(f"/projects/{project_id}")).json()

    assert project["variables"] == {"bonus": "200", "game_name": "Gates"}


# ── 6.2. Массовое редактирование ────────────────────────────────────────────


async def test_bulk_patch_applies_to_every_project(auth_client):
    first = await make_ready_project(auth_client)
    second = await make_ready_project(auth_client)

    response = await auth_client.patch(
        "/projects/bulk",
        json={
            "projectIds": [first, second],
            "caption": "Общая подпись {{bonus}}",
            "hashtags": ["общее"],
            "variables": {"bonus": "300"},
        },
    )

    assert response.status_code == 200
    assert len(response.json()) == 2
    for project_id in (first, second):
        project = (await auth_client.get(f"/projects/{project_id}")).json()
        assert project["caption"] == "Общая подпись {{bonus}}"
        assert project["hashtags"] == ["общее"]
        assert project["variables"]["bonus"] == "300"


async def test_bulk_template_change_rebuilds_scenes(auth_client):
    project_id = await make_ready_project(auth_client)
    templates = (await auth_client.get("/templates")).json()
    top5 = next(t for t in templates if t["name"] == "Топ-5")

    await auth_client.patch(
        "/projects/bulk", json={"projectIds": [project_id], "templateId": top5["id"]}
    )

    project = (await auth_client.get(f"/projects/{project_id}")).json()
    # Шаблон «Топ-5» — шесть сцен вместо четырёх.
    assert len(project["scenes"]) == top5["scenesCount"] == 6


async def test_bulk_patch_checks_ownership(auth_client, client):
    project_id = await make_ready_project(auth_client)
    await client.post("/auth/logout")
    await client.post(
        "/auth/register",
        json={"name": "Чужой", "email": "other@example.com", "password": "secret123"},
    )

    response = await client.patch(
        "/projects/bulk", json={"projectIds": [project_id], "caption": "чужое"}
    )

    assert response.status_code == 404


# ── 6.1. A/B-тесты ──────────────────────────────────────────────────────────


def post_with(views: int, branch: str, hours_ago: float = 30) -> Post:
    """Публикация только для подсчёта — в базу не пишется."""
    moment = datetime.now(UTC) - timedelta(hours=hours_ago)
    return Post(
        account_id=UUID(int=1),
        video_id=1,
        caption="",
        scheduled_time=moment,
        actual_time=moment,
        status=PostStatus.published,
        stats_json={"views": views, "likes": 0, "comments": 0, "shares": 0},
        ab_test_group=ab_tests.label("тест", branch),
    )


def test_winner_is_decided_by_views_per_post():
    """Сравниваем средний охват: в ветках может быть разное число аккаунтов."""
    posts = [
        post_with(1000, "A"),
        post_with(1200, "A"),
        post_with(5000, "B"),
    ]

    result = ab_tests.summarize("тест", posts)

    assert result.settled is True
    assert result.winner == "B"


def test_close_result_is_a_draw():
    posts = [post_with(1000, "A"), post_with(1050, "B")]

    result = ab_tests.summarize("тест", posts)

    assert result.winner is None
    assert "погрешности" in result.reason


def test_fresh_test_is_not_settled():
    posts = [post_with(1000, "A", hours_ago=2), post_with(5000, "B", hours_ago=1)]

    result = ab_tests.summarize("тест", posts)

    assert result.settled is False
    assert result.winner is None
    assert "24" in result.reason


def test_label_and_parse_round_trip():
    assert ab_tests.parse(ab_tests.label("Летний тест", "a")) == ("Летний тест", "A")
    assert ab_tests.parse("без ветки") is None
    assert ab_tests.parse(None) is None


async def test_create_test_schedules_both_branches(auth_client):
    first_project = await make_ready_project(auth_client)
    second_project = await make_ready_project(auth_client)
    first_account = await make_account(auth_client, "history_world")
    second_account = await make_account(auth_client, "facts_bot")

    response = await auth_client.post(
        "/ab-tests",
        json={
            "name": "Шаблоны января",
            "startAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "intervalMinutes": 15,
            "branches": [
                {"branch": "A", "projectId": first_project, "accountIds": [first_account]},
                {"branch": "B", "projectId": second_project, "accountIds": [second_account]},
            ],
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert [b["branch"] for b in body["branches"]] == ["A", "B"]
    assert body["settled"] is False

    async with SessionMaker() as session:
        posts = list(await session.scalars(select(Post)))
    assert {p.ab_test_group for p in posts} == {
        "Шаблоны января:A",
        "Шаблоны января:B",
    }


async def test_results_are_reported(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    moment = datetime.now(UTC) - timedelta(hours=30)
    async with SessionMaker() as session:
        video = await session.get(Video, int(project_id))
        for branch, views in (("A", 500), ("B", 4000)):
            session.add(
                Post(
                    account_id=UUID(account_id),
                    video_id=video.id,
                    caption="",
                    scheduled_time=moment,
                    actual_time=moment,
                    status=PostStatus.published,
                    stats_json={"views": views},
                    ab_test_group=ab_tests.label("зимний", branch),
                )
            )
        await session.commit()

    listed = (await auth_client.get("/ab-tests")).json()
    result = (await auth_client.get("/ab-tests/зимний/results")).json()

    assert listed == ["зимний"]
    assert result["winner"] == "B"
    assert result["settled"] is True


async def test_duplicate_test_name_is_rejected(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    payload = {
        "name": "повтор",
        "startAt": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "branches": [
            {"branch": "A", "projectId": project_id, "accountIds": [account_id]},
            {"branch": "B", "projectId": project_id, "accountIds": [account_id]},
        ],
    }

    assert (await auth_client.post("/ab-tests", json=payload)).status_code == 201
    repeat = await auth_client.post("/ab-tests", json=payload)

    assert repeat.status_code == 409
    assert repeat.json()["code"] == "AB_TEST_EXISTS"


async def test_missing_test_is_404(auth_client):
    response = await auth_client.get("/ab-tests/нет-такого/results")

    assert response.status_code == 404


# ── 6.4. Прогрев: темп публикаций ───────────────────────────────────────────


def account_stub(status: AccountStatus, days_old: float):
    from app.db.models import Account

    return Account(
        id=UUID(int=7),
        user_id=UUID(int=1),
        login="fresh",
        password_encrypted="x",
        status=status,
        created_at=datetime.now(UTC) - timedelta(days=days_old),
    )


@pytest.mark.parametrize(
    ("days_old", "expected"),
    [(0, 1), (1.2, 2), (2.5, 3), (3.5, None)],
)
def test_daily_limit_grows_and_then_disappears(days_old, expected):
    account = account_stub(AccountStatus.warming_up, days_old)

    assert warmup.daily_limit(account) == expected


def test_working_account_has_no_limit():
    assert warmup.daily_limit(account_stub(AccountStatus.active, 0)) is None


async def test_fresh_account_takes_one_post_a_day(auth_client):
    """Свежий аккаунт не должен выдавать всю очередь в первый день."""
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        session.add(
            Post(
                account_id=account.id,
                video_id=int(project_id),
                caption="",
                scheduled_time=now - timedelta(hours=2),
                actual_time=now - timedelta(hours=2),
                status=PostStatus.published,
                stats_json={"views": 0},
            )
        )
        await session.commit()
        # Публикация за сегодня уже была — лимит первого дня исчерпан.
        assert await warmup.allowed_now(session, account) is False


async def test_warmup_ends_by_time_not_by_first_post(auth_client):
    account_id = await make_account(auth_client)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert await warmup.finish_if_ready(session, account) is False

        account.created_at = datetime.now(UTC) - timedelta(days=4)
        assert await warmup.finish_if_ready(session, account) is True
        assert account.status is AccountStatus.active
        await session.commit()

    items = (await auth_client.get("/notifications")).json()
    assert any("Прогрев завершён" in item["title"] for item in items)


# ── 6.3. Уборка за пустой подстановкой ──────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "variables", "expected"),
    [
        # Незаполненная переменная не должна оставлять висящий пробел.
        ("Бонус {{bonus}}!", {}, "Бонус!"),
        ("{{account_name}} дарит {{bonus}}", {"account_name": "history"}, "history дарит"),
        # Строка, опустевшая из-за подстановки, выбрасывается целиком.
        ("Первая\n{{bonus}}\nТретья", {}, "Первая\nТретья"),
        # А намеренный пустой абзац остаётся: между текстом и хештегами он нужен.
        ("Текст\n\n#хештег", {}, "Текст\n\n#хештег"),
        ("Строка\n\n{{bonus}}\n\nЕщё", {}, "Строка\n\nЕщё"),
    ],
)
def test_empty_substitution_is_tidied(text, variables, expected):
    assert render(text, variables) == expected


async def test_project_reports_used_variables(auth_client):
    project_id = await make_ready_project(auth_client)

    await auth_client.patch(
        f"/projects/{project_id}",
        json={
            "caption": "{{account_name}} дарит {{bonus}}",
            "scenes": [
                {
                    "id": "s1",
                    "title": "Интро",
                    "startSec": 0,
                    "endSec": 5,
                    "type": "text_over_video",
                    "text": "Играй в {{game_name}}",
                    "position": "center",
                    "style": "Стиль 1",
                    "animation": "fade",
                }
            ],
        },
    )
    project = (await auth_client.get(f"/projects/{project_id}")).json()

    # Встроенные в подсказку не попадают — их заполнять не надо.
    assert project["usedVariables"] == ["bonus", "game_name"]
