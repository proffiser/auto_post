"""Приём готовых куки: разбор чужих форматов и загрузка их аккаунту.

Аккаунты покупают вместе с живой сессией, и продавец отдаёт её в том виде,
каким пользуется сам. Формат `context.add_cookies` не совпадает ни с одним из
них, а обязательные куки у площадок разные — на этом эндпоинт и спотыкался.
"""

import json
from uuid import UUID

import pytest

from app.db.base import SessionMaker
from app.db.models import Account, Platform
from app.services import cookies

# Как отдаёт Cookie-Editor: `expirationDate` вместо `expires`, `sameSite`
# словами, лишние поля, которых Playwright не понимает.
РАСШИРЕНИЕ = json.dumps(
    [
        {
            "name": "sessionid",
            "value": "72%3Aabc%3Adef",
            "domain": ".instagram.com",
            "path": "/",
            "expirationDate": 1800000000.688,
            "sameSite": "no_restriction",
            "secure": True,
            "httpOnly": True,
            "hostOnly": False,
            "session": False,
            "storeId": "0",
        },
        {
            "name": "ds_user_id",
            "value": "56",
            "domain": ".instagram.com",
            "sameSite": "lax",
        },
    ]
)

NETSCAPE = (
    "# Netscape HTTP Cookie File\n"
    "\n"
    ".instagram.com\tTRUE\t/\tTRUE\t1800000000\tsessionid\t72:abc\n"
    "#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t0\tds_user_id\t56\n"
    "мусор без табуляций\n"
)

ЗАГОЛОВОК = "sessionid=72%3Aabc; ds_user_id=56; csrftoken=zzz"

СНИМОК = json.dumps(
    {
        "cookies": [
            {
                "name": "sessionid",
                "value": "72:abc",
                "domain": ".instagram.com",
                "path": "/",
                "expires": 1800000000,
                "httpOnly": True,
                "secure": True,
                "sameSite": "None",
            },
            {
                "name": "ds_user_id",
                "value": "56",
                "domain": ".instagram.com",
                "path": "/",
            },
        ]
    }
)

# Поля, которые принимает `context.add_cookies`. Лишнее он не игнорирует, а
# отвергает весь набор — поэтому набор полей и проверяем.
ПОЛЯ_PLAYWRIGHT = {
    "name",
    "value",
    "domain",
    "path",
    "httpOnly",
    "secure",
    "sameSite",
    "expires",
}


@pytest.mark.parametrize(
    "формат",
    [РАСШИРЕНИЕ, NETSCAPE, ЗАГОЛОВОК, СНИМОК],
    ids=["расширение", "netscape", "заголовок", "снимок"],
)
def test_любой_ходовой_формат_даёт_куки_для_playwright(формат):
    """Четыре формата — один вид на выходе, и ровно те поля, что берёт браузер."""
    куки = cookies.разобрать(формат, Platform.instagram)

    assert {"sessionid", "ds_user_id"} <= {к["name"] for к in куки}
    assert not cookies.нехватка(куки, Platform.instagram)

    for к in куки:
        assert set(к) <= ПОЛЯ_PLAYWRIGHT
        assert к["sameSite"] in ("None", "Lax", "Strict")
        assert к["domain"].endswith("instagram.com")
        assert к["path"].startswith("/")


def test_срок_расширения_переезжает_в_expires():
    """`expirationDate` — то же поле под другим именем, и терять его нельзя: без
    срока кука станет сеансовой и не доживёт до следующего запуска браузера."""
    сессия = next(к for к in cookies.разобрать(РАСШИРЕНИЕ) if к["name"] == "sessionid")

    assert сессия["expires"] == pytest.approx(1800000000.688)
    assert сессия["sameSite"] == "None", "no_restriction — это None, а не «нет политики»"


def test_нулевой_срок_означает_сеансовую_куку():
    """Ноль и минус единица у расширений значат «до конца сеанса». Передать их
    как есть — значит объявить куку просроченной в 1970 году."""
    ds = next(к for к in cookies.разобрать(NETSCAPE) if к["name"] == "ds_user_id")

    assert "expires" not in ds


def test_строка_заголовка_получает_домен_площадки():
    """В строке доменов нет вовсе, а без домена браузер отвергает куку."""
    assert cookies.разобрать("sessionid=abc", Platform.tiktok)[0]["domain"] == ".tiktok.com"
    assert (
        cookies.разобрать("sessionid=abc", Platform.instagram)[0]["domain"]
        == ".instagram.com"
    )


def test_у_тиктока_обязательна_одна_кука_а_у_инсты_две():
    """Проверка обязательных кук — по площадке.

    Раньше здесь стоял инстаграмный список на все случаи, и живая тиктоковская
    сессия отвергалась с «нет ds_user_id» — куки, которой у TikTok не бывает.
    """
    куки = cookies.разобрать("sessionid=abc", Platform.tiktok)

    assert cookies.нехватка(куки, Platform.tiktok) == []
    assert cookies.нехватка(куки, Platform.instagram) == ["ds_user_id"]


def test_чужой_домен_в_выгрузке_заменяется_доменом_площадки():
    """В выгрузке расширения приезжают куки со всех сайтов, где ходил продавец.
    Кривое значение домена браузер отвергнет вместе со всем набором."""
    куки = cookies.разобрать(
        json.dumps([{"name": "sessionid", "value": "a", "domain": "not a domain"}]),
        Platform.tiktok,
    )

    assert куки[0]["domain"] == ".tiktok.com"


@pytest.mark.parametrize(
    "текст", ["", "   ", "просто текст без знака равенства", "{}", '{"a": 1}']
)
def test_непонятное_отвергается_понятной_ошибкой(текст):
    """Пользователь должен узнать, что формат не тот, — а не получить пустую
    сессию и молчаливый провал публикации через сутки."""
    with pytest.raises(cookies.ФорматНеПонят):
        cookies.разобрать(текст, Platform.tiktok)


@pytest.mark.parametrize("пусто", ["[]", '{"cookies": []}'])
def test_пустой_но_понятный_список_не_ошибка_формата(пусто):
    """Пустой список — это разобранный формат без кук, и говорить о формате тут
    нечего. Сказать нужно, какой куки не хватает: это и починит человек."""
    assert cookies.разобрать(пусто, Platform.tiktok) == []
    assert cookies.нехватка([], Platform.tiktok) == ["sessionid"]


def test_готовый_список_тоже_нормализуется():
    """Список приходит и от нашего ручного входа, и от расширения. Взять его как
    есть — значит отдать Playwright `expirationDate`, которого он не знает."""
    куки = cookies.привести(
        [
            {
                "name": "sessionid",
                "value": "a",
                "expirationDate": 1800000000,
                "sameSite": "unspecified",
            }
        ],
        Platform.tiktok,
    )

    assert куки == [
        {
            "name": "sessionid",
            "value": "a",
            "domain": ".tiktok.com",
            "path": "/",
            "httpOnly": False,
            "secure": True,
            "sameSite": "Lax",
            "expires": 1800000000.0,
        }
    ]


# ── Задвоенные куки ─────────────────────────────────────────────────────────
#
# 27.09.2026 в купленном наборе `ds_user_id` пришёл двумя строками: сначала
# числовой id, потом — обрывок слова «instagram». Браузер из двух записей молча
# оставляет последнюю, то есть работал бы с мусором вместо id аккаунта.

ЗАДВОЕННЫЙ = json.dumps(
    [
        {"name": "sessionid", "value": "72:abc", "domain": ".instagram.com", "path": "/"},
        {"name": "ds_user_id", "value": "43851720892", "domain": ".instagram.com", "path": "/"},
        {"name": "csrftoken", "value": "zzz", "domain": ".instagram.com", "path": "/"},
        {"name": "ds_user_id", "value": "instag", "domain": ".instagram.com", "path": "/"},
    ]
)


def test_задвоенная_кука_видна_по_имени():
    """Об отброшенном надо сказать вслух: выбор между двумя значениями — догадка,
    и догадка обязана быть заметной."""
    куки = cookies.разобрать(ЗАДВОЕННЫЙ)

    assert cookies.повторы(куки) == ["ds_user_id"]


def test_от_задвоенной_куки_остаётся_первая_запись():
    """Первая, а не последняя: приписка в выгрузке оказывается в конце. Отдать
    обе браузеру нельзя вовсе — он оставит последнюю и сломает сессию на паре
    куки, которая по составу выглядит целой."""
    куки = cookies.без_повторов(cookies.разобрать(ЗАДВОЕННЫЙ))

    assert [к["name"] for к in куки] == ["sessionid", "ds_user_id", "csrftoken"]
    assert next(к for к in куки if к["name"] == "ds_user_id")["value"] == "43851720892"


def test_одноимённые_куки_разных_доменов_повтором_не_считаются():
    """Браузер различает куки по имени, домену и пути. Считать повтором одно
    имя значило бы выбрасывать нужные записи."""
    куки = cookies.разобрать(
        json.dumps(
            [
                {"name": "sessionid", "value": "a", "domain": ".instagram.com", "path": "/"},
                {"name": "sessionid", "value": "b", "domain": "i.instagram.com", "path": "/"},
            ]
        )
    )

    assert cookies.повторы(куки) == []
    assert len(cookies.без_повторов(куки)) == 2


# ── Эндпоинт ────────────────────────────────────────────────────────────────


async def _аккаунт(client, username, platform="instagram"):
    ответ = await client.post(
        "/accounts",
        json={
            "username": username,
            "password": "pwd",
            "groupTag": "Тест",
            "proxy": None,
            "totpSecret": None,
            "platform": platform,
        },
    )
    assert ответ.status_code == 201, ответ.text
    return ответ.json()["id"]


async def _сессия(account_id):
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        return (account.session_data or {}).get("cookies")


async def test_купленные_куки_строкой_принимаются(auth_client):
    """То, ради чего всё это: вставить в поле то, что дал продавец аккаунта."""
    account_id = await _аккаунт(auth_client, "bought_ig")

    ответ = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": ЗАГОЛОВОК}
    )

    assert ответ.status_code == 200, ответ.text
    сохранённые = await _сессия(account_id)
    assert {к["name"] for к in сохранённые} == {"sessionid", "ds_user_id", "csrftoken"}
    assert all(к["domain"] == ".instagram.com" for к in сохранённые)


async def test_тиктоковская_сессия_без_ds_user_id_принимается(auth_client):
    """У TikTok такой куки не существует, и требовать её — значит не принимать
    ни одной рабочей тиктоковской сессии."""
    account_id = await _аккаунт(auth_client, "bought_tt", platform="tiktok")

    ответ = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": "sessionid=abc; ttwid=1"}
    )

    assert ответ.status_code == 200, ответ.text
    assert {к["name"] for к in await _сессия(account_id)} == {"sessionid", "ttwid"}


async def test_неполная_инстаграмная_сессия_отвергается(auth_client):
    account_id = await _аккаунт(auth_client, "half_ig")

    ответ = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": "csrftoken=zzz"}
    )

    assert ответ.status_code == 422
    assert ответ.json()["code"] == "INCOMPLETE_SESSION"


async def test_нечитаемые_куки_дают_внятный_код(auth_client):
    """Разные беды — разные коды: интерфейсу есть что сказать по делу."""
    account_id = await _аккаунт(auth_client, "junk_ig")

    ответ = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": "совсем не куки"}
    )

    assert ответ.status_code == 422
    assert ответ.json()["code"] == "BAD_COOKIES"


async def test_набор_без_sessionid_отвергается_с_именем_куки(auth_client):
    """Ровно то, что выдали 27.09.2026: четыре куки без `sessionid` да ещё с
    задвоенным `ds_user_id`. Войти по такому набору нельзя, и человеку нужно
    услышать, какой куки не хватает — чтобы спросить именно её у продавца."""
    account_id = await _аккаунт(auth_client, "seller_ig")

    ответ = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": ЗАДВОЕННЫЙ.replace("sessionid", "mid")}
    )

    assert ответ.status_code == 422
    assert ответ.json()["code"] == "INCOMPLETE_SESSION"
    detail = ответ.json()["detail"]
    assert "sessionid" in detail
    # Подсказка не украшение: в том наборе у всех кук стояло `httpOnly: false`,
    # то есть выгрузка отфильтровала httpOnly-куки, а `sessionid` именно такая.
    # Без этой строчки человек пойдёт спрашивать у продавца куку, которая у него
    # есть, и услышит «её нет».
    assert "httpOnly" in detail and "cookies.txt" in detail
    assert await _сессия(account_id) is None, "неполную сессию сохранять нельзя"


async def test_задвоенная_кука_не_мешает_загрузке(auth_client):
    """Набор с опиской продавца всё равно годен: повтор отбрасывается, а
    сессия ложится аккаунту."""
    account_id = await _аккаунт(auth_client, "dup_ig")

    ответ = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": ЗАДВОЕННЫЙ}
    )

    assert ответ.status_code == 200, ответ.text
    сохранённые = await _сессия(account_id)
    assert [к["name"] for к in сохранённые] == ["sessionid", "ds_user_id", "csrftoken"]
    assert next(к for к in сохранённые if к["name"] == "ds_user_id")["value"] == "43851720892"
